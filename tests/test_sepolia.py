"""Offline unit tests for the Sepolia HatTrickHub integration (chain id 11155111 only)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from hattrick.chain import (
    SEPOLIA_CHAIN_ID,
    ChainError,
    SepoliaHub,
    canonical_log_hash,
    etherscan_address_url,
    etherscan_tx_url,
    owner_evm_address,
    run_id_bytes,
    session_agent_id,
)
from hattrick.attacks import run_attack
from hattrick.identity import sign_envelope
from hattrick.orchestrator import init_network


class _FakeFn:
    def __init__(self, name: str, args: tuple, state: dict):
        self.name = name
        self.args = args
        self.state = state

    def build_transaction(self, tx: dict) -> dict:
        return {"to": "0x1111111111111111111111111111111111111111", "data": self.name, **tx}

    def call(self, tx: dict | None = None):
        _ = tx
        if self.name == "runHash":
            return self.state["runHash"].get(self.args[0], b"\x00" * 32)
        if self.name == "scoreOf":
            return self.state["scoreOf"].get(self.args[0], 0)
        if self.name == "agents":
            return self.state["agents"].get(self.args[0], ("0x0", b"\x00" * 32, False))
        if self.name == "review":
            if self.state.get("revert"):
                raise ValueError(self.state["revert"])
            return None
        raise AssertionError(f"Unexpected call {self.name}")


class _FakeContract:
    def __init__(self, state: dict):
        self.functions = SimpleNamespace(
            register=lambda *a: _FakeFn("register", a, state),
            setRevoked=lambda *a: _FakeFn("setRevoked", a, state),
            commitRun=lambda *a: _FakeFn("commitRun", a, state),
            review=lambda *a: _FakeFn("review", a, state),
            runHash=lambda *a: _FakeFn("runHash", a, state),
            scoreOf=lambda *a: _FakeFn("scoreOf", a, state),
            agents=lambda *a: _FakeFn("agents", a, state),
        )


class _FakeEth:
    def __init__(self, chain_id: int, state: dict):
        self.chain_id = chain_id
        self.state = state
        self.sent_nonces: list[int] = []

    def get_transaction_count(self, address: str, block: str = "pending") -> int:
        _ = (address, block)
        return len(self.sent_nonces)

    def send_raw_transaction(self, raw_tx: bytes) -> bytes:
        idx = len(self.sent_nonces)
        self.sent_nonces.append(idx)
        return (idx + 1).to_bytes(32, "big")

    def wait_for_transaction_receipt(self, tx_hash: bytes, timeout: int = 180):
        _ = (tx_hash, timeout)
        return SimpleNamespace(status=self.state.get("receipt_status", 1), contractAddress="0x" + "1" * 40)

    def contract(self, address: str, abi: list):
        _ = (address, abi)
        return _FakeContract(self.state)


class _FakeAccount:
    address = "0x2222222222222222222222222222222222222222"

    def sign_transaction(self, tx: dict):
        return SimpleNamespace(raw_transaction=json.dumps(tx).encode("utf-8"))


def _fake_w3(chain_id: int, state: dict):
    eth = _FakeEth(chain_id, state)
    w3 = SimpleNamespace(eth=eth, to_checksum_address=lambda a: a)
    return w3, _FakeAccount()


def test_refuses_non_sepolia_chain_id(tmp_path: Path) -> None:
    state: dict = {"runHash": {}, "scoreOf": {}, "agents": {}}
    hub = SepoliaHub(
        run_dir=tmp_path / ".run",
        contract_address="0x" + "1" * 40,
        w3_factory=lambda: _fake_w3(1, state),  # Ethereum mainnet -> must refuse
    )
    hub.init_session(session_id="sess1")
    with pytest.raises(ChainError, match="Refusing non-Sepolia chain id 1"):
        hub.deploy_contract()


def test_session_ids_and_etherscan_urls() -> None:
    a1 = session_agent_id("sess-a", "white")
    a2 = session_agent_id("sess-b", "white")
    assert a1 != a2
    assert owner_evm_address("sess-a", "owner-mallory") == owner_evm_address("sess-a", "owner-mallory")
    assert owner_evm_address("sess-a", "owner-alice") != owner_evm_address("sess-a", "owner-bob")
    assert etherscan_address_url("0xabc") == "https://sepolia.etherscan.io/address/0xabc"
    assert etherscan_tx_url("abc") == "https://sepolia.etherscan.io/tx/0xabc"


def test_queue_verify_states_and_fake_review_eth_call(tmp_path: Path) -> None:
    state: dict = {
        "runHash": {},
        "scoreOf": {},
        "agents": {},
        "revert": "execution reverted: same owner",
    }
    hub = SepoliaHub(
        run_dir=tmp_path / ".run",
        contract_address="0x" + "1" * 40,
        w3_factory=lambda: _fake_w3(SEPOLIA_CHAIN_ID, state),
    )
    sid = hub.init_session(session_id="s1")

    events_path = tmp_path / ".run" / "events.jsonl"
    events_path.parent.mkdir(parents=True, exist_ok=True)
    events_path.write_text('{"seq":1}\n', encoding="utf-8")

    # No run yet -> Not verified
    assert hub.verify_run(events_path=events_path, local_scores={"white": 1.6})["status"] == "Not verified"

    hub.register_agent("white", "owner-alice", "pk-white")
    hub.commit_run(
        task_id="t1",
        events_path=events_path,
        deltas={"white": 1.6},
        local_scores={"white": 1.6},
    )
    hub.wait_idle()

    # Populate simulated chain storage to mirror confirmed commitRun
    rid = run_id_bytes(sid, "t1")
    aid = session_agent_id(sid, "white")
    state["runHash"][rid] = canonical_log_hash(events_path)
    state["scoreOf"][aid] = 1600

    assert hub.verify_run(events_path=events_path, local_scores={"white": 1.6})["status"] == "Match"

    # Later append-only events do not change the committed run's log prefix.
    with events_path.open("a", encoding="utf-8") as log_file:
        log_file.write('{"seq":2}\n')
    assert hub.verify_run(events_path=events_path, local_scores={"white": 1.6})["status"] == "Match"

    # Editing an event included in the committed prefix -> Mismatch.
    events_path.write_text('{"seq":1,"edited":true}\n{"seq":2}\n', encoding="utf-8")
    assert hub.verify_run(events_path=events_path, local_scores={"white": 1.6})["status"] == "Mismatch"

    # eth_call fake review simulation returns revert reason without sending a tx
    sim = hub.simulate_fake_review("t1", "sybil_1", "mallory")
    assert sim["reverted"] is True
    assert "same owner" in sim["reason"]


def test_failed_send_never_reports_match(tmp_path: Path) -> None:
    state: dict = {"runHash": {}, "scoreOf": {}, "agents": {}, "receipt_status": 0}
    hub = SepoliaHub(
        run_dir=tmp_path / ".run",
        contract_address="0x" + "1" * 40,
        w3_factory=lambda: _fake_w3(SEPOLIA_CHAIN_ID, state),
    )
    hub.init_session(session_id="s-fail")
    events_path = tmp_path / ".run" / "events.jsonl"
    events_path.parent.mkdir(parents=True, exist_ok=True)
    events_path.write_text('{"seq":1}\n', encoding="utf-8")

    hub.commit_run(task_id="t-fail", events_path=events_path, deltas={"white": 1.6}, local_scores={"white": 1.6})
    hub.wait_idle()
    assert hub.verify_run(events_path=events_path, local_scores={"white": 1.6})["status"] == "Not verified"


def test_gate_denies_when_revoked_on_chain(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    root = Path(__file__).resolve().parent.parent
    shutil.copy2(root / "data" / "brief.md", data_dir / "brief.md")
    shutil.copy2(root / "data" / "truth.json", data_dir / "truth.json")
    shutil.copy2(root / "data" / "agents.json", data_dir / "agents.json")
    rt = init_network(run_dir=tmp_path / ".run", data_dir=data_dir, chain_enabled=False)
    rt.gate.chain = SimpleNamespace(is_revoked=lambda aid: aid == "white-3")  # type: ignore[assignment]

    env = sign_envelope(rt.agent_private_key("white-3"), "white-3", "t1", "extract_facts", {})
    decision = rt.gate.check_before(env, "extract_facts")
    assert not decision.allowed
    assert "revoked" in decision.reason.lower()


def test_attacks_always_run_with_chain_off(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HATTRICK_CHAIN", "sepolia")
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    root = Path(__file__).resolve().parent.parent
    shutil.copy2(root / "data" / "brief.md", data_dir / "brief.md")
    shutil.copy2(root / "data" / "truth.json", data_dir / "truth.json")
    shutil.copy2(root / "data" / "agents.json", data_dir / "agents.json")

    report = run_attack("impersonation", run_dir=tmp_path / ".run", data_dir=data_dir)
    assert report["after"]["mallory"]["score"] == -10.0
    assert not (tmp_path / ".run" / "chain.json").exists()

