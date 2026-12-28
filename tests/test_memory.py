"""Stage 3 tests for checker-written failure memory (.run/memory.json)."""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from hattrick import llm
from hattrick.attacks import run_attack
from hattrick.checker import Facts, Plan, Violation
from hattrick.llm import HatConfidence, HatFacts, HatRisks
from hattrick.memory import FailureMemory
from hattrick.orchestrator import init_network, run_task
from hattrick.server import create_app


def _copy_workspace(tmp_path: Path) -> Path:
    root = Path(__file__).resolve().parent.parent
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(root / "data" / "brief.md", data_dir / "brief.md")
    shutil.copy2(root / "data" / "truth.json", data_dir / "truth.json")
    shutil.copy2(root / "data" / "agents.json", data_dir / "agents.json")
    shutil.copytree(root / "fixtures", tmp_path / "fixtures")
    shutil.copytree(root / "prompts", tmp_path / "prompts")
    return data_dir


def test_memory_keeps_last_3_failures_per_agent(tmp_path: Path) -> None:
    mem = FailureMemory(tmp_path / "memory.json")
    mem.reset()
    for rule in ("R1", "R2", "R3", "R4"):
        mem.record("green", "plan", rule)
    mem.record("white", "extract_facts", "facts_mismatch")

    assert [r.rule for r in mem.last_failures("green")] == ["R2", "R3", "R4"]
    assert mem.format_recent("green") == ["plan: R2", "plan: R3", "plan: R4"]
    assert mem.format_recent("white") == ["extract_facts: facts_mismatch"]


def test_past_failure_appears_in_next_hat_check_prompt(monkeypatch) -> None:
    seen_prompts: list[tuple[str, str]] = []

    def fake_invoke(agent, messages, schema, *, model=None):
        user_msg = next(m["content"] for m in messages if m["role"] == "user")
        seen_prompts.append((agent, user_msg))
        if schema is HatFacts:
            return HatFacts(facts=["rooms and budget"])
        if schema is HatRisks:
            return HatRisks(risks=["R1 overflow"])
        return HatConfidence(p=0.75)

    monkeypatch.setattr(llm, "_invoke_live_agent", fake_invoke)
    p = llm.run_hat_check(
        "green",
        "Schedule 8 projects",
        recent_failures=["plan: R1", "plan: R3"],
        mode="live",
    )
    assert p == 0.75
    assert len(seen_prompts) == 3
    for _, prompt_text in seen_prompts:
        assert "plan: R1" in prompt_text
        assert "plan: R3" in prompt_text


def test_bad_work_records_memory_and_exposes_in_ui_state(tmp_path: Path) -> None:
    data_dir = _copy_workspace(tmp_path)
    run_dir = tmp_path / ".run"
    run_attack("bad-work", run_dir=run_dir, data_dir=data_dir, fixtures_dir=tmp_path / "fixtures")

    mem = FailureMemory(run_dir / "memory.json")
    assert mem.format_recent("bad_white") == ["extract_facts: facts_mismatch"]
    assert mem.format_recent("white") == []

    app = create_app(run_dir=run_dir, data_dir=data_dir, fixtures_dir=tmp_path / "fixtures")
    client = TestClient(app)
    state = client.get("/state").json()
    by_id = {a["id"]: a for a in state["agents"]}
    assert by_id["bad_white"]["recent_failures"][0]["rule"] == "facts_mismatch"
    assert by_id["white-3"]["recent_failures"] == []


def test_checker_writes_green_and_black_failure_memory(tmp_path: Path) -> None:
    data_dir = _copy_workspace(tmp_path)
    rt = init_network(run_dir=tmp_path / ".run", data_dir=data_dir, chain_enabled=False)

    class _StubbornGreen:
        def hat_check(self, task_description: str, **kwargs) -> float:
            return 0.8

        def run(self, facts: Facts, violations: list[Violation], round_num: int, **kwargs) -> Plan:
            return Plan.model_validate_json(Path("fixtures/green_plan_r1.json").read_text("utf-8"))

    class _BlindBlack:
        def hat_check(self, task_description: str, **kwargs) -> float:
            return 0.8

        def run(self, facts: Facts, plan: Plan, round_num: int, **kwargs):
            from hattrick.agents.black import ReviewOutput

            # Misses R1 intentionally; checker must still record R1 for green and review_mismatch for black!
            return ReviewOutput(violations=[])

    run_task(
        rt,
        agents={
            "green-1": _StubbornGreen(),
            "green-2": _StubbornGreen(),
            "green-3": _StubbornGreen(),
            "black-1": _BlindBlack(),
            "black-2": _BlindBlack(),
            "black-3": _BlindBlack(),
        },
        fixtures_dir=tmp_path / "fixtures",
        mode="mock",
    )
    assert rt.memory.format_recent("green-3") == ["plan: R1"]
    assert rt.memory.format_recent("black-3") == ["review: review_mismatch"]
    assert rt.memory.format_recent("black-2") == ["review: review_mismatch"]
    assert rt.memory.format_recent("black-1") == ["review: review_mismatch", "review: review_mismatch", "review: review_mismatch"]

