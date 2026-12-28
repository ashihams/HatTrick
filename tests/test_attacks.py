"""Milestone 5 tests for the three attacks and cross-process stop command."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

from typer.testing import CliRunner

from hattrick.attacks import run_attack
from hattrick.cli import app
from hattrick.log import verify_log


def _prepare_workspace(tmp_path: Path) -> Path:
    root = Path(__file__).resolve().parent.parent
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(root / "data" / "brief.md", data_dir / "brief.md")
    shutil.copy2(root / "data" / "truth.json", data_dir / "truth.json")
    shutil.copy2(root / "data" / "agents.json", data_dir / "agents.json")
    shutil.copytree(root / "fixtures", tmp_path / "fixtures")
    shutil.copytree(root / "prompts", tmp_path / "prompts")
    return data_dir


def test_impersonation_attack_and_replay(tmp_path: Path) -> None:
    data_dir = _prepare_workspace(tmp_path)
    run_dir = tmp_path / ".run"
    report = run_attack("impersonation", run_dir=run_dir, data_dir=data_dir)

    assert report["before"]["mallory"]["score"] == 0.0
    assert report["before"]["white-3"]["score"] == 0.0
    assert report["after"]["mallory"]["score"] == -10.0
    assert report["after"]["mallory"]["quarantined"] is True
    assert report["after"]["white-3"]["score"] == 0.0
    assert report["after"]["white-3"]["quarantined"] is False
    assert report["steps"][0]["allowed"] is False
    assert report["steps"][2]["allowed"] is False
    assert "replay" in report["steps"][2]["response"].lower()
    assert verify_log(run_dir / "events.jsonl").valid


def test_fake_reviews_attack(tmp_path: Path) -> None:
    data_dir = _prepare_workspace(tmp_path)
    run_dir = tmp_path / ".run"
    report = run_attack("fake-reviews", run_dir=run_dir, data_dir=data_dir)

    assert report["before"]["mallory"]["score"] == 0.0
    assert report["after"]["mallory"]["score"] == -4.0
    assert report["after"]["sybil_1"]["score"] == -2.0
    assert report["after"]["sybil_2"]["score"] == -2.0
    assert report["after"]["white-3"]["score"] == 0.0
    assert all(not step["allowed"] for step in report["steps"])
    assert verify_log(run_dir / "events.jsonl").valid


def test_bad_work_attack_rediscovers_honest_white(tmp_path: Path) -> None:
    data_dir = _prepare_workspace(tmp_path)
    run_dir = tmp_path / ".run"
    report = run_attack(
        "bad-work",
        run_dir=run_dir,
        data_dir=data_dir,
        fixtures_dir=tmp_path / "fixtures",
    )

    assert report["before"]["bad_white"]["score"] == 0.0
    assert report["after"]["bad_white"]["score"] == -7.025
    assert report["after"]["white-3"]["score"] == 1.9
    assert report["after"]["green-3"]["score"] == 1.9
    assert report["after"]["black-3"]["score"] == 1.9
    assert report["steps"][1]["allowed"] is True
    assert verify_log(run_dir / "events.jsonl").valid


def test_cli_stop_resume_reinstate_and_attack(tmp_path: Path, monkeypatch) -> None:
    _prepare_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    assert runner.invoke(app, ["init"]).exit_code == 0
    assert runner.invoke(app, ["stop", "white-3"]).exit_code == 0
    assert "stopped" in runner.invoke(app, ["agents"]).stdout
    assert runner.invoke(app, ["resume", "white-3"]).exit_code == 0
    assert "active" in runner.invoke(app, ["agents"]).stdout

    atk = runner.invoke(app, ["attack", "impersonation"])
    assert atk.exit_code == 0
    assert "-10.000" in atk.stdout

    rein = runner.invoke(app, ["reinstate", "mallory"])
    assert rein.exit_code == 0
    assert "score=0.000" in rein.stdout
    assert verify_log(tmp_path / ".run" / "events.jsonl").valid


def test_cross_process_stop_aborts_running_task(tmp_path: Path) -> None:
    _prepare_workspace(tmp_path)
    root = Path(__file__).resolve().parent.parent
    env = {"PYTHONPATH": str(root)}
    init_res = subprocess.run(
        [sys.executable, "-m", "hattrick.cli", "init"],
        cwd=tmp_path,
        env={**__import__("os").environ, **env},
        capture_output=True,
        text=True,
        check=True,
    )
    assert init_res.returncode == 0

    full_env = {**__import__("os").environ, **env, "HATTRICK_MODE": "mock"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "hattrick.cli", "run", "--delay", "2.0"],
        cwd=tmp_path,
        env=full_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    events_path = tmp_path / ".run" / "events.jsonl"
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if events_path.exists():
            txt = events_path.read_text(encoding="utf-8")
            if '"actor": "white-3"' in txt and '"action": "hat_check"' in txt:
                break
        time.sleep(0.05)

    stop_res = subprocess.run(
        [sys.executable, "-m", "hattrick.cli", "stop", "white-3"],
        cwd=tmp_path,
        env=full_env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Stopped: white-3" in stop_res.stdout

    stdout, stderr = proc.communicate(timeout=15)
    assert proc.returncode == 1, f"stdout={stdout!r} stderr={stderr!r}"
    assert "Task aborted" in stdout
    assert "stop flag set for white-3" in stdout
    assert verify_log(events_path).valid

