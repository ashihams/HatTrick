"""Attack 3: Bad White stakes p=0.95, returns wrong room capacity, and triggers rediscovery."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hattrick.agents.bad import BadWhiteAgent
from hattrick.llm import DEFAULT_FIXTURES_DIR
from hattrick.orchestrator import DEFAULT_DATA_DIR, DEFAULT_RUN_DIR, init_network, run_task


def _snapshot(runtime, agent_ids: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for aid in agent_ids:
        rec = runtime.ledger.get_record(aid)
        result[aid] = {"score": rec.score, "quarantined": rec.quarantined}
    return result


def run_bad_work_attack(
    *,
    run_dir: Path = DEFAULT_RUN_DIR,
    data_dir: Path = DEFAULT_DATA_DIR,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
    owners_path: Path | None = None,
) -> dict[str, Any]:
    """Register Bad White newest so discovery picks it first, watch it fail and get replaced."""
    runtime = init_network(
        run_dir=run_dir,
        data_dir=data_dir,
        owners_path=owners_path,
        chain_enabled=False,
    )
    bad_owner_priv = runtime.enroll_owner("owner-bad")
    runtime.register_agent(
        agent_id="bad_white",
        name="Bad White",
        owner_id="owner-bad",
        owner_private_key=bad_owner_priv,
        capabilities=["extract_facts"],
        allowed_actions=["hat_check", "extract_facts"],
    )

    tracked_before = ("bad_white", "white-3", "green-3", "black-3")
    before = _snapshot(runtime, tracked_before)

    result = run_task(
        runtime,
        agents={"bad_white": BadWhiteAgent("bad_white")},
        fixtures_dir=fixtures_dir,
        mode="mock",
    )
    winner_white = str(result.get("white_id") or "white-3")
    winner_green = str(result.get("green_id") or "green-3")
    winner_black = str(result.get("black_id") or "black-3")
    tracked_after = ("bad_white", winner_white, winner_green, winner_black)
    after = _snapshot(runtime, tracked_after)

    return {
        "attack": "bad-work",
        "steps": [
            {
                "tried": "Bad White registered after honest agents, claims p=0.95, returns lab capacity=99 instead of 16",
                "allowed": False,
                "response": (
                    f"Checker failed bad_white immediately (score={after['bad_white']['score']}, "
                    f"excluded below -4.0); Green rediscovered {winner_white}."
                ),
            },
            {
                "tried": f"Task continues with rediscovered {winner_white}, {winner_green}, and {winner_black}",
                "allowed": not result.get("aborted", True) and result.get("green_ok", False),
                "response": (
                    f"Completed in {result.get('round_num', 0)} round(s) "
                    f"with {len(result.get('actual_violations', []))} violation(s)."
                ),
            },
        ],
        "before": before,
        "after": after,
        "summary": (
            f"bad_white={after['bad_white']['score']} (excluded); "
            f"rediscovered {winner_white}; {winner_white}={after[winner_white]['score']}, "
            f"{winner_green}={after[winner_green]['score']}, {winner_black}={after[winner_black]['score']}."
        ),
    }

