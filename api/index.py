"""Vercel serverless entrypoint serving HatTrick in safe mock mode with read-only Sepolia proof."""

from __future__ import annotations

import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if not (ROOT_DIR / "prompts").exists():
    raise RuntimeError(f"Expected prompts/ under {ROOT_DIR}")
os.chdir(ROOT_DIR)
# Keep public serverless demo strictly keyless: mock LLM + read-only Sepolia verification.
os.environ["HATTRICK_MODE"] = "mock"
os.environ["HATTRICK_CHAIN"] = "off"

from hattrick.server import create_app  # noqa: E402

PUBLIC_SEPOLIA_REF = {
    "rpc_url": "https://ethereum-sepolia-rpc.publicnode.com",
    "contract_address": "0x24d9F9895fcC17494ea5C98364dda6D819f04397",
    "session_id": "767bd00da34fc74f",
    "task_id": "task-fa6a8beb",
    "expected_log_hash": "0xb6dfcb691b4568de58c1eb86f9cfe3f7a16026347af8efb1682285cfe914dc89",
    "expected_scores_milli": {"white": 1600, "green": 1600, "black": 1600},
    "owners": {
        "owner-alice": "0xc03ab6E92ad8c4ea7E57D11f3a702D3D3a4A3C28",
        "owner-bob": "0xd9ed0218F4637752beb8b8e913F3cdEDF2BB134C",
        "owner-carol": "0x17e5efac986A793c7D992CeB86A06d5F1aF0cB68",
    },
    "txs": [
        {
            "kind": "commitRun",
            "label": "commitRun task-fa6a8beb",
            "status": "confirmed",
            "tx_hash": "0xa47d2ba919dc343e9414e4ccc4e2ff4b63bc83de10590c00795d70357b9a6ebe",
        },
        {
            "kind": "register",
            "label": "register black",
            "status": "confirmed",
            "tx_hash": "0x91fef740c20688c38198bfc0b66d442084cf953af3d33e05b4568bf5bb57d6b5",
        },
        {
            "kind": "register",
            "label": "register green",
            "status": "confirmed",
            "tx_hash": "0x820f0138cb3a824186eebf7ec7341d1c142422e096aa44221fd8407c59f8f33e",
        },
        {
            "kind": "register",
            "label": "register white",
            "status": "confirmed",
            "tx_hash": "0x8e83a182b6e3daff582b95c0ce5fa2432b372aa55564b9093f359c303fd8e8d6",
        },
        {
            "kind": "deploy",
            "label": "deploy HatTrickHub",
            "status": "confirmed",
            "tx_hash": "0xda7f235c1dd97602127ae2541d3273b3b52e7e222ac5728f6614de13be146048",
        },
    ],
}

app = create_app(
    run_dir=Path("/tmp/hattrick/.run"),
    data_dir=ROOT_DIR / "data",
    fixtures_dir=ROOT_DIR / "fixtures",
    owners_path=Path("/tmp/hattrick/owners.json"),
    sync_runs=True,
    readonly_sepolia_ref=PUBLIC_SEPOLIA_REF,
)
