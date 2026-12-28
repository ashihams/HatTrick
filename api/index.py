"""Vercel serverless entrypoint for the live Sepolia-backed HatTrick demo."""

from __future__ import annotations

import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if not (ROOT_DIR / "prompts").exists():
    raise RuntimeError(f"Expected prompts/ under {ROOT_DIR}")
os.chdir(ROOT_DIR)

# Keep model runs deterministic while allowing the configured wallet to commit
# each run to the already deployed Sepolia HatTrickHub contract.
os.environ["HATTRICK_MODE"] = "mock"
os.environ["HATTRICK_CHAIN"] = "sepolia"

from hattrick.server import create_app  # noqa: E402

app = create_app(
    run_dir=Path("/tmp/hattrick/.run"),
    data_dir=ROOT_DIR / "data",
    fixtures_dir=ROOT_DIR / "fixtures",
    owners_path=Path("/tmp/hattrick/owners.json"),
    sync_runs=True,
)
