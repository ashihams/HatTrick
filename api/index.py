"""Vercel serverless entrypoint serving HatTrick in safe mock mode using /tmp state."""

from __future__ import annotations

import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if not (ROOT_DIR / "prompts").exists():
    raise RuntimeError(f"Expected prompts/ under {ROOT_DIR}")
os.chdir(ROOT_DIR)
# Keep public serverless demo strictly offline-safe with no API key required.
os.environ["HATTRICK_MODE"] = "mock"

from hattrick.server import create_app  # noqa: E402

app = create_app(
    run_dir=Path("/tmp/hattrick/.run"),
    data_dir=ROOT_DIR / "data",
    fixtures_dir=ROOT_DIR / "fixtures",
    owners_path=Path("/tmp/hattrick/owners.json"),
    sync_runs=True,
)

