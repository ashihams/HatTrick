"""Deterministic rule checker for extracted facts, plans, and reviews."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from pydantic import BaseModel, ConfigDict

DEFAULT_TRUTH_PATH = Path("data/truth.json")


class Room(BaseModel):
    """Room constraints extracted from the brief or truth file."""

    model_config = ConfigDict(extra="forbid")

    id: str
    capacity: int
    has_power: bool
    fee: int


class Project(BaseModel):
    """Project requirements extracted from the brief or truth file."""

    model_config = ConfigDict(extra="forbid")

    id: str
    students: int
    needs_power: bool


class Facts(BaseModel):
    """Structured task constraints for the science fair scheduling task."""

    model_config = ConfigDict(extra="forbid")

    rooms: list[Room]
    slots: list[str]
    projects: list[Project]
    budget: int
    max_projects_per_room_slot: int


class Assignment(BaseModel):
    """Placement of one project into a room and time slot."""

    model_config = ConfigDict(extra="forbid")

    project_id: str
    room_id: str
    slot_id: str


class Plan(BaseModel):
    """Candidate schedule covering all science fair projects."""

    model_config = ConfigDict(extra="forbid")

    assignments: list[Assignment]


class Violation(BaseModel):
    """Single rule violation reported by the checker or Black."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    rule: str
    subject: str


def load_truth(path: Path = DEFAULT_TRUTH_PATH) -> Facts:
    """Load the hidden ground-truth facts JSON (called only by the checker)."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    return Facts.model_validate(raw)


def _room_sort_key(room: Room) -> tuple[str, int, bool, int]:
    return (room.id, room.capacity, room.has_power, room.fee)


def _project_sort_key(project: Project) -> tuple[str, int, bool]:
    return (project.id, project.students, project.needs_power)


def check_facts(facts: Facts, truth: Facts) -> bool:
    """Return True if facts exactly equal truth, ignoring list order."""
    return (
        facts.budget == truth.budget
        and facts.max_projects_per_room_slot == truth.max_projects_per_room_slot
        and sorted(facts.slots) == sorted(truth.slots)
        and sorted(facts.rooms, key=_room_sort_key) == sorted(truth.rooms, key=_room_sort_key)
        and sorted(facts.projects, key=_project_sort_key)
        == sorted(truth.projects, key=_project_sort_key)
    )


def check_plan(plan: Plan, truth: Facts) -> list[Violation]:
    """Evaluate rules R1-R5 on plan and return sorted unique violations."""
    rooms = {room.id: room for room in truth.rooms}
    slots = set(truth.slots)
    projects = {project.id: project for project in truth.projects}

    counts: dict[str, int] = {project_id: 0 for project_id in projects}
    students_by_rs: dict[tuple[str, str], int] = defaultdict(int)
    projects_by_rs: dict[tuple[str, str], int] = defaultdict(int)
    used_room_slots: set[tuple[str, str]] = set()
    violations: set[Violation] = set()

    for assignment in plan.assignments:
        pid = assignment.project_id
        rid = assignment.room_id
        sid = assignment.slot_id

        project = projects.get(pid)
        room = rooms.get(rid)
        slot_ok = sid in slots

        if project is None:
            violations.add(Violation(rule="R4", subject=pid))
        else:
            counts[pid] += 1

        if room is None:
            violations.add(Violation(rule="R4", subject=rid))
        if not slot_ok:
            violations.add(Violation(rule="R4", subject=sid))

        if project is not None and room is not None:
            # R2: Powered projects must be in powered rooms.
            if project.needs_power and not room.has_power:
                violations.add(Violation(rule="R2", subject=pid))

        if room is not None and slot_ok:
            key = (rid, sid)
            used_room_slots.add(key)
            projects_by_rs[key] += 1
            if project is not None:
                students_by_rs[key] += project.students

    # R1 & R5 per used room-slot.
    for rid, sid in used_room_slots:
        subject = f"{rid}:{sid}"
        if students_by_rs[(rid, sid)] > rooms[rid].capacity:
            violations.add(Violation(rule="R1", subject=subject))
        if projects_by_rs[(rid, sid)] > truth.max_projects_per_room_slot:
            violations.add(Violation(rule="R5", subject=subject))

    # R3: Total fees of used room-slots must stay within budget.
    total_fee = sum(rooms[rid].fee for rid, _ in used_room_slots)
    if total_fee > truth.budget:
        violations.add(Violation(rule="R3", subject="budget"))

    # R4: Each known project must be assigned exactly once.
    for pid, count in counts.items():
        if count != 1:
            violations.add(Violation(rule="R4", subject=pid))

    return sorted(violations, key=lambda v: (v.rule, v.subject))


def check_review(reported: list[Violation], actual: list[Violation]) -> bool:
    """Return True if Black's reported violation set equals the checker's set."""
    return {(v.rule, v.subject) for v in reported} == {(v.rule, v.subject) for v in actual}

