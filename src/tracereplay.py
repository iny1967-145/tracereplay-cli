"""Replay failed HTTP traces from a JSONL log with a capped retry budget."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator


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
        return cls(
            trace_id=str(record["id"]),
            method=str(record["method"]).upper(),
            url=str(record["url"]),
            headers={str(k): str(v) for k, v in headers.items()},
            body=record.get("body"),
            status=record.get("status"),
        )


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
