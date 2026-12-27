"""Append-only SHA-256 hash-chained event log (events.jsonl)."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hattrick.identity import canonical_json

GENESIS_HASH = "0" * 64
Decision = Literal["allow", "deny", "info"]


class Event(BaseModel):
    """Single hash-chained event record stored as one JSON line."""

    model_config = ConfigDict(extra="forbid")

    seq: int
    ts: float
    actor: str
    action: str
    decision: Decision
    reason: str
    details: dict[str, Any] = Field(default_factory=dict)
    prev_hash: str
    hash: str


class LogVerificationResult(BaseModel):
    """Result of verifying the integrity of events.jsonl."""

    valid: bool
    count: int
    error: str | None = None
    failed_seq: int | None = None


def compute_event_hash(event_data: Mapping[str, Any]) -> str:
    """Compute SHA-256 hex digest over canonical JSON of all fields except 'hash'."""
    payload = {k: v for k, v in event_data.items() if k != "hash"}
    return hashlib.sha256(canonical_json(payload)).hexdigest()


def _parse_event_line(line: str, line_no: int) -> Event:
    if not line.strip():
        raise ValueError(f"Blank line at line {line_no}")
    try:
        raw = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON at line {line_no}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"Event at line {line_no} must be a JSON object")
    try:
        return Event.model_validate(raw)
    except ValidationError as exc:
        raise ValueError(f"Invalid event schema at line {line_no}: {exc}") from exc


def verify_log(path: Path) -> LogVerificationResult:
    """Verify sequential numbering, hash chaining, and digests across the full log."""
    if not path.exists():
        return LogVerificationResult(valid=False, count=0, error=f"Log file not found: {path}")

    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        return LogVerificationResult(valid=False, count=0, error=f"Failed to read log: {exc}")

    expected_prev_hash = GENESIS_HASH
    count = 0
    for line_no, line in enumerate(lines, start=1):
        try:
            event = _parse_event_line(line, line_no)
        except ValueError as exc:
            return LogVerificationResult(
                valid=False,
                count=count,
                error=str(exc),
                failed_seq=line_no,
            )

        if event.seq != line_no:
            return LogVerificationResult(
                valid=False,
                count=count,
                error=f"Expected seq {line_no}, got {event.seq}",
                failed_seq=line_no,
            )
        if event.prev_hash != expected_prev_hash:
            return LogVerificationResult(
                valid=False,
                count=count,
                error=f"Broken prev_hash at seq {event.seq}",
                failed_seq=event.seq,
            )
        expected_hash = compute_event_hash(event.model_dump())
        if event.hash != expected_hash:
            return LogVerificationResult(
                valid=False,
                count=count,
                error=f"Hash mismatch at seq {event.seq}",
                failed_seq=event.seq,
            )
        expected_prev_hash = event.hash
        count += 1

    return LogVerificationResult(valid=True, count=count)


class EventLog:
    """Thread-safe writer and reader for a hash-chained events.jsonl file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _tail_state(self) -> tuple[int, str]:
        if not self.path.exists():
            return 0, GENESIS_HASH
        lines = self.path.read_text(encoding="utf-8").splitlines()
        if not lines:
            return 0, GENESIS_HASH
        last_line_no = len(lines)
        last_event = _parse_event_line(lines[-1], last_line_no)
        if last_event.seq != last_line_no:
            raise ValueError(
                f"Cannot append: expected tail seq {last_line_no}, got {last_event.seq}"
            )
        if last_event.hash != compute_event_hash(last_event.model_dump()):
            raise ValueError(f"Cannot append: corrupted hash at seq {last_event.seq}")
        return last_event.seq, last_event.hash

    @contextmanager
    def _file_lock(self, timeout_s: float = 5.0) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_name(f".{self.path.name}.lock")
        deadline = time.monotonic() + timeout_s
        fd: int | None = None
        while fd is None:
            try:
                fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for event log lock: {lock_path}")
                time.sleep(0.01)
        try:
            yield
        finally:
            os.close(fd)
            lock_path.unlink(missing_ok=True)

    def append(
        self,
        actor: str,
        action: str,
        decision: Decision,
        reason: str,
        details: dict[str, Any] | None = None,
        *,
        ts: float | None = None,
    ) -> Event:
        """Append a signed-chain event to events.jsonl and return it."""
        with self._lock, self._file_lock():
            last_seq, prev_hash = self._tail_state()
            payload: dict[str, Any] = {
                "seq": last_seq + 1,
                "ts": time.time() if ts is None else float(ts),
                "actor": actor,
                "action": action,
                "decision": decision,
                "reason": reason,
                "details": {} if details is None else details,
                "prev_hash": prev_hash,
            }
            event_hash = compute_event_hash(payload)
            event = Event(**payload, hash=event_hash)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(event.model_dump(), sort_keys=True, separators=(",", ":"))
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
            return event

    def read_all(self) -> list[Event]:
        """Read and parse all events from disk."""
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        return [_parse_event_line(line, idx) for idx, line in enumerate(lines, start=1)]

    def verify(self) -> LogVerificationResult:
        """Verify integrity of this log file."""
        return verify_log(self.path)

