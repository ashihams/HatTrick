"""Milestone 4 tests for LangGraph task orchestration, mock agents, and CLI."""

from __future__ import annotations

import shutil
from pathlib import Path

from typer.testing import CliRunner

from hattrick.checker import Facts, Plan, Violation, check_plan, load_truth
from hattrick.cli import app
from hattrick.orchestrator import init_network, run_task


def _copy_task_data(tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path("data/brief.md"), data_dir / "brief.md")
    shutil.copy2(Path("data/truth.json"), data_dir / "truth.json")
    return data_dir


def test_init_registers_three_honest_agents_under_distinct_owners(tmp_path: Path) -> None:
    data_dir = _copy_task_data(tmp_path)
    runtime = init_network(run_dir=tmp_path / ".run", data_dir=data_dir)
    profiles = runtime.registry.list_profiles()
    assert {p.id for p in profiles} == {"white", "green", "black"}
    assert len({p.owner_id for p in profiles}) == 3
    assert (data_dir / "owners.json").exists()
    assert runtime.event_log.verify().valid


def test_mock_run_catches_r1_fixes_it_and_settles_all_agents(tmp_path: Path) -> None:
    data_dir = _copy_task_data(tmp_path)
    runtime = init_network(run_dir=tmp_path / ".run", data_dir=data_dir)
    result = run_task(runtime, mode="mock")

    assert not result["aborted"]
    assert result["round_num"] == 2
    assert result["facts_ok"] is True
    assert result["green_ok"] is True
    assert result["black_all_ok"] is True
    assert result["actual_violations"] == []

    truth = load_truth(data_dir / "truth.json")
    final_plan = Plan.model_validate(result["plan"])
    assert check_plan(final_plan, truth) == []

    for agent_id in ("white", "green", "black"):
        rec = runtime.ledger.get_record(agent_id)
        assert rec.score == 1.6
        assert rec.completed_tasks == 1
        assert not rec.quarantined

    assert len(result["receipts"]) == 4
    assert runtime.event_log.verify().valid


def test_rediscovery_replaces_failing_white_agent(tmp_path: Path) -> None:
    data_dir = _copy_task_data(tmp_path)
    runtime = init_network(run_dir=tmp_path / ".run", data_dir=data_dir)

    owner_priv = runtime.enroll_owner("owner-bad")
    runtime.register_agent(
        agent_id="bad_white",
        name="Bad White",
        owner_id="owner-bad",
        owner_private_key=owner_priv,
        capabilities=["extract_facts"],
        allowed_actions=["hat_check", "extract_facts"],
    )

    class _BadWhiteStub:
        def hat_check(self, task_description: str, **kwargs) -> float:
            return 0.95

        def run(self, brief: str, **kwargs) -> Facts:
            truth = load_truth(data_dir / "truth.json")
            bad_rooms = [
                r.model_copy(update={"capacity": 99}) if r.id == "lab" else r
                for r in truth.rooms
            ]
            return truth.model_copy(update={"rooms": bad_rooms})

    result = run_task(runtime, agents={"bad_white": _BadWhiteStub()}, mode="mock")
    assert not result["aborted"]
    assert result["white_id"] == "white"
    assert runtime.ledger.get_record("bad_white").score == -7.025
    assert runtime.ledger.get_record("white").score == 1.6
    assert runtime.event_log.verify().valid


def test_abort_when_no_eligible_facts_agent(tmp_path: Path) -> None:
    data_dir = _copy_task_data(tmp_path)
    runtime = init_network(run_dir=tmp_path / ".run", data_dir=data_dir)
    runtime.control.stop("white")

    result = run_task(runtime, mode="mock")
    assert result["aborted"] is True
    assert "no eligible extract_facts" in (result["abort_reason"] or "")
    assert runtime.event_log.verify().valid


def test_call_limit_is_treated_as_failed_result(tmp_path: Path) -> None:
    data_dir = _copy_task_data(tmp_path)
    runtime = init_network(run_dir=tmp_path / ".run", data_dir=data_dir)
    # Only 1 call allowed -> White extracts facts, Green hits call limit on round 1.
    result = run_task(runtime, mode="mock", max_model_calls=1)
    assert not result["aborted"]
    assert result["call_limit_hit"] is True
    assert result["green_ok"] is False
    assert runtime.ledger.get_record("green").score == -4.4
    assert runtime.ledger.get_record("white").score == 1.6
    assert runtime.event_log.verify().valid


def test_three_round_limit_settles_without_looping_forever(tmp_path: Path) -> None:
    data_dir = _copy_task_data(tmp_path)
    runtime = init_network(run_dir=tmp_path / ".run", data_dir=data_dir)

    class _StubbornGreen:
        def hat_check(self, task_description: str, **kwargs) -> float:
            return 0.8

        def run(self, facts: Facts, violations: list[Violation], round_num: int, **kwargs) -> Plan:
            return Plan.model_validate_json(Path("fixtures/green_plan_r1.json").read_text("utf-8"))

    class _SharpBlack:
        def hat_check(self, task_description: str, **kwargs) -> float:
            return 0.8

        def run(self, facts: Facts, plan: Plan, round_num: int, **kwargs):
            from hattrick.agents.black import ReviewOutput

            return ReviewOutput(violations=[Violation(rule="R1", subject="lab:morning")])

    result = run_task(
        runtime,
        agents={"green": _StubbornGreen(), "black": _SharpBlack()},
        mode="mock",
    )
    assert result["round_num"] == 3
    assert result["green_ok"] is False
    assert result["black_all_ok"] is True
    assert runtime.ledger.get_record("green").score == -4.4
    assert runtime.ledger.get_record("black").score == 1.6


def test_cli_init_agents_run_log_and_verify(tmp_path: Path, monkeypatch) -> None:
    data_dir = _copy_task_data(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HATTRICK_MODE", "mock")
    shutil.copytree(Path(__file__).resolve().parent.parent / "fixtures", tmp_path / "fixtures")
    shutil.copytree(Path(__file__).resolve().parent.parent / "prompts", tmp_path / "prompts")

    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0
    assert (data_dir / "owners.json").exists()

    agents_res = runner.invoke(app, ["agents"])
    assert agents_res.exit_code == 0
    assert "white" in agents_res.stdout and "green" in agents_res.stdout and "black" in agents_res.stdout

    run_res = runner.invoke(app, ["run"])
    assert run_res.exit_code == 0
    assert "completed in 2 round(s)" in run_res.stdout
    assert "final violations: 0" in run_res.stdout

    log_res = runner.invoke(app, ["log"])
    assert log_res.exit_code == 0
    assert "settle" in log_res.stdout

    verify_res = runner.invoke(app, ["verify-log"])
    assert verify_res.exit_code == 0
    assert "Log OK" in verify_res.stdout

