"""Milestone 1 tests for the SHA-256 hash-chained event log."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hattrick.log import GENESIS_HASH, EventLog, verify_log


def test_append_and_verify_chain(tmp_path: Path) -> None:
    log_path = tmp_path / "events.jsonl"
    log = EventLog(log_path)

    e1 = log.append("gate", "extract_facts", "allow", "valid", {"task_id": "t1"}, ts=1.0)
    e2 = log.append("gate", "review", "deny", "stopped", ts=2.0)

    assert e1.seq == 1
    assert e1.prev_hash == GENESIS_HASH
    assert e2.seq == 2
    assert e2.prev_hash == e1.hash

    result = verify_log(log_path)
    assert result.valid
    assert result.count == 2
    assert len(log.read_all()) == 2


def test_edited_event_is_rejected(tmp_path: Path) -> None:
    log_path = tmp_path / "events.jsonl"
    log = EventLog(log_path)
    log.append("gate", "extract_facts", "allow", "ok")
    log.append("gate", "review", "deny", "low score")

    lines = log_path.read_text(encoding="utf-8").splitlines()
    edited = json.loads(lines[1])
    edited["decision"] = "allow"
    lines[1] = json.dumps(edited)
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    result = verify_log(log_path)
    assert not result.valid
    assert result.failed_seq == 2
    assert result.error is not None and "Hash mismatch" in result.error


def test_deleted_and_reordered_lines_are_rejected(tmp_path: Path) -> None:
    log_path = tmp_path / "events.jsonl"
    log = EventLog(log_path)
    log.append("a", "one", "info", "first")
    log.append("b", "two", "info", "second")
    log.append("c", "three", "info", "third")

    lines = log_path.read_text(encoding="utf-8").splitlines()

    # Delete middle line
    log_path.write_text("\n".join([lines[0], lines[2]]) + "\n", encoding="utf-8")
    deleted = verify_log(log_path)
    assert not deleted.valid
    assert deleted.failed_seq == 2

    # Swap lines 1 and 2
    log_path.write_text("\n".join([lines[1], lines[0], lines[2]]) + "\n", encoding="utf-8")
    swapped = verify_log(log_path)
    assert not swapped.valid
    assert swapped.failed_seq == 1


def test_missing_or_corrupt_log_is_rejected(tmp_path: Path) -> None:
    missing = verify_log(tmp_path / "missing.jsonl")
    assert not missing.valid

    corrupt_path = tmp_path / "corrupt.jsonl"
    corrupt_path.write_text("not json\n", encoding="utf-8")
    corrupt = verify_log(corrupt_path)
    assert not corrupt.valid
    assert corrupt.failed_seq == 1


def test_append_refuses_corrupted_tail(tmp_path: Path) -> None:
    log_path = tmp_path / "events.jsonl"
    log = EventLog(log_path)
    log.append("gate", "extract_facts", "allow", "ok")

    line = json.loads(log_path.read_text(encoding="utf-8").strip())
    line["reason"] = "tampered"
    log_path.write_text(json.dumps(line) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="corrupted hash"):
        log.append("gate", "plan", "allow", "next")

