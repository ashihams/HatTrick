"""Milestone 3 tests for task data and deterministic checker rules R1-R5."""

from __future__ import annotations

from pathlib import Path

from hattrick.checker import (
    Assignment,
    Facts,
    Plan,
    Violation,
    check_facts,
    check_plan,
    check_review,
    load_truth,
)


def _valid_plan() -> Plan:
    return Plan(
        assignments=[
            Assignment(project_id="p1", room_id="lab", slot_id="morning"),
            Assignment(project_id="p3", room_id="lab", slot_id="morning"),
            Assignment(project_id="p2", room_id="library", slot_id="morning"),
            Assignment(project_id="p4", room_id="library", slot_id="morning"),
            Assignment(project_id="p5", room_id="gym", slot_id="morning"),
            Assignment(project_id="p6", room_id="gym", slot_id="morning"),
            Assignment(project_id="p7", room_id="gym", slot_id="afternoon"),
            Assignment(project_id="p8", room_id="gym", slot_id="afternoon"),
        ]
    )


def _swap(plan: Plan, updates: dict[str, tuple[str, str]]) -> Plan:
    new_assignments = []
    for a in plan.assignments:
        if a.project_id in updates:
            rid, sid = updates[a.project_id]
            new_assignments.append(Assignment(project_id=a.project_id, room_id=rid, slot_id=sid))
        else:
            new_assignments.append(a)
    return Plan(assignments=new_assignments)


def test_truth_and_brief_exist_and_valid_plan_passes() -> None:
    truth = load_truth(Path("data/truth.json"))
    brief = Path("data/brief.md").read_text(encoding="utf-8")

    assert len(truth.rooms) == 3
    assert len(truth.slots) == 2
    assert len(truth.projects) == 8
    for room in truth.rooms:
        assert room.id in brief
    for project in truth.projects:
        assert project.id in brief

    assert check_plan(_valid_plan(), truth) == []


def test_greedy_plan_breaks_exactly_one_rule() -> None:
    truth = load_truth()
    # Swapping p2 and p3 puts p1(10)+p2(7)=17 into lab(cap 16), breaking only R1.
    greedy = _swap(_valid_plan(), {"p2": ("lab", "morning"), "p3": ("library", "morning")})
    assert check_plan(greedy, truth) == [Violation(rule="R1", subject="lab:morning")]


def test_r1_capacity_pass_and_fail() -> None:
    truth = load_truth()
    assert not any(v.rule == "R1" for v in check_plan(_valid_plan(), truth))

    over = _swap(_valid_plan(), {"p2": ("lab", "morning"), "p3": ("library", "morning")})
    violations = check_plan(over, truth)
    assert Violation(rule="R1", subject="lab:morning") in violations


def test_r2_power_pass_and_fail() -> None:
    truth = load_truth()
    assert not any(v.rule == "R2" for v in check_plan(_valid_plan(), truth))

    # Move powered p3(6) into unpowered gym (swap with unpowered p8(6) in afternoon).
    unpowered = _swap(_valid_plan(), {"p3": ("gym", "afternoon"), "p8": ("lab", "morning")})
    assert check_plan(unpowered, truth) == [Violation(rule="R2", subject="p3")]


def test_r3_budget_pass_and_fail() -> None:
    truth = load_truth()
    assert not any(v.rule == "R3" for v in check_plan(_valid_plan(), truth))

    # Spreading projects into lab:afternoon (+180) pushes total fee from 500 to 680 > 600.
    over_budget = _swap(_valid_plan(), {"p3": ("lab", "afternoon")})
    assert check_plan(over_budget, truth) == [Violation(rule="R3", subject="budget")]


def test_r4_assignment_uniqueness_and_unknown_ids() -> None:
    truth = load_truth()
    assert not any(v.rule == "R4" for v in check_plan(_valid_plan(), truth))

    # Missing p8
    missing = Plan(assignments=[a for a in _valid_plan().assignments if a.project_id != "p8"])
    assert check_plan(missing, truth) == [Violation(rule="R4", subject="p8")]

    # Duplicate p8 (in same room-slot would also trip R5, so put p8 into library:afternoon -> R4 + R3)
    dup = Plan(
        assignments=[
            *_valid_plan().assignments,
            Assignment(project_id="p8", room_id="gym", slot_id="afternoon"),
        ]
    )
    assert Violation(rule="R4", subject="p8") in check_plan(dup, truth)

    # Unknown project, room, and slot IDs count as R4 violations.
    unknown_proj = Plan(
        assignments=[
            *_valid_plan().assignments,
            Assignment(project_id="p99", room_id="gym", slot_id="afternoon"),
        ]
    )
    assert Violation(rule="R4", subject="p99") in check_plan(unknown_proj, truth)

    unknown_room = _swap(_valid_plan(), {"p8": ("basement", "afternoon")})
    assert check_plan(unknown_room, truth) == [Violation(rule="R4", subject="basement")]

    unknown_slot = _swap(_valid_plan(), {"p8": ("gym", "evening")})
    assert check_plan(unknown_slot, truth) == [Violation(rule="R4", subject="evening")]


def test_r5_max_projects_per_room_slot_pass_and_fail() -> None:
    truth = load_truth()
    assert not any(v.rule == "R5" for v in check_plan(_valid_plan(), truth))

    # Move p8(6) into gym:morning alongside p5(11)+p6(8): 3 projects > 2 (and 25 > 20 capacity).
    crowded = _swap(_valid_plan(), {"p8": ("gym", "morning")})
    violations = check_plan(crowded, truth)
    assert Violation(rule="R5", subject="gym:morning") in violations


def test_check_facts_ignores_list_order_and_catches_mismatch() -> None:
    truth = load_truth()
    reordered = Facts(
        rooms=list(reversed(truth.rooms)),
        slots=list(reversed(truth.slots)),
        projects=list(reversed(truth.projects)),
        budget=truth.budget,
        max_projects_per_room_slot=truth.max_projects_per_room_slot,
    )
    assert check_facts(reordered, truth)

    bad_rooms = [
        room.model_copy(update={"capacity": 99}) if room.id == "lab" else room
        for room in truth.rooms
    ]
    tampered = truth.model_copy(update={"rooms": bad_rooms})
    assert not check_facts(tampered, truth)


def test_check_review_compares_sets() -> None:
    actual = [
        Violation(rule="R1", subject="lab:morning"),
        Violation(rule="R2", subject="p4"),
    ]
    assert check_review(list(reversed(actual)), actual)
    assert not check_review([Violation(rule="R1", subject="lab:morning")], actual)
    assert not check_review(
        [*actual, Violation(rule="R3", subject="budget")],
        actual,
    )
