"""Checker-written failure memory stored in .run/memory.json (never written by model text)."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from hattrick.identity import write_text_atomic

MAX_RECENT_FAILURES = 3


class FailureRecord(BaseModel):
    """Single checker-verified failure entry stored for an agent."""

    model_config = ConfigDict(extra="forbid")

    agent_id: str
    task_type: str
    rule: str
    ts: float


class FailureMemory:
    """Thread-safe file-backed store of checker-recorded failures per agent."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def reset(self) -> None:
        """Initialize or clear .run/memory.json."""
        with self._lock:
            write_text_atomic(self.path, "[]\n")

    def _read_unlocked(self) -> list[FailureRecord]:
        if not self.path.exists():
            return []
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError(f"Memory file {self.path} must contain a JSON list")
        out: list[FailureRecord] = []
        for item in raw:
            try:
                out.append(FailureRecord.model_validate(item))
            except ValidationError as exc:
                raise ValueError(f"Invalid failure memory record: {exc}") from exc
        return out

    def record(
        self,
        agent_id: str,
        task_type: str,
        rule: str,
        *,
        ts: float | None = None,
    ) -> FailureRecord:
        """Append one checker-verified failure record atomically."""
        entry = FailureRecord(
            agent_id=agent_id,
            task_type=task_type,
            rule=rule,
            ts=time.time() if ts is None else float(ts),
        )
        with self._lock:
            records = self._read_unlocked()
            records.append(entry)
            write_text_atomic(
                self.path,
                json.dumps([r.model_dump() for r in records], indent=2) + "\n",
            )
        return entry

    def last_failures(
        self,
        agent_id: str,
        limit: int = MAX_RECENT_FAILURES,
    ) -> list[FailureRecord]:
        """Return the last `limit` recorded failures for agent_id."""
        with self._lock:
            records = self._read_unlocked()
        matching = [r for r in records if r.agent_id == agent_id]
        return matching[-limit:] if limit > 0 else []

    def format_recent(self, agent_id: str, limit: int = MAX_RECENT_FAILURES) -> list[str]:
        """Return concise '<task_type>: <rule>' labels for feeding into hat checks."""
        return [f"{r.task_type}: {r.rule}" for r in self.last_failures(agent_id, limit=limit)]

