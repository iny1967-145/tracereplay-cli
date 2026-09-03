"""Replay failed HTTP traces from a JSONL log with a capped retry budget."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Sequence

RETRY_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})
DEFAULT_RETRIES = 2
DEFAULT_TIMEOUT = 5.0

Transport = Callable[["Trace"], int]


class TraceError(ValueError):
    """A JSONL record is missing a field or has the wrong shape."""


@dataclass(frozen=True)
class Trace:
    trace_id: str
    method: str
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    body: str | None = None
    status: int | None = None

    @classmethod
    def from_record(cls, record: dict) -> "Trace":
        if not isinstance(record, dict):
            raise TraceError("record must be a JSON object")
        missing = [key for key in ("id", "method", "url") if not record.get(key)]
        if missing:
            raise TraceError("missing fields: " + ", ".join(missing))
        headers = record.get("headers") or {}
        if not isinstance(headers, dict):
            raise TraceError("headers must be an object")
        body = record.get("body")
        if body is not None and not isinstance(body, str):
            raise TraceError("body must be a string")
        status = record.get("status")
        if status is not None and not isinstance(status, int):
            raise TraceError("status must be an integer")
        return cls(
            trace_id=str(record["id"]),
            method=str(record["method"]).upper(),
            url=str(record["url"]),
            headers={str(k): str(v) for k, v in headers.items()},
            body=body,
            status=status,
        )


@dataclass(frozen=True)
class Attempt:
    number: int
    status: int | None
    error: str | None

    @property
    def ok(self) -> bool:
        return self.error is None and self.status is not None and self.status < 400


@dataclass(frozen=True)
class ReplayResult:
    trace: Trace
    attempts: tuple[Attempt, ...]

    @property
    def ok(self) -> bool:
        return bool(self.attempts) and self.attempts[-1].ok

    @property
    def final_status(self) -> int | None:
        return self.attempts[-1].status if self.attempts else None

    @property
    def error(self) -> str | None:
        return self.attempts[-1].error if self.attempts else "no attempts"


def load_traces(path: Path) -> Iterator[Trace]:
    with Path(path).open("r", encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                yield Trace.from_record(json.loads(line))
            except (json.JSONDecodeError, TraceError) as exc:
                raise TraceError(f"line {number}: {exc}") from exc


def replay(
    trace: Trace,
    transport: Transport,
    max_retries: int = DEFAULT_RETRIES,
    sleep: Callable[[float], None] = time.sleep,
    backoff: float = 0.0,
) -> ReplayResult:
    if max_retries < 0:
        raise ValueError("max_retries must be >= 0")
    budget = max_retries + 1
    attempts: list[Attempt] = []
    for number in range(1, budget + 1):
        try:
            status = int(transport(trace))
        except Exception as exc:
            attempts.append(Attempt(number, None, f"{type(exc).__name__}: {exc}"))
        else:
            attempts.append(Attempt(number, status, None))
            if status < 400 or status not in RETRY_STATUSES:
                break
        if number < budget and backoff > 0:
            sleep(backoff * number)
    return ReplayResult(trace, tuple(attempts))


def replay_all(
    traces: Sequence[Trace],
    transport: Transport,
    max_retries: int = DEFAULT_RETRIES,
    sleep: Callable[[float], None] = time.sleep,
    backoff: float = 0.0,
) -> Iterator[ReplayResult]:
    for trace in traces:
        yield replay(trace, transport, max_retries, sleep, backoff)


def urllib_transport(timeout: float = DEFAULT_TIMEOUT) -> Transport:
    def send(trace: Trace) -> int:
        data = trace.body.encode("utf-8") if trace.body is not None else None
        request = urllib.request.Request(
            trace.url, data=data, method=trace.method, headers=trace.headers
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return int(response.status)
        except urllib.error.HTTPError as exc:
            return int(exc.code)

    return send


SCHEMA = """
CREATE TABLE IF NOT EXISTS replays (
    trace_id TEXT PRIMARY KEY,
    attempts INTEGER NOT NULL,
    ok INTEGER NOT NULL,
    final_status INTEGER,
    error TEXT
)
"""


def open_store(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.execute(SCHEMA)
    conn.commit()
    return conn


def record_result(conn: sqlite3.Connection, result: ReplayResult) -> None:
    conn.execute(
        "INSERT INTO replays (trace_id, attempts, ok, final_status, error)"
        " VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT(trace_id) DO UPDATE SET attempts=excluded.attempts,"
        " ok=excluded.ok, final_status=excluded.final_status, error=excluded.error",
        (
            result.trace.trace_id,
            len(result.attempts),
            int(result.ok),
            result.final_status,
            result.error,
        ),
    )
    conn.commit()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tracereplay", description=__doc__)
    parser.add_argument("log", type=Path, help="JSONL file with failed traces")
    parser.add_argument("--max-retries", type=int, default=DEFAULT_RETRIES)
    parser.add_argument("--backoff", type=float, default=0.0, help="base seconds between attempts")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    parser.add_argument("--db", type=Path, default=None, help="write results to this sqlite file")
    parser.add_argument("--dry-run", action="store_true", help="print the plan without sending")
    return parser


def format_result(result: ReplayResult) -> str:
    trace = result.trace
    last = result.attempts[-1]
    state = "ok" if result.ok else "failed"
    detail = f"status {last.status}" if last.status is not None else (last.error or "no attempt")
    return f"{trace.trace_id} {trace.method} {trace.url} attempts={len(result.attempts)} {state} ({detail})"


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.max_retries < 0:
        print("error: --max-retries must be >= 0", file=sys.stderr)
        return 2
    try:
        traces = list(load_traces(args.log))
    except (OSError, TraceError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not traces:
        print("no traces found", file=sys.stderr)
        return 1
    if args.dry_run:
        for trace in traces:
            budget = args.max_retries + 1
            print(f"would replay {trace.trace_id} {trace.method} {trace.url} up to {budget} attempts")
        return 0
    transport = urllib_transport(args.timeout)
    store = open_store(args.db) if args.db else None
    failures = 0
    try:
        for result in replay_all(traces, transport, args.max_retries, backoff=args.backoff):
            print(format_result(result))
            if store is not None:
                record_result(store, result)
            failures += 0 if result.ok else 1
    finally:
        if store is not None:
            store.close()
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
