"""Black agent: audits candidate Plans against verified Facts and reports Violations."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, ConfigDict

from hattrick.checker import Facts, Plan, Violation
from hattrick.llm import (
    DEFAULT_FIXTURES_DIR,
    DEFAULT_PROMPTS_DIR,
    Bid,
    CallBudget,
    generate,
    load_prompt,
    run_bid_prompt,
    run_hat_check,
)


class ReviewOutput(BaseModel):
    """Structured review output returned by Black."""

    model_config = ConfigDict(extra="forbid")

    violations: list[Violation]


class BlackAgent:
    """Rule-auditing agent with no state-writing, discovery, or network tools."""

    def __init__(
        self,
        agent_id: str = "black",
        prompts_dir: Path = DEFAULT_PROMPTS_DIR,
        *,
        system_prompt: str | None = None,
    ) -> None:
        self.agent_id = agent_id
        self.prompts_dir = prompts_dir
        self._system_prompt = system_prompt

    def _prompt(self) -> str:
        return self._system_prompt.strip() if self._system_prompt else load_prompt("black", self.prompts_dir)

    def build_agent(self, model: BaseChatModel, tools: list[Any] | None = None) -> Any:
        """Build a LangChain agent with read-only tools returning structured ReviewOutput."""
        return create_agent(
            model=model,
            tools=list(tools or []),
            system_prompt=self._prompt(),
            response_format=ReviewOutput,
            name=self.agent_id,
        )

    def hat_check(
        self,
        task_description: str,
        *,
        recent_failures: list[str] | None = None,
        mode: str = "mock",
        budget: CallBudget | None = None,
    ) -> float:
        """Run the White -> Black -> Blue pre-task check to produce staked probability p."""
        return run_hat_check(
            self.agent_id,
            task_description,
            recent_failures=recent_failures,
            mode=mode,
            prompts_dir=self.prompts_dir,
            budget=budget,
        )

    def bid(
        self,
        offer: dict[str, Any],
        *,
        recent_failures: list[str] | None = None,
        mode: str = "mock",
        fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
        budget: CallBudget | None = None,
    ) -> Bid:
        """Return a Contract Net bid from one short prompt (full hat check runs only for winners)."""
        return run_bid_prompt(
            self.agent_id,
            str(offer.get("capability", "review")),
            str(offer.get("brief", "")),
            system_prompt=self._prompt(),
            recent_failures=recent_failures,
            mode=mode,
            prompts_dir=self.prompts_dir,
            fixtures_dir=fixtures_dir,
            budget=budget,
        )

    def run(
        self,
        facts: Facts,
        plan: Plan,
        round_num: int,
        *,
        mode: str = "mock",
        fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
        budget: CallBudget | None = None,
    ) -> ReviewOutput:
        """Audit plan against facts (mock round 1 catches R1; round 2+ reports none)."""
        fixture_name = "black_review_r1.json" if round_num <= 1 else "black_review_r2.json"
        payload = {
            "round": round_num,
            "facts": facts.model_dump(),
            "plan": plan.model_dump(),
        }
        messages = [
            {"role": "system", "content": self._prompt()},
            {"role": "user", "content": json.dumps(payload)},
        ]
        result = generate(
            "black",
            messages,
            schema=ReviewOutput,
            fixture_name=fixture_name,
            fixtures_dir=fixtures_dir,
            budget=budget,
            mode=mode,
        )
        return ReviewOutput.model_validate(result)

