"""FastAPI server for the HatTrick single-page control UI (127.0.0.1 locally or serverless)."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse

from hattrick.attacks import run_attack
from hattrick.chain import (
    SEPOLIA_CHAIN_ID,
    ChainError,
    SepoliaHub,
    etherscan_address_url,
    etherscan_tx_url,
    run_id_bytes,
    session_agent_id,
)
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
    owners_path: Path | None = None,
    default_delay: float = 0.0,
    sync_runs: bool | None = None,
    readonly_sepolia_ref: dict[str, Any] | None = None,
) -> FastAPI:
    """Create a FastAPI app sharing .run/ state with the CLI."""
    resolved_owners_path = (data_dir / "owners.json") if owners_path is None else owners_path
    use_sync_runs = bool(os.getenv("VERCEL")) if sync_runs is None else sync_runs
    app = FastAPI(title="HatTrick", version="0.1.0")
    run_lock = threading.Lock()
    state_lock = threading.Lock()
    init_lock = threading.Lock()
    ro_cache: dict[str, Any] = {"ts": 0.0, "payload": None}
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
            and resolved_owners_path.exists()
        )

    def _ensure_runtime(*, allow_init: bool = True) -> NetworkRuntime | None:
        if _runtime_ready():
            return load_network(
                run_dir=run_dir,
                data_dir=data_dir,
                owners_path=resolved_owners_path,
            )
        if not allow_init:
            return None
        with init_lock:
            if _runtime_ready():
                return load_network(
                    run_dir=run_dir,
                    data_dir=data_dir,
                    owners_path=resolved_owners_path,
                )
            with state_lock:
                if job_state["running"]:
                    return None
            return init_network(
                run_dir=run_dir,
                data_dir=data_dir,
                owners_path=resolved_owners_path,
            )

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

        if use_sync_runs:
            try:
                result = fn()
                with state_lock:
                    job_state["last_result"] = result
                    job_state["running"] = False
                    job_state["finished_at"] = time.time()
                return JSONResponse(
                    status_code=200,
                    content={
                        "status": "completed",
                        "kind": kind,
                        "result": result,
                        "state": get_state(),
                        "events": get_events(),
                    },
                )
            except Exception as exc:
                with state_lock:
                    job_state["last_error"] = str(exc)
                return JSONResponse(status_code=500, content={"error": str(exc)})
            finally:
                with state_lock:
                    job_state["running"] = False
                    if job_state["finished_at"] is None:
                        job_state["finished_at"] = time.time()
                run_lock.release()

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

    def _empty_chain_payload() -> dict[str, Any]:
        return {
            "chain_mode": "off",
            "contract_address": None,
            "contract_url": None,
            "owners_etherscan": {},
            "txs": [],
            "verify_status": "Not verified",
            "verify_detail": "Sepolia chain is off",
        }

    def _readonly_sepolia_payload() -> dict[str, Any]:
        assert readonly_sepolia_ref is not None
        now = time.time()
        if ro_cache["payload"] is not None and (now - ro_cache["ts"]) < 120.0:
            return ro_cache["payload"]
        addr = str(readonly_sepolia_ref["contract_address"])
        owners_links = {
            oid: etherscan_address_url(evm_addr)
            for oid, evm_addr in readonly_sepolia_ref.get("owners", {}).items()
        }
        txs_out = [
            {
                "kind": t["kind"],
                "label": t["label"],
                "status": t["status"],
                "tx_hash": t["tx_hash"],
                "url": etherscan_tx_url(t["tx_hash"]),
                "error": None,
            }
            for t in readonly_sepolia_ref.get("txs", [])
        ]
        verify_status = "Not verified"
        verify_detail = "Could not reach public Sepolia RPC"
        try:
            from web3 import Web3

            w3 = Web3(
                Web3.HTTPProvider(
                    readonly_sepolia_ref["rpc_url"],
                    request_kwargs={"timeout": 5.0},
                )
            )
            if int(w3.eth.chain_id) != SEPOLIA_CHAIN_ID:
                raise ChainError("Non-Sepolia RPC chain id")
            abi_path = Path(__file__).resolve().parent.parent / "contracts" / "HatTrickHub.json"
            import json as _json

            abi = _json.loads(abi_path.read_text(encoding="utf-8"))["abi"]
            contract = w3.eth.contract(address=w3.to_checksum_address(addr), abi=abi)
            sid = str(readonly_sepolia_ref["session_id"])
            rid = run_id_bytes(sid, str(readonly_sepolia_ref["task_id"]))
            chain_hash = "0x" + bytes(contract.functions.runHash(rid).call()).hex().lower()
            expected_hash = str(readonly_sepolia_ref["expected_log_hash"]).lower()
            issues: list[str] = []
            if chain_hash != expected_hash:
                issues.append("reference run logHash mismatch")
            live_scores: list[str] = []
            for aid, exp_milli in readonly_sepolia_ref.get("expected_scores_milli", {}).items():
                got = int(contract.functions.scoreOf(session_agent_id(sid, aid)).call())
                live_scores.append(f"{aid}={got / 1000:.3f}")
                if got < int(exp_milli):
                    issues.append(f"{aid} score below committed run ({got / 1000:.3f} < {exp_milli / 1000:.3f})")
            if issues:
                verify_status = "Mismatch"
                verify_detail = "; ".join(issues)
            else:
                verify_status = "Match"
                verify_detail = (
                    f"Live read-only Sepolia check for {readonly_sepolia_ref['task_id']} "
                    f"(on-chain scores: {', '.join(live_scores)}; writes disabled on public demo)"
                )
        except Exception as exc:
            verify_status = "Not verified"
            verify_detail = f"Read-only RPC check unavailable: {exc}"

        payload = {
            "chain_mode": "sepolia (read-only)",
            "contract_address": addr,
            "contract_url": etherscan_address_url(addr),
            "owners_etherscan": owners_links,
            "txs": txs_out,
            "verify_status": verify_status,
            "verify_detail": verify_detail,
        }
        ro_cache["ts"] = now
        ro_cache["payload"] = payload
        return payload

    def _chain_payload(runtime: NetworkRuntime) -> dict[str, Any]:
        if runtime.chain is None:
            if readonly_sepolia_ref is not None:
                return _readonly_sepolia_payload()
            return _empty_chain_payload()
        try:
            cstate = runtime.chain.load_state()
        except ChainError as exc:
            return {
                "chain_mode": "sepolia",
                "contract_address": None,
                "contract_url": None,
                "owners_etherscan": {},
                "txs": [],
                "verify_status": "Not verified",
                "verify_detail": str(exc),
            }
        addr = cstate.get("contract_address") or None
        owners_links = {
            oid: etherscan_address_url(evm_addr)
            for oid, evm_addr in cstate.get("owners", {}).items()
            if isinstance(evm_addr, str) and evm_addr.startswith("0x")
        }
        txs_out = []
        for item in reversed(cstate.get("txs", [])):
            tx_hash = item.get("tx_hash")
            txs_out.append(
                {
                    "kind": item.get("kind"),
                    "label": item.get("label"),
                    "status": item.get("status"),
                    "tx_hash": tx_hash,
                    "url": etherscan_tx_url(tx_hash) if tx_hash else None,
                    "error": item.get("error"),
                }
            )
        local_scores = runtime.ledger.local_scores()
        for entry in runtime.registry.list_entries():
            local_scores.setdefault(entry.profile.id, 0.0)
        verify = runtime.chain.verify_run(
            events_path=runtime.event_log.path,
            local_scores=local_scores,
        )
        return {
            "chain_mode": "sepolia",
            "contract_address": addr,
            "contract_url": etherscan_address_url(addr) if addr else None,
            "owners_etherscan": owners_links,
            "txs": txs_out,
            "verify_status": verify["status"],
            "verify_detail": verify["detail"],
        }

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
                    "sync_runs": use_sync_runs,
                    **_empty_chain_payload(),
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
            chain_info = _chain_payload(runtime)
        except (OSError, ValueError):
            if snap["running"]:
                return {
                    "agents": [],
                    "stopped": [],
                    "min_score": MIN_SCORE,
                    "log_valid": True,
                    "log_count": 0,
                    "log_error": None,
                    "sync_runs": use_sync_runs,
                    **_empty_chain_payload(),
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
            "sync_runs": use_sync_runs,
            **chain_info,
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
        effective_delay = 0.0 if use_sync_runs else delay

        def _do_run() -> dict[str, Any]:
            runtime = load_network(
                run_dir=run_dir,
                data_dir=data_dir,
                owners_path=resolved_owners_path,
            )
            result = run_task(runtime, fixtures_dir=fixtures_dir, delay=effective_delay)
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
        with init_lock:
            pass

        def _do_attack() -> dict[str, Any]:
            with init_lock:
                report = run_attack(
                    normalized,
                    run_dir=run_dir,
                    data_dir=data_dir,
                    fixtures_dir=fixtures_dir,
                    owners_path=resolved_owners_path,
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
        if runtime.chain is not None:
            targets = (
                [e.profile.id for e in runtime.registry.list_entries()]
                if agent == "all"
                else [agent]
            )
            for aid in targets:
                try:
                    runtime.chain.set_revoked(aid, True)
                except ChainError:
                    pass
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
        if runtime.chain is not None:
            targets = (
                [e.profile.id for e in runtime.registry.list_entries()]
                if agent == "all"
                else [agent]
            )
            for aid in targets:
                try:
                    runtime.chain.set_revoked(aid, False)
                except ChainError:
                    pass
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
