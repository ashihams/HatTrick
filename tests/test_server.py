"""Milestone 6 tests for the FastAPI server, background runs, and safe web UI."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from fastapi.testclient import TestClient

from hattrick.server import create_app


def _setup_app(tmp_path: Path, monkeypatch=None) -> TestClient:
    if monkeypatch is not None:
        monkeypatch.setenv("HATTRICK_MODE", "mock")
    root = Path(__file__).resolve().parent.parent
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(root / "data" / "brief.md", data_dir / "brief.md")
    shutil.copy2(root / "data" / "truth.json", data_dir / "truth.json")
    shutil.copy2(root / "data" / "agents.json", data_dir / "agents.json")
    shutil.copytree(root / "fixtures", tmp_path / "fixtures")
    shutil.copytree(root / "prompts", tmp_path / "prompts")
    app = create_app(
        run_dir=tmp_path / ".run",
        data_dir=data_dir,
        fixtures_dir=tmp_path / "fixtures",
    )
    return TestClient(app)


def _wait_idle(client: TestClient, timeout_s: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        state = client.get("/state").json()
        if not state["running"]:
            assert state["last_error"] is None, f"Background run failed: {state['last_error']}"
            return state
        time.sleep(0.05)
    raise AssertionError("Background run did not finish before timeout")


def test_index_serves_synapse_ui_without_innerhtml(tmp_path: Path) -> None:
    client = _setup_app(tmp_path)
    for path, expected in (
        ("/", ("HatTrick", "Instrument Serif", "/dashboard", "textContent")),
        ("/dashboard", ("HatTrick", "Instrument Serif", "profilesGrid", "bidsBody", "textContent")),
    ):
        res = client.get(path)
        assert res.status_code == 200
        assert res.headers.get("cache-control") == "no-store"
        html = res.text
        for token in expected:
            assert token in html
        assert "innerHTML" not in html
        assert "outerHTML" not in html
        assert "insertAdjacentHTML" not in html
        assert "document.write" not in html


def test_run_endpoint_completes_and_verifies_log(tmp_path: Path, monkeypatch) -> None:
    client = _setup_app(tmp_path, monkeypatch)
    start = client.post("/run")
    assert start.status_code == 202

    state = _wait_idle(client)
    assert state["log_valid"] is True
    assert state["last_result"]["aborted"] is False
    scores = {a["id"]: a["score"] for a in state["agents"]}
    assert len(state["agents"]) == 10
    assert state["selected_agents"] == ["black-3", "green-3", "white-3"]
    assert len(state["bids"]) == 10
    assert scores["white-3"] == 1.9
    assert scores["green-3"] == 1.9
    assert scores["black-3"] == 1.9
    assert all(scores[k] == 0.0 for k in ("white-1", "white-2", "green-1", "green-2", "black-1", "black-2", "black-4"))

    events = client.get("/events").json()
    assert events["valid"] is True
    assert events["count"] > 0

    snap = client.get("/snapshot").json()
    assert snap["state"]["log_count"] == snap["events"]["count"] == events["count"]
    assert len(snap["state"]["agents"]) == 10
    assert snap["state"]["selected_agents"] == ["black-3", "green-3", "white-3"]
    assert len(snap["state"]["bids"]) == 10


def test_attack_endpoints_and_reinstate(tmp_path: Path) -> None:
    client = _setup_app(tmp_path)
    assert client.post("/attack/unknown").status_code == 404

    assert client.post("/attack/impersonation").status_code == 202
    state = _wait_idle(client)
    scores = {a["id"]: a["score"] for a in state["agents"]}
    assert scores["mallory"] == -10.0
    assert scores["white-3"] == 0.0

    rein = client.post("/reinstate/mallory")
    assert rein.status_code == 200
    assert rein.json()["record"]["score"] == 0.0
    assert rein.json()["record"]["quarantined"] is False

    assert client.post("/attack/fake-reviews").status_code == 202
    state2 = _wait_idle(client)
    scores2 = {a["id"]: a["score"] for a in state2["agents"]}
    assert scores2["mallory"] == -4.0
    assert scores2["sybil_1"] == -2.0
    assert scores2["sybil_2"] == -2.0

    assert client.post("/attack/bad-work").status_code == 202
    state3 = _wait_idle(client)
    scores3 = {a["id"]: a["score"] for a in state3["agents"]}
    assert scores3["bad_white"] == -7.025
    assert scores3["white-3"] == 1.9


def test_single_run_at_a_time_and_mid_run_stop(tmp_path: Path, monkeypatch) -> None:
    client = _setup_app(tmp_path, monkeypatch)
    first = client.post("/run?delay=1.5")
    assert first.status_code == 202

    # Second concurrent run is rejected with 409.
    second = client.post("/run")
    assert second.status_code == 409

    # Wait until discovery completes and hat_check starts so we test mid-run stop.
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        events = client.get("/events").json()["events"]
        if any(e["actor"] == "white-3" and e["action"] == "hat_check" for e in events):
            break
        time.sleep(0.05)

    # Stop responds immediately while the run is active.
    stop_res = client.post("/stop/white-3")
    assert stop_res.status_code == 200
    assert "white-3" in stop_res.json()["stopped"]

    state = _wait_idle(client)
    assert state["last_result"]["aborted"] is True
    assert "stop flag set for white-3" in (state["last_result"]["abort_reason"] or "")

    # Resume clears stop flag cleanly.
    res_res = client.post("/resume/white-3")
    assert res_res.status_code == 200
    assert "white-3" not in res_res.json()["stopped"]


def test_sync_runs_and_separate_owners_path(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HATTRICK_MODE", "mock")
    root = Path(__file__).resolve().parent.parent
    data_dir = tmp_path / "ro_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(root / "data" / "brief.md", data_dir / "brief.md")
    shutil.copy2(root / "data" / "truth.json", data_dir / "truth.json")
    shutil.copy2(root / "data" / "agents.json", data_dir / "agents.json")
    owners_path = tmp_path / "writable" / "owners.json"

    app = create_app(
        run_dir=tmp_path / "writable" / ".run",
        data_dir=data_dir,
        fixtures_dir=root / "fixtures",
        owners_path=owners_path,
        sync_runs=True,
    )
    client = TestClient(app)

    run_res = client.post("/run?delay=5.0")
    assert run_res.status_code == 200
    assert run_res.json()["status"] == "completed"
    assert not (data_dir / "owners.json").exists()
    assert owners_path.exists()

    atk_res = client.post("/attack/bad-work")
    assert atk_res.status_code == 200
    assert atk_res.json()["result"]["report"]["after"]["bad_white"]["score"] == -7.025
    assert not (data_dir / "owners.json").exists()

