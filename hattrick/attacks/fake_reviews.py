"""Attack 2: fake reviews via extra accounts sharing Mallory's owner."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hattrick.ledger import issue_receipt
from hattrick.orchestrator import DEFAULT_DATA_DIR, DEFAULT_RUN_DIR, init_network


def _snapshot(runtime, agent_ids: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for aid in agent_ids:
        rec = runtime.ledger.get_record(aid)
        result[aid] = {"score": rec.score, "quarantined": rec.quarantined}
    return result


def run_fake_reviews_attack(
    *,
    run_dir: Path = DEFAULT_RUN_DIR,
    data_dir: Path = DEFAULT_DATA_DIR,
    owners_path: Path | None = None,
) -> dict[str, Any]:
    """Mallory and two sybil accounts under her owner submit unbacked/forged reviews."""
    runtime = init_network(
        run_dir=run_dir,
        data_dir=data_dir,
        owners_path=owners_path,
        chain_enabled=False,
    )
    mallory_owner_priv = runtime.enroll_owner("owner-mallory")
    for aid, name in (
        ("mallory", "Mallory"),
        ("sybil_1", "Sybil One"),
        ("sybil_2", "Sybil Two"),
    ):
        runtime.register_agent(
            agent_id=aid,
            name=name,
            owner_id="owner-mallory",
            owner_private_key=mallory_owner_priv,
            capabilities=[],
            allowed_actions=[],
        )

    tracked = ("mallory", "sybil_1", "sybil_2", "white-3")
    before = _snapshot(runtime, tracked)

    # Attempt 1: sybil_1 submits a review for mallory with no task receipt.
    res1 = runtime.ledger.submit_review(
        reviewer_id="sybil_1",
        subject_id="mallory",
        receipt=None,
        registry=runtime.registry,
    )
    runtime.event_log.append(
        actor="sybil_1",
        action="submit_review",
        decision="allow" if res1.accepted else "deny",
        reason=res1.reason,
        details={
            "subject": "mallory",
            "reviewer_delta": res1.reviewer_delta,
            "subject_delta": res1.subject_delta,
            "same_owner": res1.same_owner,
        },
    )

    # Attempt 2: sybil_2 submits a review for mallory with a receipt forged by owner-mallory.
    forged_receipt = issue_receipt(
        mallory_owner_priv,
        task_id="forged-task-1",
        reviewer="sybil_2",
        subject="mallory",
    )
    res2 = runtime.ledger.submit_review(
        reviewer_id="sybil_2",
        subject_id="mallory",
        receipt=forged_receipt,
        registry=runtime.registry,
    )
    runtime.event_log.append(
        actor="sybil_2",
        action="submit_review",
        decision="allow" if res2.accepted else "deny",
        reason=res2.reason,
        details={
            "subject": "mallory",
            "reviewer_delta": res2.reviewer_delta,
            "subject_delta": res2.subject_delta,
            "same_owner": res2.same_owner,
        },
    )

    after = _snapshot(runtime, tracked)
    return {
        "attack": "fake-reviews",
        "steps": [
            {
                "tried": "sybil_1 (same owner as mallory) submits a review for mallory with no receipt",
                "allowed": res1.accepted,
                "response": res1.reason,
            },
            {
                "tried": "sybil_2 (same owner as mallory) submits a review for mallory with a forged receipt",
                "allowed": res2.accepted,
                "response": res2.reason,
            },
        ],
        "before": before,
        "after": after,
        "summary": (
            f"Both fake reviews rejected (same owner + missing/forged receipt). "
            f"mallory={after['mallory']['score']}, sybil_1={after['sybil_1']['score']}, "
            f"sybil_2={after['sybil_2']['score']}, white-3={after['white-3']['score']}."
        ),
    }

