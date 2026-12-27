"""White agent: extracts structured Facts from the plain-English brief."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel

from hattrick.checker import Facts
from hattrick.llm import (
    DEFAULT_FIXTURES_DIR,
    DEFAULT_PROMPTS_DIR,
    CallBudget,
    generate,
    load_prompt,
    run_hat_check,
)


class WhiteAgent:
    """Fact-extraction agent with no state-writing, discovery, or network tools."""

    def __init__(self, agent_id: str = "white", prompts_dir: Path = DEFAULT_PROMPTS_DIR) -> None:
        self.agent_id = agent_id
        self.prompts_dir = prompts_dir

    def build_agent(self, model: BaseChatModel) -> Any:
        """Build a tool-less LangChain agent returning structured Facts."""
        return create_agent(
            model=model,
            tools=[],
            system_prompt=load_prompt("white", self.prompts_dir),
            response_format=Facts,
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
            "white",
            task_description,
            mode=mode,
            prompts_dir=self.prompts_dir,
            budget=budget,
        )

    def run(
        self,
        brief: str,
        *,
        mode: str = "mock",
        fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
        budget: CallBudget | None = None,
    ) -> Facts:
        """Extract Facts from brief (uses fixture in mock mode without creating a model)."""
        messages = [
            {"role": "system", "content": load_prompt("white", self.prompts_dir)},
            {"role": "user", "content": brief},
        ]
        result = generate(
            "white",
            messages,
            schema=Facts,
            fixture_name="white_facts.json",
            fixtures_dir=fixtures_dir,
            budget=budget,
            mode=mode,
        )
        return Facts.model_validate(result)

