import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import tracereplay as tr


def make_trace(trace_id="t1"):
    return tr.Trace(trace_id=trace_id, method="GET", url="https://api.internal/x")


def sequence(*outcomes):
    queue = list(outcomes)

    def transport(_trace):
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return transport


class TraceRecordTest(unittest.TestCase):
    def test_requires_id_method_url(self):
        with self.assertRaises(tr.TraceError):
            tr.Trace.from_record({"id": "a", "method": "GET"})

    def test_uppercases_method_and_stringifies_headers(self):
        record = {"id": "a", "method": "post", "url": "https://x/y", "headers": {"k": 1}}
        built = tr.Trace.from_record(record)
        self.assertEqual(built.method, "POST")
        self.assertEqual(built.headers, {"k": "1"})


class LoadTracesTest(unittest.TestCase):
    def test_skips_blank_lines_and_flags_bad_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "log.jsonl"
            path.write_text('{"id":"a","method":"GET","url":"https://x"}\n\nnot json\n', encoding="utf-8")
            with self.assertRaises(tr.TraceError) as ctx:
                list(tr.load_traces(path))
        self.assertIn("line 3", str(ctx.exception))


class ReplayTest(unittest.TestCase):
    def test_first_attempt_ok(self):
        result = tr.replay(make_trace(), sequence(200), max_retries=2)
        self.assertTrue(result.ok)
        self.assertEqual(len(result.attempts), 1)

    def test_retry_cap_is_respected(self):
        result = tr.replay(make_trace(), sequence(503, 503, 503, 200), max_retries=2)
        self.assertFalse(result.ok)
        self.assertEqual(len(result.attempts), 3)
        self.assertEqual(result.final_status, 503)

    def test_non_retryable_status_stops_early(self):
        result = tr.replay(make_trace(), sequence(404), max_retries=4)
        self.assertFalse(result.ok)
        self.assertEqual(len(result.attempts), 1)

    def test_transport_errors_are_retried(self):
        result = tr.replay(make_trace(), sequence(OSError("boom"), 200), max_retries=1)
        self.assertTrue(result.ok)
        self.assertIn("OSError", result.attempts[0].error)

    def test_backoff_sleeps_between_attempts(self):
        slept = []
        tr.replay(make_trace(), sequence(503, 503, 200), max_retries=2, sleep=slept.append, backoff=0.5)
        self.assertEqual(slept, [0.5, 1.0])


class StoreTest(unittest.TestCase):
    def test_records_are_upserted(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = tr.open_store(Path(tmp) / "runs.db")
            result = tr.replay(make_trace("a"), sequence(200))
            tr.record_result(conn, result)
            tr.record_result(conn, result)
            rows = conn.execute("SELECT trace_id, attempts, ok FROM replays").fetchall()
            conn.close()
        self.assertEqual(rows, [("a", 1, 1)])


class CliTest(unittest.TestCase):
    def test_dry_run_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "log.jsonl"
            path.write_text('{"id":"a","method":"GET","url":"https://x"}\n', encoding="utf-8")
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = tr.main([str(path), "--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn("would replay a", buffer.getvalue())

    def test_negative_retries_exit_two(self):
        self.assertEqual(tr.main(["missing.jsonl", "--max-retries", "-1"]), 2)


if __name__ == "__main__":
    unittest.main()
