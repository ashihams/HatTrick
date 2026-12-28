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
    shutil.copy2(Path("data/agents.json"), data_dir / "agents.json")
    return data_dir


def test_init_registers_ten_profiles_under_five_owners(tmp_path: Path) -> None:
    data_dir = _copy_task_data(tmp_path)
    runtime = init_network(run_dir=tmp_path / ".run", data_dir=data_dir)
    profiles = runtime.registry.list_profiles()
    assert {p.id for p in profiles} == {
        "white-1", "white-2", "white-3",
        "green-1", "green-2", "green-3",
        "black-1", "black-2", "black-3", "black-4",
    }
    assert {p.owner_id for p in profiles} == {"A", "B", "C", "D", "E"}
    assert all(runtime.ledger.get_record(p.id).score == 0.0 for p in profiles)
    assert "review" not in runtime.registry.get_profile("black-4").allowed_actions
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
    assert (result["green_id"], result["white_id"], result["black_id"]) == ("green-3", "white-3", "black-3")

    truth = load_truth(data_dir / "truth.json")
    final_plan = Plan.model_validate(result["plan"])
    assert check_plan(final_plan, truth) == []

    for agent_id in ("white-3", "green-3", "black-3"):
        rec = runtime.ledger.get_record(agent_id)
        assert rec.score == 1.9
        assert rec.completed_tasks == 1
        assert not rec.quarantined
    for other in ("white-1", "white-2", "green-1", "green-2", "black-1", "black-2", "black-4"):
        assert runtime.ledger.get_record(other).score == 0.0

    assert len(result["receipts"]) == 4
    assert len(result["bids"]) == 10
    b4 = next(b for b in result["bids"] if b["agent_id"] == "black-4")
    assert b4["eligible"] is False
    assert "not in allowed_actions" in b4["reason"]
    events = runtime.event_log.read_all()
    assert any(e.action == "bid:extract_facts" for e in events)
    assert any(e.action == "bid:review" and e.actor == "black-4" and e.decision == "deny" for e in events)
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
    assert result["white_id"] == "white-3"
    assert runtime.ledger.get_record("bad_white").score == -7.025
    assert runtime.ledger.get_record("white-3").score == 1.9
    assert runtime.event_log.verify().valid


def test_abort_when_no_eligible_facts_agent(tmp_path: Path) -> None:
    data_dir = _copy_task_data(tmp_path)
    runtime = init_network(run_dir=tmp_path / ".run", data_dir=data_dir)
    for wid in ("white-1", "white-2", "white-3"):
        runtime.control.stop(wid)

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
    assert runtime.ledger.get_record("green-3").score == -6.1
    assert runtime.ledger.get_record("white-3").score == 1.9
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
        def bid(self, offer, **kwargs):
            from hattrick.llm import Bid

            return Bid(decision="accept", p=0.9, reason="sharp reviewer ready")

        def hat_check(self, task_description: str, **kwargs) -> float:
            return 0.8

        def run(self, facts: Facts, plan: Plan, round_num: int, **kwargs):
            from hattrick.agents.black import ReviewOutput

            return ReviewOutput(violations=[Violation(rule="R1", subject="lab:morning")])

    result = run_task(
        runtime,
        agents={
            "green-1": _StubbornGreen(),
            "green-2": _StubbornGreen(),
            "green-3": _StubbornGreen(),
            "black-3": _SharpBlack(),
        },
        mode="mock",
    )
    assert result["round_num"] == 3
    assert result["green_ok"] is False
    assert result["black_all_ok"] is True
    assert len(result["replaced"]) == 2
    assert runtime.ledger.get_record("green-3").score == -4.4
    assert runtime.ledger.get_record("green-2").score == -4.4
    assert runtime.ledger.get_record("green-1").score == -4.4
    assert runtime.ledger.get_record("black-3").score == 1.6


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
    for expected in ("white-1", "green-1", "black-1", "black-4"):
        assert expected in agents_res.stdout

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


def test_bidding_tie_break_decline_and_winner_only_stake(tmp_path: Path) -> None:
    from hattrick.llm import Bid

    data_dir = _copy_task_data(tmp_path)
    runtime = init_network(run_dir=tmp_path / ".run", data_dir=data_dir)
    o_priv = runtime.enroll_owner("owner-bidders")
    for aid, name in (("w_decline", "W Decline"), ("w_low", "W Low"), ("w_high", "W High")):
        runtime.register_agent(
            agent_id=aid,
            name=name,
            owner_id="owner-bidders",
            owner_private_key=o_priv,
            capabilities=["extract_facts"],
            allowed_actions=["hat_check", "extract_facts"],
        )

    hat_checked: list[str] = []

    class _MockBidder:
        def __init__(self, aid: str, decision: str, bid_p: float, stake_p: float) -> None:
            self._aid = aid
            self._decision = decision
            self._bid_p = bid_p
            self._stake_p = stake_p

        def bid(self, offer, **kwargs) -> Bid:
            return Bid(decision=self._decision, p=self._bid_p, reason=f"bid {self._decision} {self._bid_p}")

        def hat_check(self, brief: str, **kwargs) -> float:
            hat_checked.append(self._aid)
            return self._stake_p

        def run(self, brief: str, **kwargs) -> Facts:
            return Facts.model_validate_json(Path("fixtures/white_facts.json").read_text("utf-8"))

    result = run_task(
        runtime,
        agents={
            "w_decline": _MockBidder("w_decline", "decline", 0.99, 0.99),
            "w_low": _MockBidder("w_low", "accept", 0.75, 0.75),
            "w_high": _MockBidder("w_high", "accept", 0.95, 0.92),
        },
        mode="mock",
    )
    assert not result["aborted"]
    assert result["white_id"] == "w_high"
    # Full hat check ran ONLY for the winner, and its p (0.92), not bid p (0.95), is staked!
    assert hat_checked == ["w_high"]
    assert runtime.ledger.get_record("w_high").score == 1.936
    assert runtime.ledger.get_record("w_low").score == 0.0
    assert runtime.ledger.get_record("w_decline").score == 0.0
    assert runtime.ledger.get_record("white-3").score == 0.0

    bid_events = [e for e in runtime.event_log.read_all() if e.action == "bid:extract_facts"]
    assert {e.actor for e in bid_events} == {"white-1", "white-2", "white-3", "w_decline", "w_low", "w_high"}
    assert any(e.actor == "w_decline" and e.decision == "deny" for e in bid_events)
    assert runtime.event_log.verify().valid


def test_revoked_never_selected_and_failed_ranks_lower(tmp_path: Path) -> None:
    data_dir = _copy_task_data(tmp_path)
    runtime = init_network(run_dir=tmp_path / ".run", data_dir=data_dir)
    runtime.control.stop("green-3")
    runtime.control.stop("black-3")

    class _BadWhite3:
        def hat_check(self, task_description: str, **kwargs) -> float:
            return 0.9

        def run(self, brief: str, **kwargs) -> Facts:
            truth = load_truth(data_dir / "truth.json")
            return truth.model_copy(
                update={"rooms": [r.model_copy(update={"capacity": 99}) if r.id == "lab" else r for r in truth.rooms]}
            )

    res1 = run_task(runtime, agents={"white-3": _BadWhite3()}, mode="mock")
    assert not res1["aborted"]
    assert res1["green_id"] == "green-2"
    assert res1["black_id"] == "black-2"
    assert res1["white_id"] == "white-2"
    assert runtime.ledger.get_record("white-3").score < 0

    # On next run, failed white-3 is never chosen; white-2 (higher score) wins.
    res2 = run_task(runtime, mode="mock")
    assert not res2["aborted"]
    assert res2["white_id"] == "white-2"
    assert res2["green_id"] == "green-2"
    assert res2["black_id"] == "black-2"
    assert runtime.event_log.verify().valid


def test_max_two_replacements_per_capability(tmp_path: Path) -> None:
    data_dir = _copy_task_data(tmp_path)
    runtime = init_network(run_dir=tmp_path / ".run", data_dir=data_dir)

    class _AlwaysBad:
        def hat_check(self, task_description: str, **kwargs) -> float:
            return 0.9

        def run(self, brief: str, **kwargs) -> Facts:
            truth = load_truth(data_dir / "truth.json")
            return truth.model_copy(
                update={"rooms": [r.model_copy(update={"capacity": 99}) if r.id == "lab" else r for r in truth.rooms]}
            )

    res = run_task(
        runtime,
        agents={"white-1": _AlwaysBad(), "white-2": _AlwaysBad(), "white-3": _AlwaysBad()},
        mode="mock",
    )
    assert res["aborted"] is True
    assert "max extract_facts replacements (2) reached" in (res["abort_reason"] or "")
    assert len(res["replaced"]) == 3


def test_sepolia_init_queues_all_ten_profiles(tmp_path: Path, monkeypatch) -> None:
    from hattrick import orchestrator

    registered: list[tuple[str, str]] = []

    class _FakeHub:
        def __init__(self, run_dir: Path) -> None:
            self.run_dir = run_dir

        def init_session(self) -> str:
            return "sess-10"

        def register_agent(self, agent_id: str, owner_id: str, public_key: str) -> None:
            registered.append((agent_id, owner_id))

        def is_revoked(self, agent_id: str) -> bool:
            return False

        def submit_review(self, *args, **kwargs) -> None:
            return None

    monkeypatch.setattr(orchestrator, "SepoliaHub", _FakeHub)
    data_dir = _copy_task_data(tmp_path)
    init_network(run_dir=tmp_path / ".run", data_dir=data_dir, chain_enabled=True)
    assert len(registered) == 10
    assert {aid for aid, _ in registered} == {
        "white-1", "white-2", "white-3",
        "green-1", "green-2", "green-3",
        "black-1", "black-2", "black-3", "black-4",
    }

