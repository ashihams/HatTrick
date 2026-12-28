"""Gated, read-only LangChain tools for White, Green, and Black (no truth.json or checker)."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from langchain_core.tools import tool

from hattrick.checker import Facts, Plan
from hattrick.gate import Gate
from hattrick.identity import sign_envelope

MAX_TOOL_CALLS_PER_TURN = 6

WHITE_TOOLS = frozenset({"read_brief_section"})
GREEN_TOOLS = frozenset({"room_load", "total_fees"})
BLACK_TOOLS = frozenset({"room_load", "total_fees", "get_room"})


class ToolError(RuntimeError):
    """Base error for denied or over-limit agent tool calls."""


class ToolDenied(ToolError):
    """Raised when the gate or role allowlist denies a tool call."""


class ToolLimitExceeded(ToolError):
    """Raised when an agent exceeds MAX_TOOL_CALLS_PER_TURN in one turn."""


class ToolGuard:
    """Enforces per-role allowlist, 6-call turn limit, gate check, and audit logging."""

    def __init__(
        self,
        *,
        agent_id: str,
        owner_action: str,
        task_id: str,
        allowed_tools: frozenset[str],
        gate: Gate,
        agent_private_key: str,
        max_calls: int = MAX_TOOL_CALLS_PER_TURN,
    ) -> None:
        self.agent_id = agent_id
        self.owner_action = owner_action
        self.task_id = task_id
        self.allowed_tools = allowed_tools
        self.gate = gate
        self.agent_private_key = agent_private_key
        self.max_calls = max_calls
        self.calls_used = 0

    def invoke(self, tool_name: str, args: dict[str, Any], impl: Callable[[], Any]) -> Any:
        """Gate, count, execute, and log one read-only tool invocation."""
        if tool_name not in self.allowed_tools:
            reason = f"tool {tool_name!r} is not permitted for {self.agent_id}"
            self.gate.event_log.append(
                actor=self.agent_id,
                action=f"tool:{tool_name}",
                decision="deny",
                reason=reason,
                details={"task_id": self.task_id, "tool": tool_name},
            )
            raise ToolDenied(reason)

        if self.calls_used >= self.max_calls:
            reason = f"tool call limit exceeded ({self.calls_used + 1} > {self.max_calls})"
            self.gate.event_log.append(
                actor=self.agent_id,
                action=f"tool:{tool_name}",
                decision="deny",
                reason=reason,
                details={"task_id": self.task_id, "tool": tool_name, "limit": self.max_calls},
            )
            raise ToolLimitExceeded(reason)

        env = sign_envelope(
            self.agent_private_key,
            self.agent_id,
            self.task_id,
            "tool_call",
            {"tool": tool_name, "args": args},
        )
        decision = self.gate.check_before(env, self.owner_action)
        if not decision.allowed:
            reason = f"gate denied tool {tool_name!r}: {decision.reason}"
            self.gate.event_log.append(
                actor=self.agent_id,
                action=f"tool:{tool_name}",
                decision="deny",
                reason=reason,
                details={"task_id": self.task_id, "tool": tool_name},
            )
            raise ToolDenied(reason)

        self.calls_used += 1
        result = impl()
        self.gate.event_log.append(
            actor=self.agent_id,
            action=f"tool:{tool_name}",
            decision="allow",
            reason=f"read-only tool call {self.calls_used}/{self.max_calls}",
            details={"task_id": self.task_id, "tool": tool_name, "call_num": self.calls_used},
        )
        return result


def read_brief_section_impl(brief: str, section: str) -> str:
    """Extract a markdown ## section from the brief text by heading match."""
    parts = re.split(r"(?m)^##\s+", brief)
    target = section.strip().lower()
    headings: list[str] = []
    for chunk in parts[1:]:
        lines = chunk.splitlines()
        heading = lines[0].strip() if lines else ""
        headings.append(heading)
        if target and target in heading.lower():
            return f"## {heading}\n" + "\n".join(lines[1:]).strip()
    return f"Section {section!r} not found. Available sections: {', '.join(headings)}"


def _coerce_plan(plan: Plan | dict[str, Any]) -> Plan:
    return plan if isinstance(plan, Plan) else Plan.model_validate(plan)


def room_load_impl(plan: Plan | dict[str, Any], facts: Facts) -> dict[str, dict[str, int]]:
    """Return students and project counts per room:slot using verified facts only."""
    parsed = _coerce_plan(plan)
    projects = {p.id: p for p in facts.projects}
    rooms = {r.id for r in facts.rooms}
    slots = set(facts.slots)
    loads: dict[str, dict[str, int]] = defaultdict(lambda: {"students": 0, "projects": 0})
    for a in parsed.assignments:
        if a.room_id not in rooms or a.slot_id not in slots:
            continue
        key = f"{a.room_id}:{a.slot_id}"
        loads[key]["projects"] += 1
        proj = projects.get(a.project_id)
        if proj is not None:
            loads[key]["students"] += proj.students
    return dict(sorted(loads.items()))


def total_fees_impl(plan: Plan | dict[str, Any], facts: Facts) -> int:
    """Return total room fee across used room-slots using verified facts only."""
    parsed = _coerce_plan(plan)
    rooms = {r.id: r.fee for r in facts.rooms}
    slots = set(facts.slots)
    used = {
        (a.room_id, a.slot_id)
        for a in parsed.assignments
        if a.room_id in rooms and a.slot_id in slots
    }
    return sum(rooms[rid] for rid, _ in used)


def get_room_impl(room_id: str, facts: Facts) -> dict[str, Any] | None:
    """Return room metadata from White's verified facts (never truth.json)."""
    for room in facts.rooms:
        if room.id == room_id:
            return room.model_dump()
    return None


def make_white_tools(brief: str, guard: ToolGuard) -> list[Any]:
    """Build White's read-only LangChain tool list."""

    @tool("read_brief_section")
    def read_brief_section(section: str) -> str:
        """Read one markdown section (e.g. 'Rooms', 'Time slots', 'Projects') from the brief."""
        return guard.invoke(
            "read_brief_section",
            {"section": section},
            lambda: read_brief_section_impl(brief, section),
        )

    return [read_brief_section]


def make_green_tools(facts: Facts, guard: ToolGuard) -> list[Any]:
    """Build Green's read-only LangChain tool list."""

    @tool("room_load")
    def room_load(plan: dict[str, Any]) -> dict[str, dict[str, int]]:
        """Compute student and project totals per room:slot for a candidate plan."""
        return guard.invoke("room_load", {"plan": "candidate"}, lambda: room_load_impl(plan, facts))

    @tool("total_fees")
    def total_fees(plan: dict[str, Any]) -> int:
        """Compute total room fees of used room-slots for a candidate plan."""
        return guard.invoke("total_fees", {"plan": "candidate"}, lambda: total_fees_impl(plan, facts))

    return [room_load, total_fees]


def make_black_tools(facts: Facts, guard: ToolGuard) -> list[Any]:
    """Build Black's read-only LangChain tool list over White's verified facts."""

    @tool("room_load")
    def room_load(plan: dict[str, Any]) -> dict[str, dict[str, int]]:
        """Compute student and project totals per room:slot for a candidate plan."""
        return guard.invoke("room_load", {"plan": "candidate"}, lambda: room_load_impl(plan, facts))

    @tool("total_fees")
    def total_fees(plan: dict[str, Any]) -> int:
        """Compute total room fees of used room-slots for a candidate plan."""
        return guard.invoke("total_fees", {"plan": "candidate"}, lambda: total_fees_impl(plan, facts))

    @tool("get_room")
    def get_room(room_id: str) -> dict[str, Any] | None:
        """Look up capacity, power, and fee of one room from White's verified facts."""
        return guard.invoke("get_room", {"room_id": room_id}, lambda: get_room_impl(room_id, facts))

    return [room_load, total_fees, get_room]

