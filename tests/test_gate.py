"""Milestone 2 tests for the fail-closed action gate."""

from __future__ import annotations

import time
from pathlib import Path

from hattrick.gate import ControlStore, Gate, NonceStore
from hattrick.identity import generate_keypair, sign_envelope
from hattrick.ledger import Ledger
from hattrick.log import EventLog
from hattrick.registry import Registry, create_signed_profile


def _setup_gate(tmp_path: Path):
    _, net_pub = generate_keypair()
    o1_priv, o1_pub = generate_keypair()
    o2_priv, o2_pub = generate_keypair()
    owners = {"owner-1": o1_pub, "owner-2": o2_pub}

    registry = Registry(tmp_path / "registry.json", owners)
    ledger = Ledger(tmp_path / "ledger.json", net_pub)
    ledger.reset()
    control = ControlStore(tmp_path / "control.json")
    control.reset()
    nonces = NonceStore(tmp_path / "nonces.json")
    nonces.reset()
    event_log = EventLog(tmp_path / "events.jsonl")

    w_priv, w_pub = generate_keypair()
    m_priv, m_pub = generate_keypair()
    registry.register(
        create_signed_profile(
            agent_id="white",
            name="White",
            owner_id="owner-1",
            owner_private_key=o1_priv,
            public_key=w_pub,
            capabilities=["extract_facts"],
            allowed_actions=["extract_facts"],
        )
    )
    registry.register(
        create_signed_profile(
            agent_id="mallory",
            name="Mallory",
            owner_id="owner-2",
            owner_private_key=o2_priv,
            public_key=m_pub,
            capabilities=["extract_facts"],
            allowed_actions=["extract_facts"],
        )
    )

    gate = Gate(
        registry=registry,
        ledger=ledger,
        control=control,
        nonces=nonces,
        event_log=event_log,
    )
    return gate, registry, ledger, control, nonces, event_log, w_priv, m_priv


def test_allow_before_and_after_valid_action(tmp_path: Path) -> None:
    gate, _, _, _, _, event_log, w_priv, _ = _setup_gate(tmp_path)
    now = time.time()
    env = sign_envelope(w_priv, "white", "t1", "facts", {"ok": True}, nonce="n-1", ts=now)

    before = gate.check_before(env, "extract_facts", now=now)
    assert before.allowed
    after = gate.check_after(env, "extract_facts", now=now)
    assert after.allowed

    events = event_log.read_all()
    assert [e.decision for e in events] == ["allow", "allow"]
    assert event_log.verify().valid


def test_stop_agent_and_stop_all_are_denied(tmp_path: Path) -> None:
    gate, _, _, control, _, _, w_priv, _ = _setup_gate(tmp_path)
    now = time.time()
    env = sign_envelope(w_priv, "white", "t1", "facts", {}, nonce="n-stop-1", ts=now)

    control.stop("white")
    denied_agent = gate.check_before(env, "extract_facts", now=now)
    assert not denied_agent.allowed
    assert "white" in denied_agent.reason

    control.resume("white")
    control.stop("all")
    denied_all = gate.check_before(env, "extract_facts", now=now)
    assert not denied_all.allowed
    assert "all" in denied_all.reason

    # Post-call check catches stop triggered mid-flight.
    control.resume("all")
    assert gate.check_before(env, "extract_facts", now=now).allowed
    control.stop("white")
    denied_after = gate.check_after(env, "extract_facts", now=now)
    assert not denied_after.allowed


def test_bad_permission_is_denied(tmp_path: Path) -> None:
    gate, _, _, _, _, _, w_priv, _ = _setup_gate(tmp_path)
    now = time.time()
    env = sign_envelope(w_priv, "white", "t1", "review", {}, nonce="n-perm", ts=now)

    decision = gate.check_before(env, "review", now=now)
    assert not decision.allowed
    assert "allowed_actions" in decision.reason


def test_replay_and_expired_timestamp_are_denied_without_penalty(tmp_path: Path) -> None:
    gate, _, ledger, _, _, _, w_priv, _ = _setup_gate(tmp_path)
    now = time.time()
    env = sign_envelope(w_priv, "white", "t1", "facts", {}, nonce="n-replay", ts=now)

    assert gate.check_before(env, "extract_facts", now=now).allowed
    replay = gate.check_before(env, "extract_facts", now=now)
    assert not replay.allowed
    assert replay.replayed
    assert "replay" in replay.reason.lower()
    assert ledger.get_record("white").score == 0.0

    stale = sign_envelope(w_priv, "white", "t1", "facts", {}, nonce="n-stale", ts=now - 61.0)
    stale_dec = gate.check_before(stale, "extract_facts", now=now)
    assert not stale_dec.allowed
    assert "60s" in stale_dec.reason
    assert ledger.get_record("white").score == 0.0


def test_impersonation_penalizes_culprit_not_claimed_sender(tmp_path: Path) -> None:
    gate, _, ledger, _, _, _, _, m_priv = _setup_gate(tmp_path)
    now = time.time()
    forged = sign_envelope(m_priv, "white", "t1", "facts", {"fake": True}, nonce="n-imp", ts=now)

    decision = gate.check_before(forged, "extract_facts", now=now)
    assert not decision.allowed
    assert decision.culprit == "mallory"
    assert ledger.get_record("mallory").score == -10.0
    assert ledger.get_record("mallory").quarantined
    assert ledger.get_record("white").score == 0.0
    assert not ledger.get_record("white").quarantined


def test_low_score_and_boundary_minus_four(tmp_path: Path) -> None:
    gate, _, ledger, _, _, _, w_priv, _ = _setup_gate(tmp_path)
    now = time.time()

    # Exactly -4.0 is excluded at discovery and before/after action checks.
    ledger.penalize_fake_review("white")
    ledger.penalize_fake_review("white")
    assert ledger.get_record("white").score == -4.0
    ok_env = sign_envelope(w_priv, "white", "t1", "facts", {}, nonce="n-at-4", ts=now)
    eligible = gate.check_eligibility("white", "extract_facts")
    assert not eligible.allowed
    assert "below minimum" in eligible.reason
    denied_before = gate.check_before(ok_env, "extract_facts", now=now)
    assert not denied_before.allowed
    assert "below minimum" in denied_before.reason
    denied_after = gate.check_after(ok_env, "extract_facts", now=now)
    assert not denied_after.allowed
    assert "below minimum" in denied_after.reason

    # Below -4.0 (-6.0) is denied.
    ledger.penalize_fake_review("white")
    bad_env = sign_envelope(w_priv, "white", "t1", "facts", {}, nonce="n-below-4", ts=now)
    denied = gate.check_before(bad_env, "extract_facts", now=now)
    assert not denied.allowed
    assert "below minimum" in denied.reason


def test_corrupt_or_missing_control_state_fails_closed(tmp_path: Path) -> None:
    gate, _, _, control, _, _, w_priv, _ = _setup_gate(tmp_path)
    now = time.time()
    env = sign_envelope(w_priv, "white", "t1", "facts", {}, nonce="n-err", ts=now)

    control.path.write_text("{corrupt", encoding="utf-8")
    denied_corrupt = gate.check_before(env, "extract_facts", now=now)
    assert not denied_corrupt.allowed
    assert "gate error" in denied_corrupt.reason

    control.path.unlink()
    denied_missing = gate.check_before(env, "extract_facts", now=now)
    assert not denied_missing.allowed
    assert "gate error" in denied_missing.reason


def test_corrupt_event_log_turns_allow_into_deny(tmp_path: Path) -> None:
    gate, _, _, _, _, event_log, w_priv, _ = _setup_gate(tmp_path)
    event_log.path.write_text("not-valid-json\n", encoding="utf-8")
    now = time.time()
    env = sign_envelope(w_priv, "white", "t1", "facts", {}, nonce="n-log-bad", ts=now)

    denied = gate.check_before(env, "extract_facts", now=now)
    assert not denied.allowed
    assert "audit log failure" in denied.reason


def test_discovery_uses_gate_and_logs_selection(tmp_path: Path) -> None:
    gate, registry, ledger, control, _, event_log, _, _ = _setup_gate(tmp_path)
    # Equal score and completed -> mallory (registered newest) selected first.
    winner = registry.discover(
        "extract_facts",
        eligibility_check=lambda aid, act: (
            (d := gate.check_eligibility(aid, act)).allowed,
            d.reason,
        ),
        score_lookup=lambda aid: (
            (r := ledger.get_record(aid)).score,
            r.completed_tasks,
        ),
        event_log=event_log,
    )
    assert winner is not None and winner.profile.id == "mallory"

    # Stopping mallory causes discovery to pick white.
    control.stop("mallory")
    winner2 = registry.discover(
        "extract_facts",
        eligibility_check=lambda aid, act: (
            (d := gate.check_eligibility(aid, act)).allowed,
            d.reason,
        ),
        score_lookup=lambda aid: (
            (r := ledger.get_record(aid)).score,
            r.completed_tasks,
        ),
        event_log=event_log,
    )
    assert winner2 is not None and winner2.profile.id == "white"
    assert event_log.verify().valid

