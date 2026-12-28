"""Stage 2 tests for gated read-only LangChain agent tools (no truth.json, max 6 calls)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from hattrick.checker import Facts, Plan
from hattrick.orchestrator import init_network
from hattrick.tools import (
    BLACK_TOOLS,
    GREEN_TOOLS,
    MAX_TOOL_CALLS_PER_TURN,
    WHITE_TOOLS,
    ToolDenied,
    ToolGuard,
    ToolLimitExceeded,
    make_black_tools,
    make_green_tools,
    make_white_tools,
)


def _setup(tmp_path: Path):
    root = Path(__file__).resolve().parent.parent
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(root / "data" / "brief.md", data_dir / "brief.md")
    shutil.copy2(root / "data" / "truth.json", data_dir / "truth.json")
    shutil.copy2(root / "data" / "agents.json", data_dir / "agents.json")
    rt = init_network(run_dir=tmp_path / ".run", data_dir=data_dir, chain_enabled=False)
    facts = Facts.model_validate_json((root / "fixtures" / "white_facts.json").read_text("utf-8"))
    plan = Plan.model_validate_json((root / "fixtures" / "green_plan_r2.json").read_text("utf-8")).model_dump()
    brief = (data_dir / "brief.md").read_text("utf-8")
    return rt, brief, facts, plan


def test_role_tool_sets_are_exact_and_readonly(tmp_path: Path) -> None:
    rt, brief, facts, _ = _setup(tmp_path)
    wg = ToolGuard(
        agent_id="white-3",
        owner_action="extract_facts",
        task_id="t1",
        allowed_tools=WHITE_TOOLS,
        gate=rt.gate,
        agent_private_key=rt.agent_private_key("white-3"),
    )
    gg = ToolGuard(
        agent_id="green-3",
        owner_action="plan",
        task_id="t1",
        allowed_tools=GREEN_TOOLS,
        gate=rt.gate,
        agent_private_key=rt.agent_private_key("green-3"),
    )
    bg = ToolGuard(
        agent_id="black-3",
        owner_action="review",
        task_id="t1",
        allowed_tools=BLACK_TOOLS,
        gate=rt.gate,
        agent_private_key=rt.agent_private_key("black-3"),
    )

    assert {t.name for t in make_white_tools(brief, wg)} == {"read_brief_section"}
    assert {t.name for t in make_green_tools(facts, gg)} == {"room_load", "total_fees"}
    assert {t.name for t in make_black_tools(facts, bg)} == {"room_load", "total_fees", "get_room"}


def test_denied_and_over_limit_tool_calls_are_logged(tmp_path: Path) -> None:
    rt, brief, facts, plan = _setup(tmp_path)
    gg = ToolGuard(
        agent_id="green-3",
        owner_action="plan",
        task_id="t-tools",
        allowed_tools=GREEN_TOOLS,
        gate=rt.gate,
        agent_private_key=rt.agent_private_key("green-3"),
    )
    gtools = {t.name: t for t in make_green_tools(facts, gg)}

    # Disallowed tool (get_room / truth checker) is denied and logged.
    with pytest.raises(ToolDenied, match="not permitted"):
        gg.invoke("get_room", {"room_id": "lab"}, lambda: None)

    # First 6 valid tool calls succeed.
    for _ in range(MAX_TOOL_CALLS_PER_TURN):
        fees = gtools["total_fees"].invoke({"plan": plan})
        assert fees == 500

    # 7th call is denied and logged.
    with pytest.raises(ToolLimitExceeded, match="limit exceeded"):
        gtools["room_load"].invoke({"plan": plan})

    # Stopped agent's tool call is denied and logged.
    wg = ToolGuard(
        agent_id="white-3",
        owner_action="extract_facts",
        task_id="t-tools",
        allowed_tools=WHITE_TOOLS,
        gate=rt.gate,
        agent_private_key=rt.agent_private_key("white-3"),
    )
    rt.control.stop("white-3")
    wtools = {t.name: t for t in make_white_tools(brief, wg)}
    with pytest.raises(ToolDenied, match="stop flag"):
        wtools["read_brief_section"].invoke({"section": "Rooms"})

    events = rt.event_log.read_all()
    assert any(e.action == "tool:get_room" and e.decision == "deny" for e in events)
    assert any(e.action == "tool:room_load" and e.decision == "deny" and "limit" in e.reason for e in events)
    assert any(e.action == "tool:read_brief_section" and e.decision == "deny" for e in events)
    assert rt.event_log.verify().valid


def test_black_get_room_reads_verified_facts_not_truth(tmp_path: Path) -> None:
    rt, _, facts, plan = _setup(tmp_path)
    mutated_facts = facts.model_copy(
        update={
            "rooms": [
                r.model_copy(update={"capacity": 77}) if r.id == "lab" else r
                for r in facts.rooms
            ]
        }
    )
    bg = ToolGuard(
        agent_id="black-3",
        owner_action="review",
        task_id="t-black",
        allowed_tools=BLACK_TOOLS,
        gate=rt.gate,
        agent_private_key=rt.agent_private_key("black-3"),
    )
    btools = {t.name: t for t in make_black_tools(mutated_facts, bg)}
    room = btools["get_room"].invoke({"room_id": "lab"})
    assert room["capacity"] == 77
    loads = btools["room_load"].invoke({"plan": plan})
    assert loads["lab:morning"] == {"students": 16, "projects": 2}
    assert btools["total_fees"].invoke({"plan": plan}) == 500

