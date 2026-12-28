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

    tracked = ("bad_white", "white", "green", "black")
    before = _snapshot(runtime, tracked)

    result = run_task(
        runtime,
        agents={"bad_white": BadWhiteAgent("bad_white")},
        fixtures_dir=fixtures_dir,
        mode="mock",
    )
    after = _snapshot(runtime, tracked)
    winner_white = result.get("white_id")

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
                "tried": "Task continues with rediscovered honest White, Green, and Black",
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
            f"rediscovered {winner_white}; white={after['white']['score']}, "
            f"green={after['green']['score']}, black={after['black']['score']}."
        ),
    }

