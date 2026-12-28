"""Optional Sepolia on-chain hub (HATTRICK_CHAIN=off|sepolia, chain id 11155111 only)."""

from __future__ import annotations

import hashlib
import json
import os
import queue
import secrets
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv

from hattrick.identity import write_text_atomic

SEPOLIA_CHAIN_ID = 11155111
ETHERSCAN_BASE = "https://sepolia.etherscan.io"
DEFAULT_RUN_DIR = Path(".run")
DEFAULT_ARTIFACT_PATH = Path(__file__).resolve().parent.parent / "contracts" / "HatTrickHub.json"
CHAIN_STATE_FILE = "chain.json"

VerifyStatus = Literal["Match", "Mismatch", "Pending", "Not verified"]


class ChainError(RuntimeError):
    """Raised when Sepolia config is invalid, chain id != 11155111, or an RPC call fails."""


def get_chain_mode() -> str:
    """Return 'off' or 'sepolia' (defaults to 'off')."""
    load_dotenv(override=False)
    val = os.getenv("HATTRICK_CHAIN", "off").strip().lower() or "off"
    if val not in {"off", "sepolia"}:
        raise ChainError(f"Unsupported HATTRICK_CHAIN={val!r}; expected 'off' or 'sepolia'")
    return val


def is_chain_enabled() -> bool:
    """Return True when HATTRICK_CHAIN=sepolia."""
    return get_chain_mode() == "sepolia"


def etherscan_address_url(address: str) -> str:
    """Return the Sepolia Etherscan link for a contract or owner address."""
    return f"{ETHERSCAN_BASE}/address/{address}"


def etherscan_tx_url(tx_hash: str) -> str:
    """Return the Sepolia Etherscan link for a transaction hash."""
    h = tx_hash if tx_hash.startswith("0x") else f"0x{tx_hash}"
    return f"{ETHERSCAN_BASE}/tx/{h}"


def session_agent_id(session_id: str, local_id: str) -> bytes:
    """Compute sha256(session_id + local_id) so each init gets fresh on-chain agents."""
    return hashlib.sha256(f"{session_id}{local_id}".encode("utf-8")).digest()


def key_hash(public_key_b64: str) -> bytes:
    """Compute sha256 of an agent's Ed25519 public key."""
    return hashlib.sha256(public_key_b64.encode("utf-8")).digest()


def run_id_bytes(session_id: str, task_id: str) -> bytes:
    """Compute deterministic bytes32 runId scoped to session_id and task_id."""
    return hashlib.sha256(f"{session_id}:{task_id}".encode("utf-8")).digest()


def canonical_log_hash(events_path: Path) -> bytes:
    """Compute SHA-256 of events.jsonl (LF-normalized) so any local edit changes the hash."""
    if not events_path.exists():
        return hashlib.sha256(b"").digest()
    data = events_path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).digest()


def _canonical_log_snapshot(events_path: Path) -> tuple[bytes, int]:
    """Return the canonical event-log hash and number of lines in one file read."""
    if not events_path.exists():
        data = b""
    else:
        data = events_path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).digest(), len(data.splitlines())


def _canonical_log_prefix_hash(events_path: Path, line_count: int) -> bytes:
    """Hash exactly the first line_count events, excluding legitimate later appends."""
    if line_count < 0:
        raise ValueError("Log event count cannot be negative")
    if not events_path.exists():
        data = b""
    else:
        data = events_path.read_bytes().replace(b"\r\n", b"\n")
    lines = data.splitlines(keepends=True)
    return hashlib.sha256(b"".join(lines[:line_count])).digest()


def owner_evm_address(session_id: str, owner_id: str) -> str:
    """Derive a deterministic non-zero address-only EVM identity for an owner (no private key)."""
    from eth_utils import to_checksum_address

    raw = hashlib.sha256(f"owner:{session_id}:{owner_id}".encode("utf-8")).digest()[:20]
    if raw == b"\x00" * 20:
        raw = b"\x01" + b"\x00" * 19
    return to_checksum_address("0x" + raw.hex())


def score_to_thousandths(delta: float) -> int:
    """Convert a floating-point score delta to integer thousandths."""
    return int(round(delta * 1000))


def _redact_secret(text: str) -> str:
    """Strip RPC URL and deployer key values from error strings before storing or printing."""
    cleaned = text
    for env_name in ("SEPOLIA_RPC_URL", "DEPLOYER_PRIVATE_KEY"):
        secret = os.getenv(env_name, "").strip()
        if secret and len(secret) >= 6:
            cleaned = cleaned.replace(secret, f"[REDACTED:{env_name}]")
            if secret.startswith("0x"):
                cleaned = cleaned.replace(secret[2:], f"[REDACTED:{env_name}]")
    return cleaned


def _new_chain_state(session_id: str, contract_address: str) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "contract_address": contract_address,
        "owners": {},
        "txs": [],
        "latest_run": None,
    }


def _load_artifact(artifact_path: Path = DEFAULT_ARTIFACT_PATH) -> tuple[list[dict[str, Any]], str]:
    try:
        raw = json.loads(artifact_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ChainError(f"Failed to read contract artifact {artifact_path}: {exc}") from exc
    abi = raw.get("abi")
    bytecode = raw.get("bytecode")
    if not isinstance(abi, list) or not isinstance(bytecode, str) or not bytecode:
        raise ChainError(f"Invalid artifact format in {artifact_path}")
    return abi, bytecode


def _get_sepolia_creds() -> tuple[str, str]:
    load_dotenv(override=False)
    rpc_url = os.getenv("SEPOLIA_RPC_URL", "").strip()
    priv_key = os.getenv("DEPLOYER_PRIVATE_KEY", "").strip()
    if not rpc_url:
        raise ChainError("SEPOLIA_RPC_URL is required when HATTRICK_CHAIN=sepolia")
    if not priv_key:
        raise ChainError("DEPLOYER_PRIVATE_KEY is required when HATTRICK_CHAIN=sepolia")
    return rpc_url, priv_key


def _configured_contract_address(run_dir: Path) -> str:
    load_dotenv(override=False)
    env_addr = os.getenv("HATTRICK_CONTRACT_ADDRESS", "").strip()
    if env_addr:
        return env_addr
    state_path = run_dir / CHAIN_STATE_FILE
    if state_path.exists():
        try:
            raw = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("contract_address"), str):
                return raw["contract_address"]
        except (OSError, json.JSONDecodeError):
            pass
    return ""


class SepoliaHub:
    """Single-queue background sender and verifier for HatTrickHub on Sepolia (11155111)."""

    def __init__(
        self,
        *,
        run_dir: Path = DEFAULT_RUN_DIR,
        artifact_path: Path = DEFAULT_ARTIFACT_PATH,
        contract_address: str | None = None,
        timeout_s: float = 20.0,
        w3_factory: Any | None = None,
    ) -> None:
        self.run_dir = run_dir
        self.artifact_path = artifact_path
        self._explicit_address = contract_address
        self.timeout_s = timeout_s
        self._w3_factory = w3_factory
        self._state_lock = threading.Lock()
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._next_nonce: int | None = None

    @property
    def state_path(self) -> Path:
        return self.run_dir / CHAIN_STATE_FILE

    def init_session(self, *, session_id: str | None = None) -> str:
        """Create a fresh session_id in .run/chain.json so every init registers fresh agents."""
        sid = session_id or os.getenv("HATTRICK_SESSION_ID", "").strip() or secrets.token_hex(8)
        addr = self._explicit_address or _configured_contract_address(self.run_dir)
        state = _new_chain_state(sid, addr)
        with self._state_lock:
            write_text_atomic(self.state_path, json.dumps(state, indent=2) + "\n")
        return sid

    def load_state(self) -> dict[str, Any]:
        """Load .run/chain.json state."""
        if not self.state_path.exists():
            raise ChainError(f"Chain state missing: {self.state_path}")
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ChainError(f"Failed to read chain state: {exc}") from exc
        if not isinstance(raw, dict):
            raise ChainError("Invalid chain state JSON object")
        return raw

    def _save_state_unlocked(self, state: dict[str, Any]) -> None:
        write_text_atomic(self.state_path, json.dumps(state, indent=2) + "\n")

    def _connect(self, *, need_key: bool = True) -> tuple[Any, Any | None]:
        try:
            from web3 import Web3
        except ImportError as exc:
            raise ChainError("web3 is not installed; run pip install -r requirements.txt") from exc

        if self._w3_factory is not None:
            w3, acct = self._w3_factory()
        else:
            if need_key:
                rpc_url, priv_key = _get_sepolia_creds()
                w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": self.timeout_s}))
                acct = w3.eth.account.from_key(priv_key)
            else:
                load_dotenv(override=False)
                rpc_url = os.getenv("SEPOLIA_RPC_URL", "").strip()
                if not rpc_url:
                    raise ChainError("SEPOLIA_RPC_URL is required when HATTRICK_CHAIN=sepolia")
                w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": self.timeout_s}))
                acct = None

        try:
            chain_id = int(w3.eth.chain_id)
        except Exception as exc:
            raise ChainError(f"Sepolia RPC unreachable: {_redact_secret(str(exc))}") from exc
        if chain_id != SEPOLIA_CHAIN_ID:
            raise ChainError(
                f"Refusing non-Sepolia chain id {chain_id}; only Sepolia ({SEPOLIA_CHAIN_ID}) is allowed"
            )
        return w3, acct

    def _contract(self, w3: Any, address: str | None = None) -> Any:
        abi, _ = _load_artifact(self.artifact_path)
        target = address or self._explicit_address or _configured_contract_address(self.run_dir)
        if not target:
            raise ChainError("HATTRICK_CONTRACT_ADDRESS is not set; run chain-deploy first")
        return w3.eth.contract(address=w3.to_checksum_address(target), abi=abi)

    def deploy_contract(self) -> dict[str, str]:
        """Deploy HatTrickHub once to Sepolia (chain id 11155111 enforced)."""
        w3, acct = self._connect(need_key=True)
        assert acct is not None
        abi, bytecode = _load_artifact(self.artifact_path)
        try:
            factory = w3.eth.contract(abi=abi, bytecode=bytecode)
            nonce = w3.eth.get_transaction_count(acct.address, "pending")
            tx = factory.constructor().build_transaction(
                {
                    "from": acct.address,
                    "nonce": nonce,
                    "chainId": SEPOLIA_CHAIN_ID,
                }
            )
            signed = acct.sign_transaction(tx)
            tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
            receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=180)
        except Exception as exc:
            raise ChainError(f"Sepolia deploy failed: {_redact_secret(str(exc))}") from exc
        if receipt.status != 1 or not receipt.contractAddress:
            raise ChainError("Sepolia deploy transaction reverted")

        address = str(receipt.contractAddress)
        tx_hex = tx_hash.hex()
        if not tx_hex.startswith("0x"):
            tx_hex = f"0x{tx_hex}"
        return {
            "contract_address": address,
            "tx_hash": tx_hex,
            "etherscan_address": etherscan_address_url(address),
            "etherscan_tx": etherscan_tx_url(tx_hex),
        }

    def _ensure_worker(self) -> None:
        with self._state_lock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._worker = threading.Thread(
                target=self._worker_loop,
                name="hattrick-sepolia-tx-queue",
                daemon=True,
            )
            self._worker.start()

    def _update_tx_entry(
        self,
        entry_id: str,
        *,
        status: str,
        tx_hash: str | None = None,
        error: str | None = None,
        run_task_id: str | None = None,
    ) -> None:
        with self._state_lock:
            if not self.state_path.exists():
                return
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            for item in state.get("txs", []):
                if item.get("entry_id") == entry_id:
                    item["status"] = status
                    if tx_hash is not None:
                        item["tx_hash"] = tx_hash
                    if error is not None:
                        item["error"] = error
                    break
            if run_task_id is not None and isinstance(state.get("latest_run"), dict):
                if state["latest_run"].get("task_id") == run_task_id:
                    state["latest_run"]["status"] = status
                    if tx_hash is not None:
                        state["latest_run"]["tx_hash"] = tx_hash
                    if error is not None:
                        state["latest_run"]["error"] = error
            self._save_state_unlocked(state)

    def _worker_loop(self) -> None:
        while True:
            job = self._queue.get()
            entry_id = job["entry_id"]
            run_task_id = job.get("run_task_id")
            try:
                w3, acct = self._connect(need_key=True)
                assert acct is not None
                contract = self._contract(w3, job.get("contract_address"))
                fn = job["build_fn"](contract)
                if self._next_nonce is None:
                    self._next_nonce = w3.eth.get_transaction_count(acct.address, "pending")
                tx = fn.build_transaction(
                    {
                        "from": acct.address,
                        "nonce": self._next_nonce,
                        "chainId": SEPOLIA_CHAIN_ID,
                    }
                )
                signed = acct.sign_transaction(tx)
                tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
                self._next_nonce += 1
                tx_hex = tx_hash.hex()
                if not tx_hex.startswith("0x"):
                    tx_hex = f"0x{tx_hex}"
                self._update_tx_entry(
                    entry_id,
                    status="pending",
                    tx_hash=tx_hex,
                    run_task_id=run_task_id,
                )
                receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=180)
                if receipt.status != 1:
                    self._update_tx_entry(
                        entry_id,
                        status="failed",
                        tx_hash=tx_hex,
                        error="transaction reverted",
                        run_task_id=run_task_id,
                    )
                else:
                    self._update_tx_entry(
                        entry_id,
                        status="confirmed",
                        tx_hash=tx_hex,
                        run_task_id=run_task_id,
                    )
            except Exception as exc:
                self._next_nonce = None
                self._update_tx_entry(
                    entry_id,
                    status="failed",
                    error=_redact_secret(str(exc)),
                    run_task_id=run_task_id,
                )
            finally:
                self._queue.task_done()

    def _enqueue(
        self,
        kind: str,
        label: str,
        build_fn: Any,
        *,
        run_meta: dict[str, Any] | None = None,
        owner_update: tuple[str, str] | None = None,
    ) -> str:
        entry_id = secrets.token_hex(6)
        with self._state_lock:
            state = self.load_state()
            contract_address = self._explicit_address or state.get("contract_address") or _configured_contract_address(self.run_dir)
            if contract_address:
                state["contract_address"] = contract_address
            if owner_update is not None:
                state.setdefault("owners", {})[owner_update[0]] = owner_update[1]
            state.setdefault("txs", []).append(
                {
                    "entry_id": entry_id,
                    "kind": kind,
                    "label": label,
                    "status": "pending",
                    "tx_hash": None,
                    "error": None,
                    "ts": time.time(),
                }
            )
            if run_meta is not None:
                state["latest_run"] = {**run_meta, "status": "pending", "tx_hash": None, "error": None}
            self._save_state_unlocked(state)

        self._ensure_worker()
        self._queue.put(
            {
                "entry_id": entry_id,
                "contract_address": contract_address,
                "build_fn": build_fn,
                "run_task_id": run_meta["task_id"] if run_meta else None,
            }
        )
        return entry_id

    def wait_idle(self, timeout_s: float = 60.0) -> bool:
        """Wait for queued transactions and report whether the queue drained."""
        deadline = time.monotonic() + timeout_s
        while self._queue.unfinished_tasks > 0 and time.monotonic() < deadline:
            time.sleep(0.05)
        return self._queue.unfinished_tasks == 0

    def scores_for(self, agent_ids: list[str]) -> dict[str, float]:
        """Read cumulative scores for local agent IDs in this session from Sepolia."""
        state = self.load_state()
        w3, _ = self._connect(need_key=False)
        contract = self._contract(w3, state.get("contract_address"))
        return {
            agent_id: int(contract.functions.scoreOf(session_agent_id(state["session_id"], agent_id)).call()) / 1000.0
            for agent_id in agent_ids
        }

    def register_agent(self, agent_id: str, owner_id: str, public_key_b64: str) -> str:
        """Queue register(sha256(session_id + agent_id), owner_addr, key_hash)."""
        state = self.load_state()
        sid = state["session_id"]
        aid = session_agent_id(sid, agent_id)
        owner_addr = owner_evm_address(sid, owner_id)
        kh = key_hash(public_key_b64)
        # Vercel uses a fixed session so cold starts can reuse already registered
        # agents instead of paying for ten duplicate registration transactions.
        if os.getenv("HATTRICK_SESSION_ID", "").strip():
            w3, _ = self._connect(need_key=False)
            contract = self._contract(w3, state.get("contract_address"))
            registered_owner = str(contract.functions.agents(aid).call()[0])
            if registered_owner.lower() != "0x0000000000000000000000000000000000000000":
                if registered_owner.lower() != owner_addr.lower():
                    raise ChainError(f"On-chain owner mismatch for fixed-session agent {agent_id}")
                with self._state_lock:
                    current = self.load_state()
                    current.setdefault("owners", {})[owner_id] = owner_addr
                    self._save_state_unlocked(current)
                return "already-registered"
        return self._enqueue(
            "register",
            f"register {agent_id}",
            lambda c: c.functions.register(aid, owner_addr, kh),
            owner_update=(owner_id, owner_addr),
        )

    def set_revoked(self, agent_id: str, value: bool) -> str:
        """Queue setRevoked(sha256(session_id + agent_id), value)."""
        state = self.load_state()
        aid = session_agent_id(state["session_id"], agent_id)
        return self._enqueue(
            "revoke" if value else "restore",
            f"setRevoked({agent_id}, {value})",
            lambda c: c.functions.setRevoked(aid, bool(value)),
        )

    def is_revoked(self, agent_id: str) -> bool:
        """Read agents(id).revoked from Sepolia. Raises ChainError if unreachable."""
        state = self.load_state()
        aid = session_agent_id(state["session_id"], agent_id)
        w3, _ = self._connect(need_key=False)
        contract = self._contract(w3, state.get("contract_address"))
        try:
            agent_tuple = contract.functions.agents(aid).call()
            return bool(agent_tuple[2])
        except Exception as exc:
            raise ChainError(f"Failed to read revoked flag for {agent_id!r}: {_redact_secret(str(exc))}") from exc

    def commit_run(
        self,
        *,
        task_id: str,
        events_path: Path,
        deltas: Mapping[str, float],
        local_scores: Mapping[str, float],
    ) -> str:
        """Queue one commitRun(runId, logHash, ids[], deltas[]) at the end of any run."""
        state = self.load_state()
        sid = state["session_id"]
        rid = run_id_bytes(sid, task_id)
        log_digest, log_event_count = _canonical_log_snapshot(events_path)
        ordered = sorted(deltas.items())
        ids = [session_agent_id(sid, aid) for aid, _ in ordered]
        delta_ints = [score_to_thousandths(delta) for _, delta in ordered]
        run_meta = {
            "task_id": task_id,
            "run_id_hex": "0x" + rid.hex(),
            "log_hash_hex": "0x" + log_digest.hex(),
            "log_event_count": log_event_count,
            "local_scores_milli": {k: score_to_thousandths(v) for k, v in local_scores.items()},
        }
        return self._enqueue(
            "commitRun",
            f"commitRun {task_id}",
            lambda c: c.functions.commitRun(rid, log_digest, ids, delta_ints),
            run_meta=run_meta,
        )

    def submit_review(self, task_id: str, reviewer_id: str, subject_id: str) -> str:
        """Queue review(runId, reviewer, subject) for an accepted peer review."""
        state = self.load_state()
        sid = state["session_id"]
        rid = run_id_bytes(sid, task_id)
        rev = session_agent_id(sid, reviewer_id)
        sub = session_agent_id(sid, subject_id)
        return self._enqueue(
            "review",
            f"review {reviewer_id}->{subject_id}",
            lambda c: c.functions.review(rid, rev, sub),
        )

    def simulate_fake_review(self, task_id: str, reviewer_id: str, subject_id: str) -> dict[str, Any]:
        """Simulate review() via eth_call (no gas) and return the contract revert reason."""
        state = self.load_state()
        sid = state["session_id"]
        rid = run_id_bytes(sid, task_id)
        rev = session_agent_id(sid, reviewer_id)
        sub = session_agent_id(sid, subject_id)
        w3, acct = self._connect(need_key=True)
        assert acct is not None
        contract = self._contract(w3, state.get("contract_address"))
        try:
            contract.functions.review(rid, rev, sub).call({"from": acct.address})
        except Exception as exc:
            return {"reverted": True, "reason": _redact_secret(str(exc))}
        return {"reverted": False, "reason": "call succeeded (unexpected)"}

    def verify_run(
        self,
        *,
        events_path: Path,
        local_scores: Mapping[str, float],
    ) -> dict[str, Any]:
        """Compare chain scores and run log hash against local values.

        Returns status in: Match | Mismatch | Pending | Not verified.
        """
        try:
            state = self.load_state()
        except ChainError as exc:
            return {"status": "Not verified", "detail": str(exc)}

        latest = state.get("latest_run")
        if not isinstance(latest, dict):
            return {"status": "Not verified", "detail": "No run committed yet in this session"}

        tx_status = latest.get("status")
        if tx_status == "pending":
            return {
                "status": "Pending",
                "detail": "commitRun transaction is still pending on Sepolia",
                "tx_hash": latest.get("tx_hash"),
            }
        if tx_status != "confirmed":
            return {
                "status": "Not verified",
                "detail": latest.get("error") or "commitRun transaction failed or unconfirmed",
                "tx_hash": latest.get("tx_hash"),
            }

        try:
            w3, _ = self._connect(need_key=False)
            contract = self._contract(w3, state.get("contract_address"))
            rid = bytes.fromhex(str(latest["run_id_hex"]).removeprefix("0x"))
            # Re-hash the exact event-log prefix committed by this run. Later
            # legitimate events are outside that prefix; edits within it fail.
            event_count = latest.get("log_event_count")
            if not isinstance(event_count, int) or isinstance(event_count, bool):
                return {
                    "status": "Not verified",
                    "detail": "Saved run does not include an event-log boundary; re-commit the run to verify tampering",
                    "tx_hash": latest.get("tx_hash"),
                }
            local_hash = "0x" + _canonical_log_prefix_hash(events_path, event_count).hex().lower()
            sid = state["session_id"]

            # The confirmed transaction receipt is the most reliable source
            # immediately after a write: a public RPC read replica may lag its
            # own receipt briefly when contract storage is queried at "latest".
            tx_hash = latest.get("tx_hash")
            if tx_hash:
                try:
                    from web3.logs import DISCARD

                    receipt = w3.eth.get_transaction_receipt(tx_hash)
                    committed = contract.events.RunCommitted().process_receipt(receipt, errors=DISCARD)
                    scored = contract.events.Scored().process_receipt(receipt, errors=DISCARD)
                    matching_runs = [
                        item for item in committed
                        if bytes(item["args"]["runId"]) == rid
                    ]
                    if matching_runs:
                        event_hash = "0x" + bytes(matching_runs[-1]["args"]["logHash"]).hex().lower()
                        event_scores = {
                            bytes(item["args"]["id"]): int(item["args"]["score"])
                            for item in scored
                        }
                        issues = []
                        if event_hash != local_hash:
                            issues.append(f"logHash mismatch (local={local_hash[:14]}.. chain={event_hash[:14]}..)")
                        expected_scores = latest.get("local_scores_milli") or {
                            aid: score_to_thousandths(score) for aid, score in local_scores.items()
                        }
                        for agent_id, score_milli in sorted(expected_scores.items()):
                            aid = session_agent_id(sid, agent_id)
                            chain_raw = event_scores.get(aid)
                            if chain_raw != int(score_milli):
                                shown = "missing" if chain_raw is None else f"{chain_raw / 1000.0:.3f}"
                                issues.append(
                                    f"{agent_id} score mismatch (local={int(score_milli) / 1000.0:.3f} chain={shown})"
                                )
                        if issues:
                            return {
                                "status": "Mismatch",
                                "detail": "; ".join(issues),
                                "tx_hash": tx_hash,
                                "local_log_hash": local_hash,
                                "chain_log_hash": event_hash,
                            }
                        return {
                            "status": "Match",
                            "detail": "run log hash and all agent scores match the confirmed Sepolia transaction",
                            "tx_hash": tx_hash,
                            "local_log_hash": local_hash,
                            "chain_log_hash": event_hash,
                        }
                except (AttributeError, ImportError, NotImplementedError):
                    # Lightweight fake providers in unit tests do not expose receipts.
                    pass

            issues: list[str] = []
            chain_hash = "0x" + "00" * 32
            # Public RPC load balancers can acknowledge a receipt before every
            # read replica exposes its storage writes. Retry brief mismatches.
            for attempt in range(5):
                chain_hash = "0x" + bytes(contract.functions.runHash(rid).call()).hex().lower()
                issues = []
                if chain_hash != local_hash:
                    issues.append(f"logHash mismatch (local={local_hash[:14]}.. chain={chain_hash[:14]}..)")

                for agent_id, local_score in sorted(local_scores.items()):
                    aid = session_agent_id(sid, agent_id)
                    chain_raw = int(contract.functions.scoreOf(aid).call())
                    local_raw = score_to_thousandths(local_score)
                    if chain_raw != local_raw:
                        issues.append(
                            f"{agent_id} score mismatch (local={local_raw / 1000.0:.3f} chain={chain_raw / 1000.0:.3f})"
                        )
                if not issues or attempt == 4:
                    break
                time.sleep(1.0)
        except Exception as exc:
            return {"status": "Not verified", "detail": _redact_secret(str(exc))}

        if issues:
            return {
                "status": "Mismatch",
                "detail": "; ".join(issues),
                "tx_hash": latest.get("tx_hash"),
                "local_log_hash": local_hash,
                "chain_log_hash": chain_hash,
            }
        return {
            "status": "Match",
            "detail": "run log hash and all agent scores match Sepolia",
            "tx_hash": latest.get("tx_hash"),
            "local_log_hash": local_hash,
            "chain_log_hash": chain_hash,
        }
