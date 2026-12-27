"""Green agent: proposes and revises science fair room Plans from verified Facts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel

from hattrick.checker import Facts, Plan, Violation
from hattrick.llm import (
    DEFAULT_FIXTURES_DIR,
    DEFAULT_PROMPTS_DIR,
    CallBudget,
    generate,
    load_prompt,
    run_hat_check,
)


class GreenAgent:
    """Planning agent with no state-writing, discovery, or network tools."""

    def __init__(self, agent_id: str = "green", prompts_dir: Path = DEFAULT_PROMPTS_DIR) -> None:
        self.agent_id = agent_id
        self.prompts_dir = prompts_dir

    def build_agent(self, model: BaseChatModel) -> Any:
        """Build a tool-less LangChain agent returning a structured Plan."""
        return create_agent(
            model=model,
            tools=[],
            system_prompt=load_prompt("green", self.prompts_dir),
            response_format=Plan,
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
            "green",
            task_description,
            mode=mode,
            prompts_dir=self.prompts_dir,
            budget=budget,
        )

    def run(
        self,
        facts: Facts,
        violations: list[Violation],
        round_num: int,
        *,
        mode: str = "mock",
        fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
        budget: CallBudget | None = None,
    ) -> Plan:
        """Create or revise a Plan (mock round 1 breaks R1; round 2+ is valid)."""
        fixture_name = "green_plan_r1.json" if round_num <= 1 else "green_plan_r2.json"
        payload = {
            "round": round_num,
            "facts": facts.model_dump(),
            "previous_violations": [v.model_dump() for v in violations],
        }
        messages = [
            {"role": "system", "content": load_prompt("green", self.prompts_dir)},
            {"role": "user", "content": json.dumps(payload)},
        ]
        result = generate(
            "green",
            messages,
            schema=Plan,
            fixture_name=fixture_name,
            fixtures_dir=fixtures_dir,
            budget=budget,
            mode=mode,
        )
        return Plan.model_validate(result)

