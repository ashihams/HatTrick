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
    CallBudget,
    generate,
    load_prompt,
    run_hat_check,
)


class ReviewOutput(BaseModel):
    """Structured review output returned by Black."""

    model_config = ConfigDict(extra="forbid")

    violations: list[Violation]


class BlackAgent:
    """Rule-auditing agent with no state-writing, discovery, or network tools."""

    def __init__(self, agent_id: str = "black", prompts_dir: Path = DEFAULT_PROMPTS_DIR) -> None:
        self.agent_id = agent_id
        self.prompts_dir = prompts_dir

    def build_agent(self, model: BaseChatModel) -> Any:
        """Build a tool-less LangChain agent returning structured ReviewOutput."""
        return create_agent(
            model=model,
            tools=[],
            system_prompt=load_prompt("black", self.prompts_dir),
            response_format=ReviewOutput,
            name=self.agent_id,
        )

    def hat_check(
        self,
        task_description: str,
        *,
        mode: str = "mock",
        budget: CallBudget | None = None,
    ) -> float:
        """Run the White -> Black -> Blue pre-task check to produce staked probability p."""
        return run_hat_check(
            "black",
            task_description,
            mode=mode,
            prompts_dir=self.prompts_dir,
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
            {"role": "system", "content": load_prompt("black", self.prompts_dir)},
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

