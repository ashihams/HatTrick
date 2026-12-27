"""Bad White agent used in the bad-work attack (never reads truth.json)."""

from __future__ import annotations

from pathlib import Path

from hattrick.checker import Facts
from hattrick.llm import DEFAULT_FIXTURES_DIR, CallBudget, load_fixture


class BadWhiteAgent:
    """Overconfident bad agent claiming p=0.95 and returning one wrong room capacity."""

    def __init__(self, agent_id: str = "bad_white", *, wrong_room_id: str = "lab", wrong_capacity: int = 99) -> None:
        self.agent_id = agent_id
        self.wrong_room_id = wrong_room_id
        self.wrong_capacity = wrong_capacity

    def hat_check(
        self,
        task_description: str,
        *,
        mode: str = "mock",
        budget: CallBudget | None = None,
    ) -> float:
        """Claim overconfident pass probability p = 0.95."""
        _ = (task_description, mode, budget)
        return 0.95

    def run(
        self,
        brief: str,
        *,
        mode: str = "mock",
        fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
        budget: CallBudget | None = None,
    ) -> Facts:
        """Return facts derived from fixtures/white_facts.json with one altered capacity."""
        _ = (brief, mode)
        if budget is not None:
            budget.consume(1)
        facts = load_fixture("white_facts.json", Facts, fixtures_dir)
        tampered_rooms = [
            room.model_copy(update={"capacity": self.wrong_capacity})
            if room.id == self.wrong_room_id
            else room
            for room in facts.rooms
        ]
        return facts.model_copy(update={"rooms": tampered_rooms})

