"""LLM interface supporting mock fixtures (default) and OpenAI-compatible live mode."""

from __future__ import annotations

import json
import math
import os
import re
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, TypeVar

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.agents.structured_output import ToolStrategy
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, ConfigDict, ValidationError

T = TypeVar("T", bound=BaseModel)

DEFAULT_FIXTURES_DIR = Path("fixtures")
DEFAULT_PROMPTS_DIR = Path("prompts")
DEFAULT_MAX_MODEL_CALLS = 32
DEFAULT_LLM_BASE_URL = "https://api.groq.com/openai/v1"
MIN_P = 0.5
MAX_P = 0.99


class LLMError(RuntimeError):
    """Raised when model output cannot be produced or validated."""


class CallLimitExceeded(LLMError):
    """Raised when a run exceeds its configured maximum number of model calls."""


class HatFacts(BaseModel):
    """Short factual observations produced by the White hat before accepting a task."""

    model_config = ConfigDict(extra="forbid")

    facts: list[str]


class HatRisks(BaseModel):
    """Key failure risks produced by the Black hat before accepting a task."""

    model_config = ConfigDict(extra="forbid")

    risks: list[str]


class HatConfidence(BaseModel):
    """Calibrated pass probability produced by the Blue hat before accepting a task."""

    model_config = ConfigDict(extra="forbid")

    p: float


class Bid(BaseModel):
    """Signed Contract Net bid returned by an eligible agent in response to a task offer."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["accept", "decline"]
    p: float
    reason: str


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
    """Return the active HATTRICK_MODE ('mock' by default), loading .env if present."""
    load_dotenv(override=False)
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


def resolve_bid_fixture(
    agent_id: str,
    capability: str,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
) -> str:
    """Resolve mock bid fixture: per-agent override, then per-capability, then role fallback."""
    role_fallback = {
        "extract_facts": "bid_white.json",
        "plan": "bid_green.json",
        "review": "bid_black.json",
    }.get(capability, "bid_white.json")
    for candidate in (f"bid_{agent_id}.json", f"bid_{capability}.json", role_fallback):
        if (fixtures_dir / candidate).exists():
            return candidate
    return role_fallback


def run_bid_prompt(
    agent_id: str,
    capability: str,
    task_description: str,
    *,
    system_prompt: str | None = None,
    recent_failures: list[str] | None = None,
    mode: str | None = None,
    prompts_dir: Path = DEFAULT_PROMPTS_DIR,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
    budget: CallBudget | None = None,
    model: Any | None = None,
) -> Bid:
    """Run one short prompt to solicit a Contract Net bid (decision, p, one-line reason).

    In mock mode, resolves fixtures per capability with optional per-agent overrides.
    """
    active_mode = get_mode() if mode is None else mode.strip().lower()
    bid_budget = budget if active_mode == "live" else None
    role = "white" if capability == "extract_facts" else "green" if capability == "plan" else "black"
    sys_text = system_prompt.strip() if system_prompt else load_prompt(role, prompts_dir)
    failures_block = ""
    if recent_failures:
        joined = "\n".join(f"- {item}" for item in recent_failures[-3:])
        failures_block = f"\nPast checker failures (last 3):\n{joined}\n"
    messages = [
        {"role": "system", "content": sys_text},
        {
            "role": "user",
            "content": (
                f"Agent {agent_id} received a task offer for capability '{capability}'.\n"
                f"{failures_block}"
                "Return one short Contract Net bid JSON {\"decision\": \"accept\"|\"decline\", "
                "\"p\": <float 0.5-0.99>, \"reason\": \"<one-line reason>\"}.\n\n"
                f"{task_description[:1200]}"
            ),
        },
    ]
    fixture_name = resolve_bid_fixture(agent_id, capability, fixtures_dir)
    out: Bid = generate(
        f"bid:{agent_id}",
        messages,
        schema=Bid,
        fixture_name=fixture_name,
        fixtures_dir=fixtures_dir,
        budget=bid_budget,
        mode=active_mode,
        model=model,
    )
    if not math.isfinite(out.p):
        raise LLMError(f"Non-finite confidence p returned by bid for {agent_id}: {out.p!r}")
    return out.model_copy(update={"p": min(max(float(out.p), MIN_P), MAX_P)})


def build_chat_model(*, temperature: float = 0.0, timeout: float = 60.0) -> ChatOpenAI:
    """Create a ChatOpenAI client pointed at LLM_BASE_URL using env vars."""
    load_dotenv(override=False)
    base_url = os.getenv("LLM_BASE_URL", DEFAULT_LLM_BASE_URL).strip()
    api_key = os.getenv("LLM_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL", "").strip()
    if not api_key:
        raise LLMError("LLM_API_KEY is required when HATTRICK_MODE=live")
    if not model:
        raise LLMError("LLM_MODEL is required when HATTRICK_MODE=live")
    return ChatOpenAI(
        base_url=base_url,
        api_key=api_key,
        model=model,
        temperature=temperature,
        timeout=timeout,
        max_retries=0,
    )


def _strip_code_fence(text: str) -> str:
    stripped = text.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", stripped, flags=re.DOTALL | re.IGNORECASE)
    return match.group(1).strip() if match else stripped


def _extract_structured(result: Any, schema: type[T]) -> T:
    if isinstance(result, schema):
        return result
    if isinstance(result, dict) and result.get("structured_response") is not None:
        return schema.model_validate(result["structured_response"])
    if isinstance(result, dict) and "messages" in result and result["messages"]:
        last = result["messages"][-1]
        content = getattr(last, "content", last)
        if isinstance(content, str):
            return schema.model_validate_json(_strip_code_fence(content))
    if isinstance(result, str):
        return schema.model_validate_json(_strip_code_fence(result))
    return schema.model_validate(result)


def _invoke_live_agent(
    agent: str,
    messages: Sequence[dict[str, Any]],
    schema: type[T],
    *,
    model: Any | None = None,
) -> Any:
    """Invoke a tool-less LangChain agent with ToolStrategy structured JSON output."""
    chat_model = build_chat_model() if model is None else model
    system_parts = [str(m["content"]) for m in messages if m.get("role") == "system"]
    chat_messages = [dict(m) for m in messages if m.get("role") != "system"]
    schema_hint = json.dumps(schema.model_json_schema(), separators=(",", ":"))
    system_prompt = (
        "\n\n".join(system_parts)
        + f"\n\nReturn strictly valid JSON conforming to this schema: {schema_hint}"
    ).strip()
    lc_agent = create_agent(
        model=chat_model,
        tools=[],
        system_prompt=system_prompt,
        response_format=ToolStrategy(schema),
        name=agent,
    )
    return lc_agent.invoke({"messages": chat_messages})


def generate(
    agent: str,
    messages: Sequence[dict[str, Any]],
    *,
    schema: type[T] | None = None,
    fixture_name: str | None = None,
    mock_result: T | None = None,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
    budget: CallBudget | None = None,
    mode: str | None = None,
    model: Any | None = None,
) -> Any:
    """Return a validated output from mock fixtures or live OpenAI-compatible endpoint.

    In live mode, validates JSON output with Pydantic, retries once on error, and raises LLMError
    on repeated failure.
    """
    active_mode = get_mode() if mode is None else mode.strip().lower()

    if active_mode == "mock":
        if budget is not None:
            budget.consume(1)
        if mock_result is not None:
            if schema is None:
                return mock_result
            return schema.model_validate(mock_result)
        if schema is None or fixture_name is None:
            raise LLMError(f"Mock call for {agent!r} requires schema and fixture_name")
        return load_fixture(fixture_name, schema, fixtures_dir)

    if active_mode == "live":
        if schema is None:
            raise LLMError(f"Live call for {agent!r} requires a Pydantic schema")
        attempt_messages = [dict(m) for m in messages]
        last_error: Exception | None = None
        for attempt in range(2):
            if budget is not None:
                budget.consume(1)
            try:
                raw = _invoke_live_agent(agent, attempt_messages, schema, model=model)
                return _extract_structured(raw, schema)
            except CallLimitExceeded:
                raise
            except (ValidationError, ValueError, TypeError, json.JSONDecodeError, Exception) as exc:
                last_error = exc
                if attempt == 0:
                    err_text = str(exc)
                    if "429" in err_text or "rate limit" in err_text.lower():
                        wait_match = re.search(r"try again in\s+([0-9.]+)s", err_text, re.IGNORECASE)
                        wait_s = float(wait_match.group(1)) if wait_match else 6.0
                        time.sleep(min(max(wait_s, 1.0), 12.0))
                    else:
                        attempt_messages.append(
                            {
                                "role": "user",
                                "content": (
                                    f"Your previous output failed JSON/schema validation ({exc}). "
                                    "Retry once and return strictly valid JSON matching the schema."
                                ),
                            }
                        )
        raise LLMError(f"Live call for {agent!r} failed after retry: {last_error}") from last_error

    raise LLMError(f"Unsupported HATTRICK_MODE: {active_mode!r}")


def run_hat_check(
    agent_role: str,
    task_description: str,
    *,
    recent_failures: list[str] | None = None,
    mode: str | None = None,
    prompts_dir: Path = DEFAULT_PROMPTS_DIR,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
    budget: CallBudget | None = None,
    model: Any | None = None,
) -> float:
    """Run the 3-prompt pre-task hat check (White facts -> Black risks -> Blue p).

    Returns p clamped to [0.5, 0.99]. Feeds the agent's last 3 checker-recorded failures
    into the prompts when supplied.
    """
    active_mode = get_mode() if mode is None else mode.strip().lower()
    hat_budget = budget if active_mode == "live" else None
    snippet = task_description[:2000]
    failures_block = ""
    if recent_failures:
        joined = "\n".join(f"- {item}" for item in recent_failures[-3:])
        failures_block = f"\nPast checker failures for this agent (last 3):\n{joined}\n"

    # 1. White hat: factual observations
    white_messages = [
        {"role": "system", "content": load_prompt("white", prompts_dir)},
        {
            "role": "user",
            "content": (
                f"Role about to act: {agent_role}.\n"
                f"{failures_block}"
                "List up to 4 concise factual constraints of this task as JSON {facts: [...]}.\n\n"
                f"{snippet}"
            ),
        },
    ]
    white_out: HatFacts = generate(
        "white_hat",
        white_messages,
        schema=HatFacts,
        mock_result=HatFacts(facts=["Task uses verified facts and deterministic rules R1-R5."]),
        fixtures_dir=fixtures_dir,
        budget=hat_budget,
        mode=active_mode,
        model=model,
    )

    # 2. Black hat: failure risks
    black_messages = [
        {"role": "system", "content": load_prompt("black", prompts_dir)},
        {
            "role": "user",
            "content": (
                f"Role about to act: {agent_role}.\n"
                f"{failures_block}"
                f"Facts: {json.dumps(white_out.facts)}\n"
                "List up to 4 concise risks of failing the deterministic checker as JSON {risks: [...]}."
            ),
        },
    ]
    black_out: HatRisks = generate(
        "black_hat",
        black_messages,
        schema=HatRisks,
        mock_result=HatRisks(risks=["Capacity, power, budget, or schema errors fail the checker."]),
        fixtures_dir=fixtures_dir,
        budget=hat_budget,
        mode=active_mode,
        model=model,
    )

    # 3. Blue hat: probability p of passing
    blue_messages = [
        {"role": "system", "content": load_prompt("blue", prompts_dir)},
        {
            "role": "user",
            "content": (
                f"Role about to act: {agent_role}.\n"
                f"{failures_block}"
                f"White facts: {json.dumps(white_out.facts)}\n"
                f"Black risks: {json.dumps(black_out.risks)}\n"
                "Estimate honest pass probability p in [0.5, 0.99] as JSON {\"p\": <float>}."
            ),
        },
    ]
    blue_out: HatConfidence = generate(
        "blue_hat",
        blue_messages,
        schema=HatConfidence,
        mock_result=HatConfidence(p=0.9),
        fixtures_dir=fixtures_dir,
        budget=hat_budget,
        mode=active_mode,
        model=model,
    )
    if not math.isfinite(blue_out.p):
        raise LLMError(f"Non-finite confidence p returned by blue_hat: {blue_out.p!r}")
    return min(max(float(blue_out.p), MIN_P), MAX_P)
