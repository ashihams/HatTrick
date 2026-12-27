"""Milestone 2 tests for reputation math, receipts, reviews, penalties, and reinstatement."""

from __future__ import annotations

from pathlib import Path

import pytest

from hattrick.identity import generate_keypair
from hattrick.ledger import (
    Ledger,
    LedgerError,
    compute_reputation_delta,
    issue_receipt,
    verify_receipt,
)
from hattrick.registry import Registry, create_signed_profile


def _setup_network(tmp_path: Path):
    net_priv, net_pub = generate_keypair()
    o1_priv, o1_pub = generate_keypair()
    o2_priv, o2_pub = generate_keypair()
    owners = {"owner-1": o1_pub, "owner-2": o2_pub}
    registry = Registry(tmp_path / "registry.json", owners)
    ledger = Ledger(tmp_path / "ledger.json", net_pub)
    ledger.reset()

    def add_agent(agent_id: str, name: str, owner_id: str, owner_priv: str):
        _, pub = generate_keypair()
        profile = create_signed_profile(
            agent_id=agent_id,
            name=name,
            owner_id=owner_id,
            owner_private_key=owner_priv,
            public_key=pub,
            capabilities=["review"],
            allowed_actions=["review"],
        )
        registry.register(profile)

    add_agent("white", "White", "owner-1", o1_priv)
    add_agent("mallory", "Mallory", "owner-2", o2_priv)
    add_agent("sybil1", "Sybil1", "owner-2", o2_priv)
    return net_priv, net_pub, registry, ledger


def test_compute_reputation_delta_and_clamping() -> None:
    assert compute_reputation_delta(1, 0.8) == 1.6
    assert compute_reputation_delta(0, 0.8) == -4.4
    assert compute_reputation_delta(0, 0.95) == -7.025
    # Clamping to [0.5, 0.99]
    assert compute_reputation_delta(1, 0.1) == compute_reputation_delta(1, 0.5)
    assert compute_reputation_delta(1, 1.5) == compute_reputation_delta(1, 0.99)

    with pytest.raises(ValueError, match="outcome must be 0 or 1"):
        compute_reputation_delta(2, 0.8)
    with pytest.raises(ValueError, match="outcome must be 0 or 1"):
        compute_reputation_delta(True, 0.8)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="finite number"):
        compute_reputation_delta(1, float("nan"))


def test_settle_task_updates_score_and_completed_tasks(tmp_path: Path) -> None:
    _, _, _, ledger = _setup_network(tmp_path)
    delta, rec = ledger.settle_task("white", 1, 0.8)
    assert delta == 1.6
    assert rec.score == 1.6
    assert rec.completed_tasks == 1

    delta2, rec2 = ledger.settle_task("white", 0, 0.8)
    assert delta2 == -4.4
    assert rec2.score == -2.8
    assert rec2.completed_tasks == 1


def test_receipt_signing_and_tamper_rejection(tmp_path: Path) -> None:
    net_priv, net_pub, _, _ = _setup_network(tmp_path)
    _, other_pub = generate_keypair()

    receipt = issue_receipt(net_priv, "t1", "white", "mallory", ts=10.0)
    assert verify_receipt(receipt, net_pub)
    assert not verify_receipt(receipt, other_pub)
    assert not verify_receipt(receipt.model_copy(update={"subject": "sybil1"}), net_pub)


def test_valid_review_adds_bonus_once(tmp_path: Path) -> None:
    net_priv, _, registry, ledger = _setup_network(tmp_path)
    receipt = issue_receipt(net_priv, "t1", "white", "mallory")

    first = ledger.submit_review(
        reviewer_id="white",
        subject_id="mallory",
        receipt=receipt,
        registry=registry,
    )
    assert first.accepted
    assert first.subject_delta == 0.5
    assert ledger.get_record("mallory").score == 0.5
    assert ledger.get_record("white").score == 0.0

    # Second review from same reviewer for same subject is rejected; distinct owners => subject not penalized.
    second_receipt = issue_receipt(net_priv, "t2", "white", "mallory")
    dup = ledger.submit_review(
        reviewer_id="white",
        subject_id="mallory",
        receipt=second_receipt,
        registry=registry,
    )
    assert not dup.accepted
    assert dup.reviewer_delta == -2.0
    assert dup.subject_delta == 0.0
    assert ledger.get_record("white").score == -2.0
    assert ledger.get_record("mallory").score == 0.5


def test_fake_review_penalizes_same_owner_subject_only(tmp_path: Path) -> None:
    net_priv, _, registry, ledger = _setup_network(tmp_path)

    # No receipt, same owner -> both reviewer and subject lose -2.
    same = ledger.submit_review(
        reviewer_id="sybil1",
        subject_id="mallory",
        receipt=None,
        registry=registry,
    )
    assert not same.accepted
    assert same.same_owner
    assert same.reviewer_delta == -2.0
    assert same.subject_delta == -2.0
    assert ledger.get_record("sybil1").score == -2.0
    assert ledger.get_record("mallory").score == -2.0

    # Forged receipt, different owner -> only reviewer loses -2.
    rogue_priv, _ = generate_keypair()
    forged = issue_receipt(rogue_priv, "t-fake", "mallory", "white")
    diff = ledger.submit_review(
        reviewer_id="mallory",
        subject_id="white",
        receipt=forged,
        registry=registry,
    )
    assert not diff.accepted
    assert not diff.same_owner
    assert diff.reviewer_delta == -2.0
    assert diff.subject_delta == 0.0
    assert ledger.get_record("mallory").score == -4.0
    assert ledger.get_record("white").score == 0.0


def test_self_review_penalizes_once(tmp_path: Path) -> None:
    net_priv, _, registry, ledger = _setup_network(tmp_path)
    receipt = issue_receipt(net_priv, "t1", "mallory", "mallory")
    res = ledger.submit_review(
        reviewer_id="mallory",
        subject_id="mallory",
        receipt=receipt,
        registry=registry,
    )
    assert not res.accepted
    assert ledger.get_record("mallory").score == -2.0


def test_quarantine_and_reinstate(tmp_path: Path) -> None:
    _, _, _, ledger = _setup_network(tmp_path)
    quarantined = ledger.penalize_impersonation("mallory", "impersonation")
    assert quarantined.quarantined
    assert quarantined.score == -10.0

    reinstated = ledger.reinstate("mallory")
    assert not reinstated.quarantined
    assert reinstated.score == 0.0
    assert reinstated.quarantine_reason is None


def test_corrupted_ledger_raises(tmp_path: Path) -> None:
    _, net_pub = generate_keypair()
    path = tmp_path / "ledger.json"
    path.write_text("{bad-json", encoding="utf-8")
    with pytest.raises(LedgerError, match="Failed to read ledger"):
        Ledger(path, net_pub)

