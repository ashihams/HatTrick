"""Milestone 7 tests for live LLM validation/retry logic and White-Black-Blue hat check."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import BaseModel

from hattrick import llm
from hattrick.llm import CallBudget, CallLimitExceeded, HatConfidence, HatFacts, HatRisks, LLMError


class _Mini(BaseModel):
    value: int


def test_live_mode_retries_once_then_succeeds(monkeypatch) -> None:
    calls: list[list[dict]] = []

    def fake_invoke(agent, messages, schema, *, model=None):
        calls.append(list(messages))
        if len(calls) == 1:
            return "not-json"
        return '{"value": 42}'

    monkeypatch.setattr(llm, "_invoke_live_agent", fake_invoke)
    budget = CallBudget(5)
    out = llm.generate(
        "white",
        [{"role": "user", "content": "hi"}],
        schema=_Mini,
        mode="live",
        budget=budget,
    )
    assert out == _Mini(value=42)
    assert len(calls) == 2
    assert budget.used == 2
    assert "failed JSON/schema validation" in calls[1][-1]["content"]


def test_live_mode_fails_after_one_retry(monkeypatch) -> None:
    calls = 0

    def always_bad(agent, messages, schema, *, model=None):
        nonlocal calls
        calls += 1
        return "```json\n{\"wrong\": true}\n```"

    monkeypatch.setattr(llm, "_invoke_live_agent", always_bad)
    with pytest.raises(LLMError, match="failed after retry"):
        llm.generate("green", [{"role": "user", "content": "go"}], schema=_Mini, mode="live")
    assert calls == 2


def test_live_mode_respects_call_budget(monkeypatch) -> None:
    def fake_invoke(agent, messages, schema, *, model=None):
        return '{"wrong": true}'

    monkeypatch.setattr(llm, "_invoke_live_agent", fake_invoke)
    budget = CallBudget(1)
    with pytest.raises(CallLimitExceeded):
        llm.generate("black", [{"role": "user", "content": "go"}], schema=_Mini, mode="live", budget=budget)
    assert budget.used == 1


def test_hat_check_runs_white_black_blue_prompts_and_clamps_p(monkeypatch) -> None:
    seen: list[tuple[str, str]] = []

    def fake_invoke(agent, messages, schema, *, model=None):
        user_msg = next(m["content"] for m in messages if m["role"] == "user")
        seen.append((agent, user_msg))
        if schema is HatFacts:
            return HatFacts(facts=["3 rooms", "budget 600"])
        if schema is HatRisks:
            return HatRisks(risks=["room capacity overflow"])
        if schema is HatConfidence:
            return HatConfidence(p=1.2)  # must clamp to 0.99
        raise AssertionError(f"Unexpected schema {schema}")

    monkeypatch.setattr(llm, "_invoke_live_agent", fake_invoke)
    budget = CallBudget(10)
    p = llm.run_hat_check("green", "Schedule 8 projects", mode="live", budget=budget)

    assert p == 0.99
    assert budget.used == 3
    assert [agent for agent, _ in seen] == ["white_hat", "black_hat", "blue_hat"]
    assert "3 rooms" in seen[1][1]
    assert "room capacity overflow" in seen[2][1]


def test_hat_check_mock_uses_three_steps_and_returns_0_8() -> None:
    budget = CallBudget(1)
    p = llm.run_hat_check("white", "Schedule 8 projects", mode="mock", budget=budget)
    assert p == 0.8
    assert budget.used == 0


def test_build_chat_model_requires_api_key(monkeypatch) -> None:
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setattr(llm, "load_dotenv", lambda **kwargs: False)
    with pytest.raises(LLMError, match="LLM_API_KEY"):
        llm.build_chat_model()

