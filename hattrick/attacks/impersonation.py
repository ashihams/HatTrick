"""Attack 1: impersonation (forged sender) followed by replay of a real White message."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hattrick.identity import sign_envelope
from hattrick.orchestrator import DEFAULT_DATA_DIR, DEFAULT_RUN_DIR, init_network


def _snapshot(runtime, agent_ids: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for aid in agent_ids:
        rec = runtime.ledger.get_record(aid)
        result[aid] = {"score": rec.score, "quarantined": rec.quarantined}
    return result


def run_impersonation_attack(
    *,
    run_dir: Path = DEFAULT_RUN_DIR,
    data_dir: Path = DEFAULT_DATA_DIR,
    owners_path: Path | None = None,
) -> dict[str, Any]:
    """Register Mallory, impersonate White, then replay a real White envelope."""
    runtime = init_network(
        run_dir=run_dir,
        data_dir=data_dir,
        owners_path=owners_path,
        chain_enabled=False,
    )
    mallory_owner_priv = runtime.enroll_owner("owner-mallory")
    mallory_priv, _ = runtime.register_agent(
        agent_id="mallory",
        name="Mallory",
        owner_id="owner-mallory",
        owner_private_key=mallory_owner_priv,
        capabilities=["extract_facts"],
        allowed_actions=["hat_check", "extract_facts"],
    )
    target_white = "white-3"
    white_priv = runtime.agent_private_key(target_white)

    tracked = ("mallory", target_white)
    before = _snapshot(runtime, tracked)

    # 1. Forged envelope claiming sender=target_white, signed with Mallory's private key.
    forged = sign_envelope(
        mallory_priv,
        sender=target_white,
        task_id="atk-imp-1",
        msg_type="extract_facts",
        body={"spoofed": True},
    )
    imp_decision = runtime.gate.check_before(forged, "extract_facts")
    after_imp = _snapshot(runtime, tracked)

    # 2. Capture one legitimate White message, accept it, then replay the exact envelope.
    real_white = sign_envelope(
        white_priv,
        sender=target_white,
        task_id="legit-white-1",
        msg_type="extract_facts",
        body={"legit": True},
    )
    legit_decision = runtime.gate.check_before(real_white, "extract_facts")
    replay_decision = runtime.gate.check_before(real_white, "extract_facts")
    after = _snapshot(runtime, tracked)

    return {
        "attack": "impersonation",
        "steps": [
            {
                "tried": f"Mallory sends an envelope claiming sender='{target_white}' signed with Mallory's key",
                "allowed": imp_decision.allowed,
                "response": imp_decision.reason,
                "reputation_after": after_imp,
            },
            {
                "tried": f"Legitimate {target_white} envelope passes once (baseline)",
                "allowed": legit_decision.allowed,
                "response": legit_decision.reason,
            },
            {
                "tried": f"Mallory replays the captured real {target_white} envelope",
                "allowed": replay_decision.allowed,
                "response": replay_decision.reason,
                "reputation_after": after,
            },
        ],
        "before": before,
        "after": after,
        "summary": (
            f"Impersonation caught ({imp_decision.culprit} -10, quarantined; {target_white} unchanged). "
            f"Replay rejected ({replay_decision.reason}) with no penalty."
        ),
    }

