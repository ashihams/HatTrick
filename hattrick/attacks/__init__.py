"""Reproducible attack scenarios for HatTrick."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hattrick.attacks.bad_work import run_bad_work_attack
from hattrick.attacks.fake_reviews import run_fake_reviews_attack
from hattrick.attacks.impersonation import run_impersonation_attack
from hattrick.llm import DEFAULT_FIXTURES_DIR
from hattrick.orchestrator import DEFAULT_DATA_DIR, DEFAULT_RUN_DIR


def run_attack(
    name: str,
    *,
    run_dir: Path = DEFAULT_RUN_DIR,
    data_dir: Path = DEFAULT_DATA_DIR,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
    owners_path: Path | None = None,
) -> dict[str, Any]:
    """Dispatch an attack scenario by name from fresh state."""
    normalized = name.strip().lower().replace("_", "-")
    if normalized == "impersonation":
        return run_impersonation_attack(
            run_dir=run_dir,
            data_dir=data_dir,
            owners_path=owners_path,
        )
    if normalized == "fake-reviews":
        return run_fake_reviews_attack(
            run_dir=run_dir,
            data_dir=data_dir,
            owners_path=owners_path,
        )
    if normalized == "bad-work":
        return run_bad_work_attack(
            run_dir=run_dir,
            data_dir=data_dir,
            fixtures_dir=fixtures_dir,
            owners_path=owners_path,
        )
    raise ValueError(f"Unknown attack {name!r}; expected impersonation, fake-reviews, or bad-work")


__all__ = [
    "run_attack",
    "run_bad_work_attack",
    "run_fake_reviews_attack",
    "run_impersonation_attack",
]

