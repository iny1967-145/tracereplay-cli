# tracereplay-cli

Replay the failed HTTP requests sitting in a JSONL trace log. Every trace gets
a hard retry budget and each attempt is printed, so you can see exactly where
a request gave up.

```
python src/tracereplay.py failures.jsonl --max-retries 2
```

One line per trace on stdout:

```
8f21 POST https://api.internal/ingest attempts=2 ok (status 200)
b7c0 GET https://api.internal/catalog attempts=3 failed (status 503)
```

Exit code is 0 when everything replays, 1 when at least one trace still fails,
and 2 when the log cannot be read or a flag is invalid.

## How it works

`load_traces` walks the log line by line and turns each record into a frozen
`Trace`. `replay` calls a transport function up to `--max-retries + 1` times.
A response below 400 ends the trace. A retryable status or a transport
exception keeps the loop going until the budget runs out. Anything else (404,
422, a malformed URL) stops on the first attempt.

The default transport is `urllib.request`, so no extra packages are involved.
Tests swap in a plain function that returns scripted status codes.

## Options

| flag | default | meaning |
| --- | --- | --- |
| `--max-retries` | 2 | extra attempts after the first one |
| `--backoff` | 0.0 | base seconds, multiplied by the attempt number |
| `--timeout` | 5.0 | per-request socket timeout |
| `--db` | none | sqlite file for the `replays` table |
| `--dry-run` | off | print the plan, send nothing |

## Input format

The log is JSONL: one object per line with `id`, `method`, and `url`, plus
optional `headers`, `body`, and `status`. Blank lines are skipped. A record
that fails validation reports the line number it came from.

## Try it without a server

```
python src/tracereplay.py failures.jsonl --dry-run
```

## Development

```
python -m unittest discover -s tests -v
```

Stdlib only, Python 3.10 or newer. `src/tracereplay.py` is a single module;
the tests import it through a `sys.path` insert, so there is no install step.

## Limits

Replay is sequential. Response bodies are dropped, only status codes are kept.
Header values are stringified, which is fine for tracing and wrong for
anything that needs byte-exact requests.
