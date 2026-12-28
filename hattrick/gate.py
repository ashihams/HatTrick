"""Fail-closed action gate enforcing stop flags, identity, permissions, and reputation."""

from __future__ import annotations

import json
import math
import threading
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from hattrick.chain import ChainError, SepoliaHub
from hattrick.identity import Envelope, identify_signer, verify_envelope, write_text_atomic
from hattrick.ledger import MIN_SCORE, Ledger
from hattrick.log import EventLog
from hattrick.registry import Registry

TIMESTAMP_WINDOW_S = 60.0
GatePhase = Literal["before", "after"]


class GateError(ValueError):
    """Raised when gate control or nonce state is missing, unreadable, or corrupt."""


class GateDecision(BaseModel):
    """Allow/deny outcome returned by the gate with an audit reason."""

    model_config = ConfigDict(extra="forbid")

    allowed: bool
    reason: str
    culprit: str | None = None
    replayed: bool = False


class ControlStore:
    """File-backed stop/resume flags shared across CLI and web UI."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def reset(self) -> None:
        """Initialize control.json with no stopped agents."""
        with self._lock:
            write_text_atomic(self.path, json.dumps({"stopped": []}, indent=2) + "\n")

    def _read_unlocked(self) -> set[str]:
        if not self.path.exists():
            raise GateError(f"Control file missing: {self.path}")
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise GateError(f"Failed to read control file {self.path}: {exc}") from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("stopped"), list):
            raise GateError(f"Invalid control schema in {self.path}")
        stopped = raw["stopped"]
        if not all(isinstance(item, str) and item.strip() for item in stopped):
            raise GateError(f"Invalid stopped list entries in {self.path}")
        return set(stopped)

    def read_stopped(self) -> set[str]:
        """Return the set of currently stopped targets (agent IDs and/or 'all')."""
        with self._lock:
            return self._read_unlocked()

    def stop(self, target: str) -> None:
        """Set the stop flag for an agent id or 'all'."""
        if not target.strip():
            raise GateError("Stop target must be non-empty")
        with self._lock:
            stopped = self._read_unlocked()
            stopped.add(target)
            payload = {"stopped": sorted(stopped)}
            write_text_atomic(self.path, json.dumps(payload, indent=2) + "\n")

    def resume(self, target: str, *, agent_ids: list[str] | None = None) -> None:
        """Clear a stop flag, expanding a global stop when one agent resumes."""
        with self._lock:
            stopped = self._read_unlocked()
            if target == "all":
                stopped.discard("all")
            elif "all" in stopped and agent_ids is not None:
                stopped.remove("all")
                stopped.update(agent_id for agent_id in agent_ids if agent_id != target)
            stopped.discard(target)
            payload = {"stopped": sorted(stopped)}
            write_text_atomic(self.path, json.dumps(payload, indent=2) + "\n")

    def is_stopped(self, agent_id: str) -> tuple[bool, str | None]:
        """Check whether 'all' or agent_id is currently stopped."""
        stopped = self.read_stopped()
        if "all" in stopped:
            return True, "stop flag set for all"
        if agent_id in stopped:
            return True, f"stop flag set for {agent_id}"
        return False, None


class NonceStore:
    """File-backed seen-nonce store preventing replay attacks across runs and processes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def reset(self) -> None:
        """Initialize nonces.json as an empty map."""
        with self._lock:
            write_text_atomic(self.path, "{}\n")

    def _read_unlocked(self) -> dict[str, float]:
        if not self.path.exists():
            raise GateError(f"Nonce store missing: {self.path}")
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise GateError(f"Failed to read nonce store {self.path}: {exc}") from exc
        if not isinstance(raw, dict):
            raise GateError(f"Invalid nonce store schema in {self.path}")
        parsed: dict[str, float] = {}
        for nonce, ts in raw.items():
            if not isinstance(nonce, str) or isinstance(ts, bool) or not isinstance(ts, (int, float)):
                raise GateError(f"Invalid nonce entry in {self.path}")
            parsed[nonce] = float(ts)
        return parsed

    def has(self, nonce: str) -> bool:
        """Return True if nonce has already been recorded."""
        with self._lock:
            return nonce in self._read_unlocked()

    def check_and_record(self, nonce: str, ts: float) -> bool:
        """Atomically record nonce if unseen. Returns True if newly recorded, False if replay."""
        with self._lock:
            seen = self._read_unlocked()
            if nonce in seen:
                return False
            seen[nonce] = float(ts)
            write_text_atomic(self.path, json.dumps(seen, sort_keys=True) + "\n")
            return True


class Gate:
    """Checks stop flags, identity/replay/window, permissions, and reputation on every action."""

    def __init__(
        self,
        *,
        registry: Registry,
        ledger: Ledger,
        control: ControlStore,
        nonces: NonceStore,
        event_log: EventLog,
        chain: SepoliaHub | None = None,
        timestamp_window_s: float = TIMESTAMP_WINDOW_S,
    ) -> None:
        self.registry = registry
        self.ledger = ledger
        self.control = control
        self.nonces = nonces
        self.event_log = event_log
        self.chain = chain
        self.timestamp_window_s = timestamp_window_s

    def _log_decision(
        self,
        actor: str,
        action: str,
        decision: GateDecision,
        details: dict[str, Any] | None = None,
    ) -> GateDecision:
        try:
            self.event_log.append(
                actor=actor,
                action=action,
                decision="allow" if decision.allowed else "deny",
                reason=decision.reason,
                details=details,
            )
        except ChainError as exc:
            if not decision.allowed:
                return decision
            return GateDecision(
                allowed=False,
                reason=f"chain error: {exc}",
                culprit=decision.culprit,
                replayed=decision.replayed,
            )
        except Exception as exc:
            return GateDecision(
                allowed=False,
                reason=f"audit log failure: {exc}",
                culprit=decision.culprit,
                replayed=decision.replayed,
            )
        return decision

    def _check_policy_unlocked(self, agent_id: str, action: str) -> GateDecision | None:
        """Verify stop flag, allowed_actions, quarantine, and minimum score.

        Returns a deny GateDecision on failure, or None when policy checks pass.
        """
        if not self.registry.path.exists():
            return GateDecision(allowed=False, reason=f"registry file missing: {self.registry.path}")
        if not self.ledger.path.exists():
            return GateDecision(allowed=False, reason=f"ledger file missing: {self.ledger.path}")

        stopped, stop_reason = self.control.is_stopped(agent_id)
        if stopped:
            return GateDecision(allowed=False, reason=stop_reason or "stopped")

        if self.chain is not None and self.chain.is_revoked(agent_id):
            return GateDecision(allowed=False, reason=f"agent {agent_id} is revoked on Sepolia")

        self.registry.load()
        profile = self.registry.get_profile(agent_id)
        if profile is None:
            return GateDecision(allowed=False, reason=f"unknown agent: {agent_id}")

        if action not in profile.allowed_actions:
            return GateDecision(
                allowed=False,
                reason=f"action {action!r} not in allowed_actions",
            )

        record = self.ledger.get_record(agent_id)
        if record.quarantined:
            detail = f" ({record.quarantine_reason})" if record.quarantine_reason else ""
            return GateDecision(allowed=False, reason=f"agent quarantined{detail}")
        if record.score <= MIN_SCORE:
            return GateDecision(
                allowed=False,
                reason=f"score {record.score} below minimum {MIN_SCORE}",
            )
        return None

    def check_eligibility(self, agent_id: str, action: str) -> GateDecision:
        """Check stop flag, allowed_actions, quarantine, and reputation for discovery."""
        details: dict[str, Any] = {"phase": "discovery"}
        try:
            denied = self._check_policy_unlocked(agent_id, action)
            decision = denied if denied is not None else GateDecision(allowed=True, reason="eligible")
        except ChainError as exc:
            decision = GateDecision(allowed=False, reason=f"chain error: {exc}")
        except Exception as exc:
            decision = GateDecision(allowed=False, reason=f"gate error: {exc}")
        return self._log_decision(agent_id, action, decision, details)

    def check(
        self,
        envelope: Envelope,
        action: str,
        *,
        phase: GatePhase = "before",
        consume_nonce: bool | None = None,
        now: float | None = None,
    ) -> GateDecision:
        """Run all four gate checks for an envelope action and log allow/deny."""
        if consume_nonce is None:
            consume_nonce = phase == "before"
        current_ts = time.time() if now is None else float(now)
        details: dict[str, Any] = {
            "phase": phase,
            "task_id": envelope.task_id,
            "type": envelope.type,
            "nonce": envelope.nonce,
        }
        try:
            if not self.registry.path.exists():
                return self._log_decision(
                    envelope.sender,
                    action,
                    GateDecision(allowed=False, reason=f"registry file missing: {self.registry.path}"),
                    details,
                )
            if not self.ledger.path.exists():
                return self._log_decision(
                    envelope.sender,
                    action,
                    GateDecision(allowed=False, reason=f"ledger file missing: {self.ledger.path}"),
                    details,
                )

            # 1. Stop / revoke flag check (local first, then on-chain Sepolia if enabled)
            stopped, stop_reason = self.control.is_stopped(envelope.sender)
            if stopped:
                return self._log_decision(
                    envelope.sender,
                    action,
                    GateDecision(allowed=False, reason=stop_reason or "stopped"),
                    details,
                )
            if self.chain is not None and self.chain.is_revoked(envelope.sender):
                return self._log_decision(
                    envelope.sender,
                    action,
                    GateDecision(
                        allowed=False,
                        reason=f"agent {envelope.sender} is revoked on Sepolia",
                    ),
                    details,
                )

            # 2. Identity, signature, timestamp window, and nonce replay check
            self.registry.load()
            public_keys = self.registry.public_keys()
            claimed_pub = public_keys.get(envelope.sender)
            if claimed_pub is None or not verify_envelope(envelope, claimed_pub):
                culprit = identify_signer(envelope, public_keys)
                if culprit is not None:
                    reason = (
                        f"impersonation detected: signed by {culprit!r} "
                        f"claiming {envelope.sender!r}"
                    )
                    self.ledger.penalize_impersonation(culprit, reason)
                    details["culprit"] = culprit
                    return self._log_decision(
                        envelope.sender,
                        action,
                        GateDecision(allowed=False, reason=reason, culprit=culprit),
                        details,
                    )
                if claimed_pub is None:
                    reason = f"unknown sender: {envelope.sender!r}"
                else:
                    reason = f"invalid signature for claimed sender {envelope.sender!r}"
                return self._log_decision(
                    envelope.sender,
                    action,
                    GateDecision(allowed=False, reason=reason),
                    details,
                )

            if not envelope.nonce.strip():
                return self._log_decision(
                    envelope.sender,
                    action,
                    GateDecision(allowed=False, reason="missing nonce"),
                    details,
                )
            if not math.isfinite(envelope.ts):
                return self._log_decision(
                    envelope.sender,
                    action,
                    GateDecision(allowed=False, reason="invalid timestamp"),
                    details,
                )
            if abs(current_ts - envelope.ts) > self.timestamp_window_s:
                return self._log_decision(
                    envelope.sender,
                    action,
                    GateDecision(
                        allowed=False,
                        reason=f"timestamp outside {int(self.timestamp_window_s)}s window",
                    ),
                    details,
                )
            if consume_nonce:
                if not self.nonces.check_and_record(envelope.nonce, envelope.ts):
                    return self._log_decision(
                        envelope.sender,
                        action,
                        GateDecision(allowed=False, reason="replayed nonce", replayed=True),
                        details,
                    )
            else:
                # Ensure nonce store is still readable/valid even when not consuming.
                _ = self.nonces.has(envelope.nonce)

            # 3. Permission check & 4. Reputation / quarantine check
            profile = self.registry.get_profile(envelope.sender)
            if profile is None:
                return self._log_decision(
                    envelope.sender,
                    action,
                    GateDecision(allowed=False, reason=f"unknown sender: {envelope.sender!r}"),
                    details,
                )
            if action not in profile.allowed_actions:
                return self._log_decision(
                    envelope.sender,
                    action,
                    GateDecision(
                        allowed=False,
                        reason=f"action {action!r} not in allowed_actions",
                    ),
                    details,
                )

            record = self.ledger.get_record(envelope.sender)
            if record.quarantined:
                detail = f" ({record.quarantine_reason})" if record.quarantine_reason else ""
                return self._log_decision(
                    envelope.sender,
                    action,
                    GateDecision(allowed=False, reason=f"agent quarantined{detail}"),
                    details,
                )
            if record.score <= MIN_SCORE:
                return self._log_decision(
                    envelope.sender,
                    action,
                    GateDecision(
                        allowed=False,
                        reason=f"score {record.score} below minimum {MIN_SCORE}",
                    ),
                    details,
                )

            decision = GateDecision(allowed=True, reason="ok")
        except ChainError as exc:
            decision = GateDecision(allowed=False, reason=f"chain error: {exc}")
        except Exception as exc:
            decision = GateDecision(allowed=False, reason=f"gate error: {exc}")
        return self._log_decision(envelope.sender, action, decision, details)

    def check_before(
        self,
        envelope: Envelope,
        action: str,
        *,
        now: float | None = None,
    ) -> GateDecision:
        """Run pre-action gate check (consumes nonce on valid, in-window envelope)."""
        return self.check(envelope, action, phase="before", consume_nonce=True, now=now)

    def check_after(
        self,
        envelope: Envelope,
        action: str,
        *,
        consume_nonce: bool = False,
        now: float | None = None,
    ) -> GateDecision:
        """Run post-call gate check (re-verifies stop, identity, permissions, reputation)."""
        return self.check(envelope, action, phase="after", consume_nonce=consume_nonce, now=now)

