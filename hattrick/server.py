"""FastAPI server for the HatTrick single-page control UI (127.0.0.1 only)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse

from hattrick.attacks import run_attack
from hattrick.ledger import MIN_SCORE
from hattrick.llm import DEFAULT_FIXTURES_DIR
from hattrick.orchestrator import (
    DEFAULT_DATA_DIR,
    DEFAULT_RUN_DIR,
    NetworkRuntime,
    init_network,
    load_network,
    run_task,
)

WEB_INDEX_PATH = Path(__file__).resolve().parent / "web" / "index.html"


def _agent_status(score: float, quarantined: bool, stopped: bool) -> str:
    if quarantined:
        return "quarantined"
    if stopped:
        return "stopped"
    if score < MIN_SCORE:
        return "excluded"
    return "active"


def _normalize_attack_name(name: str) -> str:
    return name.strip().lower().replace("_", "-")


def create_app(
    *,
    run_dir: Path = DEFAULT_RUN_DIR,
    data_dir: Path = DEFAULT_DATA_DIR,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
    default_delay: float = 0.0,
) -> FastAPI:
    """Create a FastAPI app sharing .run/ state with the CLI."""
    app = FastAPI(title="HatTrick", version="0.1.0")
    run_lock = threading.Lock()
    state_lock = threading.Lock()
    init_lock = threading.Lock()
    job_state: dict[str, Any] = {
        "running": False,
        "run_kind": None,
        "started_at": None,
        "finished_at": None,
        "last_result": None,
        "last_error": None,
    }

    def _runtime_ready() -> bool:
        return (
            (run_dir / "registry.json").exists()
            and (run_dir / "ledger.json").exists()
            and (run_dir / "control.json").exists()
            and (run_dir / "nonces.json").exists()
            and (data_dir / "owners.json").exists()
        )

    def _ensure_runtime(*, allow_init: bool = True) -> NetworkRuntime | None:
        if _runtime_ready():
            return load_network(run_dir=run_dir, data_dir=data_dir)
        if not allow_init:
            return None
        with init_lock:
            if _runtime_ready():
                return load_network(run_dir=run_dir, data_dir=data_dir)
            with state_lock:
                if job_state["running"]:
                    return None
            return init_network(run_dir=run_dir, data_dir=data_dir)

    def _launch_background(kind: str, fn: Callable[[], dict[str, Any]]) -> JSONResponse:
        if not run_lock.acquire(blocking=False):
            with state_lock:
                active_kind = job_state["run_kind"]
            return JSONResponse(
                status_code=409,
                content={"error": f"A run is already in progress ({active_kind})"},
            )

        with state_lock:
            job_state["running"] = True
            job_state["run_kind"] = kind
            job_state["started_at"] = time.time()
            job_state["finished_at"] = None
            job_state["last_error"] = None

        def _worker() -> None:
            try:
                result = fn()
                with state_lock:
                    job_state["last_result"] = result
            except Exception as exc:
                with state_lock:
                    job_state["last_error"] = str(exc)
            finally:
                with state_lock:
                    job_state["running"] = False
                    job_state["finished_at"] = time.time()
                run_lock.release()

        thread = threading.Thread(target=_worker, name=f"hattrick-{kind}", daemon=True)
        thread.start()
        return JSONResponse(status_code=202, content={"status": "started", "kind": kind})

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        _ensure_runtime()
        return HTMLResponse(content=WEB_INDEX_PATH.read_text(encoding="utf-8"))

    @app.get("/state")
    def get_state() -> dict[str, Any]:
        with state_lock:
            snap = dict(job_state)
        try:
            runtime = _ensure_runtime(allow_init=not snap["running"])
            if runtime is None:
                return {
                    "agents": [],
                    "stopped": [],
                    "min_score": MIN_SCORE,
                    "log_valid": True,
                    "log_count": 0,
                    "log_error": None,
                    **snap,
                }
            stopped = runtime.control.read_stopped()
            agents_out: list[dict[str, Any]] = []
            for entry in runtime.registry.list_entries():
                p = entry.profile
                rec = runtime.ledger.get_record(p.id)
                is_stopped = "all" in stopped or p.id in stopped
                agents_out.append(
                    {
                        "id": p.id,
                        "name": p.name,
                        "owner_id": p.owner_id,
                        "capabilities": list(p.capabilities),
                        "allowed_actions": list(p.allowed_actions),
                        "score": rec.score,
                        "completed_tasks": rec.completed_tasks,
                        "quarantined": rec.quarantined,
                        "quarantine_reason": rec.quarantine_reason,
                        "stopped": is_stopped,
                        "status": _agent_status(rec.score, rec.quarantined, is_stopped),
                    }
                )
            verify = runtime.event_log.verify()
        except (OSError, ValueError):
            if snap["running"]:
                return {
                    "agents": [],
                    "stopped": [],
                    "min_score": MIN_SCORE,
                    "log_valid": True,
                    "log_count": 0,
                    "log_error": None,
                    **snap,
                }
            raise
        with state_lock:
            snap = dict(job_state)
        return {
            "agents": agents_out,
            "stopped": sorted(stopped),
            "min_score": MIN_SCORE,
            "log_valid": verify.valid,
            "log_count": verify.count,
            "log_error": verify.error,
            **snap,
        }

    @app.get("/events")
    def get_events() -> dict[str, Any]:
        with state_lock:
            running = bool(job_state["running"])
        try:
            runtime = _ensure_runtime(allow_init=not running)
            if runtime is None:
                return {"events": [], "valid": True, "count": 0, "error": None, "failed_seq": None}
            verify = runtime.event_log.verify()
            events = [event.model_dump() for event in runtime.event_log.read_all()]
        except (OSError, ValueError) as exc:
            if running:
                return {"events": [], "valid": True, "count": 0, "error": None, "failed_seq": None}
            return {
                "events": [],
                "valid": False,
                "count": 0,
                "error": str(exc),
                "failed_seq": None,
            }
        return {
            "events": events,
            "valid": verify.valid,
            "count": verify.count,
            "error": verify.error,
            "failed_seq": verify.failed_seq,
        }

    @app.post("/run")
    def post_run(
        delay: float = Query(default=default_delay, ge=0.0, le=10.0),
    ) -> JSONResponse:
        _ensure_runtime()

        def _do_run() -> dict[str, Any]:
            runtime = load_network(run_dir=run_dir, data_dir=data_dir)
            result = run_task(runtime, fixtures_dir=fixtures_dir, delay=delay)
            return {
                "kind": "run",
                "aborted": bool(result.get("aborted")),
                "abort_reason": result.get("abort_reason"),
                "summary": result.get("summary"),
            }

        return _launch_background("run", _do_run)

    @app.post("/attack/{name}")
    def post_attack(name: str) -> JSONResponse:
        normalized = _normalize_attack_name(name)
        if normalized not in {"impersonation", "fake-reviews", "bad-work"}:
            raise HTTPException(
                status_code=404,
                detail=f"Unknown attack {name!r}; expected impersonation, fake-reviews, or bad-work",
            )
        # Ensure run_dir exists before launching; attack itself resets state cleanly.
        with init_lock:
            pass

        def _do_attack() -> dict[str, Any]:
            with init_lock:
                report = run_attack(
                    normalized,
                    run_dir=run_dir,
                    data_dir=data_dir,
                    fixtures_dir=fixtures_dir,
                )
            return {"kind": f"attack:{normalized}", "report": report}

        return _launch_background(f"attack:{normalized}", _do_attack)

    @app.post("/stop/{agent}")
    def post_stop(agent: str) -> dict[str, Any]:
        runtime = _ensure_runtime()
        if runtime is None:
            raise HTTPException(status_code=409, detail="Network is resetting; try again in a moment")
        if agent != "all" and runtime.registry.get(agent) is None:
            raise HTTPException(status_code=404, detail=f"Unknown agent: {agent}")
        runtime.control.stop(agent)
        runtime.event_log.append(
            actor="human",
            action="stop",
            decision="info",
            reason=f"human stopped {agent}",
        )
        return {"stopped": sorted(runtime.control.read_stopped())}

    @app.post("/resume/{agent}")
    def post_resume(agent: str) -> dict[str, Any]:
        runtime = _ensure_runtime()
        if runtime is None:
            raise HTTPException(status_code=409, detail="Network is resetting; try again in a moment")
        if agent != "all" and runtime.registry.get(agent) is None:
            raise HTTPException(status_code=404, detail=f"Unknown agent: {agent}")
        runtime.control.resume(agent)
        runtime.event_log.append(
            actor="human",
            action="resume",
            decision="info",
            reason=f"human resumed {agent}",
        )
        return {"stopped": sorted(runtime.control.read_stopped())}

    @app.post("/reinstate/{agent}")
    def post_reinstate(agent: str) -> dict[str, Any]:
        runtime = _ensure_runtime()
        if runtime is None:
            raise HTTPException(status_code=409, detail="Network is resetting; try again in a moment")
        if runtime.registry.get(agent) is None:
            raise HTTPException(status_code=404, detail=f"Unknown agent: {agent}")
        rec = runtime.ledger.reinstate(agent)
        runtime.event_log.append(
            actor="human",
            action="reinstate",
            decision="info",
            reason=f"human reinstated {agent} (score={rec.score})",
        )
        return {"agent": agent, "record": rec.model_dump()}

    return app

