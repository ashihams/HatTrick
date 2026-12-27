"""LLM interface supporting mock fixtures (default) and call-budget enforcement."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

DEFAULT_FIXTURES_DIR = Path("fixtures")
DEFAULT_PROMPTS_DIR = Path("prompts")
DEFAULT_MAX_MODEL_CALLS = 20


class LLMError(RuntimeError):
    """Raised when model output cannot be produced or validated."""


class CallLimitExceeded(LLMError):
    """Raised when a run exceeds its configured maximum number of model calls."""


class CallBudget:
    """Tracks and enforces a per-run limit on agent model calls."""

    def __init__(self, max_calls: int = DEFAULT_MAX_MODEL_CALLS) -> None:
        self.max_calls = max_calls
        self.used = 0

    def consume(self, count: int = 1) -> None:
        """Consume count model calls or raise CallLimitExceeded."""
        if self.used + count > self.max_calls:
            raise CallLimitExceeded(
                f"Model call limit exceeded ({self.used + count} > {self.max_calls})"
            )
        self.used += count


def get_mode() -> str:
    """Return the active HATTRICK_MODE ('mock' by default)."""
    return os.getenv("HATTRICK_MODE", "mock").strip().lower() or "mock"


def load_prompt(agent: str, prompts_dir: Path = DEFAULT_PROMPTS_DIR) -> str:
    """Load the system prompt file for an agent/hat."""
    return (prompts_dir / f"{agent}.txt").read_text(encoding="utf-8").strip()


def load_fixture(
    fixture_name: str,
    schema: type[T],
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
) -> T:
    """Load a JSON fixture file and validate it against schema."""
    path = fixtures_dir / fixture_name
    raw = json.loads(path.read_text(encoding="utf-8"))
    return schema.model_validate(raw)


def generate(
    agent: str,
    messages: Sequence[dict[str, Any]],
    *,
    schema: type[T] | None = None,
    fixture_name: str | None = None,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
    budget: CallBudget | None = None,
    mode: str | None = None,
) -> Any:
    """Return a validated fixture in mock mode; live mode arrives in Milestone 7."""
    active_mode = get_mode() if mode is None else mode.strip().lower()
    if budget is not None:
        budget.consume(1)

    if active_mode == "mock":
        if schema is None or fixture_name is None:
            raise LLMError(f"Mock call for {agent!r} requires schema and fixture_name")
        return load_fixture(fixture_name, schema, fixtures_dir)

    if active_mode == "live":
        raise NotImplementedError("Live LLM mode will be wired in Milestone 7")

    raise LLMError(f"Unsupported HATTRICK_MODE: {active_mode!r}")

