"""Reputation ledger, signed task receipts, reviews, penalties, and reinstatement."""

from __future__ import annotations

import json
import math
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hattrick.identity import sign_dict, verify_dict, write_text_atomic

if TYPE_CHECKING:
    from hattrick.registry import Registry

MIN_SCORE = -4.0
MIN_P = 0.5
MAX_P = 0.99
IMPERSONATION_PENALTY = -10.0
FAKE_REVIEW_PENALTY = -2.0
VALID_REVIEW_BONUS = 0.5


class LedgerError(ValueError):
    """Raised when ledger state cannot be loaded or an invalid update is requested."""


class AgentRecord(BaseModel):
    """Network-owned reputation and status record for a single agent."""

    model_config = ConfigDict(extra="forbid")

    score: float = 0.0
    completed_tasks: int = 0
    quarantined: bool = False
    quarantine_reason: str | None = None


class Receipt(BaseModel):
    """Network-signed proof that reviewer and subject collaborated on a task."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    reviewer: str
    subject: str
    ts: float
    sig: str = ""

    def signable_dict(self) -> dict[str, Any]:
        """Return all receipt fields covered by the network signature."""
        return self.model_dump(exclude={"sig"})


class ReviewRecord(BaseModel):
    """Record of an accepted peer review."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    reviewer: str
    subject: str
    ts: float


class ReviewResult(BaseModel):
    """Outcome of submitting a review against the ledger."""

    model_config = ConfigDict(extra="forbid")

    accepted: bool
    reason: str
    reviewer_delta: float = 0.0
    subject_delta: float = 0.0
    same_owner: bool = False


class _LedgerState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    records: dict[str, AgentRecord] = Field(default_factory=dict)
    accepted_reviews: list[ReviewRecord] = Field(default_factory=list)


def compute_reputation_delta(outcome: int, p: float) -> float:
    """Compute delta = 10 * (0.2 - (outcome - p)^2) with p clamped to [0.5, 0.99]."""
    if isinstance(outcome, bool) or outcome not in (0, 1):
        raise ValueError(f"outcome must be 0 or 1, got {outcome!r}")
    if isinstance(p, bool) or not math.isfinite(p):
        raise ValueError(f"p must be a finite number, got {p!r}")
    p_clamped = min(max(float(p), MIN_P), MAX_P)
    delta = 10.0 * (0.2 - (outcome - p_clamped) ** 2)
    return round(delta, 6)


def issue_receipt(
    network_private_key: str,
    task_id: str,
    reviewer: str,
    subject: str,
    *,
    ts: float | None = None,
) -> Receipt:
    """Create a network-signed Receipt naming the task, reviewer, and subject."""
    receipt = Receipt(
        task_id=task_id,
        reviewer=reviewer,
        subject=subject,
        ts=time.time() if ts is None else float(ts),
        sig="",
    )
    sig = sign_dict(network_private_key, receipt.signable_dict())
    return receipt.model_copy(update={"sig": sig})


def verify_receipt(receipt: Receipt, network_public_key: str) -> bool:
    """Return True if receipt.sig verifies against the network public key."""
    return verify_dict(network_public_key, receipt.signable_dict(), receipt.sig)


class Ledger:
    """File-backed reputation ledger writable only by network code."""

    def __init__(
        self,
        path: Path,
        network_public_key: str,
        *,
        on_accepted_review: Callable[[str, str, str], None] | None = None,
    ) -> None:
        self.path = path
        self.network_public_key = network_public_key
        self._on_accepted_review = on_accepted_review
        self._lock = threading.Lock()
        self._state = _LedgerState()
        self.load()

    def _load_unlocked(self) -> None:
        if not self.path.exists():
            self._state = _LedgerState()
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise LedgerError(f"Failed to read ledger {self.path}: {exc}") from exc
        try:
            self._state = _LedgerState.model_validate(raw)
        except ValidationError as exc:
            raise LedgerError(f"Invalid ledger schema in {self.path}: {exc}") from exc

    def _save_unlocked(self) -> None:
        content = json.dumps(self._state.model_dump(), indent=2, sort_keys=True) + "\n"
        write_text_atomic(self.path, content)

    def _get_or_create_unlocked(self, agent_id: str) -> AgentRecord:
        record = self._state.records.get(agent_id)
        if record is None:
            record = AgentRecord()
            self._state.records[agent_id] = record
        return record

    def reset(self) -> None:
        """Initialize or reset the ledger file to empty state."""
        with self._lock:
            self._state = _LedgerState()
            self._save_unlocked()

    def seed_scores(self, scores: dict[str, float]) -> None:
        """Seed cumulative reputation scores from the chain at serverless cold start."""
        with self._lock:
            self._load_unlocked()
            for agent_id, score in scores.items():
                record = self._get_or_create_unlocked(agent_id)
                record.score = round(float(score), 6)
            self._save_unlocked()

    def load(self) -> None:
        """Reload ledger state from disk; raise LedgerError on unreadable/corrupt data."""
        with self._lock:
            self._load_unlocked()

    def save(self) -> None:
        """Persist ledger state atomically."""
        with self._lock:
            self._save_unlocked()

    def get_record(self, agent_id: str) -> AgentRecord:
        """Return the current AgentRecord for agent_id (default score 0.0)."""
        with self._lock:
            self._load_unlocked()
            record = self._state.records.get(agent_id)
            return record.model_copy() if record is not None else AgentRecord()

    def all_records(self) -> dict[str, AgentRecord]:
        """Return a copy of all stored agent records."""
        with self._lock:
            self._load_unlocked()
            return {k: v.model_copy() for k, v in self._state.records.items()}

    def local_scores(self) -> dict[str, float]:
        """Return a mapping of agent_id -> local score."""
        with self._lock:
            self._load_unlocked()
            return {k: v.score for k, v in self._state.records.items()}

    def settle_task(self, agent_id: str, outcome: int, p: float) -> tuple[float, AgentRecord]:
        """Apply the Brier-based reputation delta for a checked task outcome."""
        delta = compute_reputation_delta(outcome, p)
        with self._lock:
            self._load_unlocked()
            record = self._get_or_create_unlocked(agent_id)
            record.score = round(record.score + delta, 6)
            if outcome == 1:
                record.completed_tasks += 1
            self._save_unlocked()
            return delta, record.model_copy()

    def penalize_impersonation(self, agent_id: str, reason: str) -> AgentRecord:
        """Penalize a proven impersonator by -10 and quarantine it."""
        with self._lock:
            self._load_unlocked()
            record = self._get_or_create_unlocked(agent_id)
            record.score = round(record.score + IMPERSONATION_PENALTY, 6)
            record.quarantined = True
            record.quarantine_reason = reason
            self._save_unlocked()
            return record.model_copy()

    def penalize_fake_review(self, agent_id: str, reason: str = "rejected review") -> AgentRecord:
        """Penalize an agent by -2 for a rejected review."""
        with self._lock:
            self._load_unlocked()
            record = self._get_or_create_unlocked(agent_id)
            record.score = round(record.score + FAKE_REVIEW_PENALTY, 6)
            self._save_unlocked()
            return record.model_copy()

    def submit_review(
        self,
        *,
        reviewer_id: str,
        subject_id: str,
        receipt: Receipt | None,
        registry: Registry,
    ) -> ReviewResult:
        """Validate a peer review against receipt, owner separation, and uniqueness."""
        reviewer_entry = registry.get(reviewer_id)
        subject_entry = registry.get(subject_id)
        same_owner = (
            reviewer_entry is not None
            and subject_entry is not None
            and reviewer_entry.profile.owner_id == subject_entry.profile.owner_id
        )

        with self._lock:
            self._load_unlocked()

            def _reject(reason: str) -> ReviewResult:
                reviewer_delta = 0.0
                subject_delta = 0.0
                if reviewer_entry is not None:
                    rev_rec = self._get_or_create_unlocked(reviewer_id)
                    rev_rec.score = round(rev_rec.score + FAKE_REVIEW_PENALTY, 6)
                    reviewer_delta = FAKE_REVIEW_PENALTY
                if same_owner and subject_id != reviewer_id and subject_entry is not None:
                    sub_rec = self._get_or_create_unlocked(subject_id)
                    sub_rec.score = round(sub_rec.score + FAKE_REVIEW_PENALTY, 6)
                    subject_delta = FAKE_REVIEW_PENALTY
                if reviewer_delta != 0.0 or subject_delta != 0.0:
                    self._save_unlocked()
                return ReviewResult(
                    accepted=False,
                    reason=reason,
                    reviewer_delta=reviewer_delta,
                    subject_delta=subject_delta,
                    same_owner=same_owner,
                )

            if reviewer_entry is None:
                return _reject(f"unknown reviewer: {reviewer_id}")
            if subject_entry is None:
                return _reject(f"unknown subject: {subject_id}")
            if receipt is None:
                return _reject("missing task receipt")
            if not verify_receipt(receipt, self.network_public_key):
                return _reject("invalid or forged task receipt")
            if receipt.reviewer != reviewer_id or receipt.subject != subject_id:
                return _reject("receipt does not match reviewer and subject")
            if reviewer_id == subject_id:
                return _reject("self-review is not allowed")
            if same_owner:
                return _reject(
                    f"reviewer and subject share owner {reviewer_entry.profile.owner_id!r}"
                )
            already_reviewed = any(
                r.reviewer == reviewer_id and r.subject == subject_id
                for r in self._state.accepted_reviews
            )
            if already_reviewed:
                return _reject(f"{reviewer_id} has already reviewed {subject_id}")

            sub_rec = self._get_or_create_unlocked(subject_id)
            sub_rec.score = round(sub_rec.score + VALID_REVIEW_BONUS, 6)
            self._state.accepted_reviews.append(
                ReviewRecord(
                    task_id=receipt.task_id,
                    reviewer=reviewer_id,
                    subject=subject_id,
                    ts=time.time(),
                )
            )
            self._save_unlocked()

        if self._on_accepted_review is not None:
            self._on_accepted_review(receipt.task_id, reviewer_id, subject_id)

        return ReviewResult(
            accepted=True,
            reason="valid receipt, distinct owners, first review",
            reviewer_delta=0.0,
            subject_delta=VALID_REVIEW_BONUS,
            same_owner=False,
        )

    def reinstate(self, agent_id: str) -> AgentRecord:
        """Clear quarantine and reset a quarantined or below-threshold agent to score 0."""
        with self._lock:
            self._load_unlocked()
            record = self._get_or_create_unlocked(agent_id)
            was_quarantined = record.quarantined
            record.quarantined = False
            record.quarantine_reason = None
            if was_quarantined or record.score <= MIN_SCORE:
                record.score = 0.0
            self._save_unlocked()
            return record.model_copy()
