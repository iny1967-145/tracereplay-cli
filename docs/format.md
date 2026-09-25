# Trace record format

Each non-blank line of the log is one JSON object. Blank lines are skipped so
the file survives manual edits.

| field | required | notes |
| --- | --- | --- |
| id | yes | stable trace id, used as the sqlite primary key |
| method | yes | upper-cased before the request goes out |
| url | yes | absolute URL handed to urllib |
| headers | no | flat string map, values are stringified |
| body | no | UTF-8 string sent as the request body |
| status | no | recorded failure status, kept for reference only |

Example line:

```json
{"id":"8f21","method":"POST","url":"https://api.internal/ingest","headers":{"content-type":"application/json"},"body":"{\"n\":1}","status":503}
```

## Retry policy

- retryable statuses: 408, 425, 429, 500, 502, 503, 504
- transport exceptions count as retryable failures
- `--max-retries N` allows at most N+1 attempts per trace
- a non-retryable 4xx response stops that trace immediately
- `--backoff` sleeps `base * attempt_number` seconds between attempts

## Results

`--db path.db` writes one row per trace into the `replays` table:
trace_id, attempts, ok, final_status, error. Re-running the same log updates
the existing row instead of appending a duplicate.
