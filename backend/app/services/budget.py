"""Plan-side minute accounting (pure functions, no writes).

Definitions (ARCHITECTURE.md 3.1): "scheduled" work = non-cancelled `work` blocks only. Class time, flex capacity
and breaks are reported separately and never counted as scheduled work. `ai_application` counts in the
`personal_project` budget group. Nothing here reads effort records: plan numbers and actual numbers stay apart.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .. import timeutil
from ..constants import BUDGET_GROUP_OF, BUDGET_GROUPS

KIND_KEYS = {
    "work": "work_minutes",
    "class": "class_minutes",
    "flex": "flex_minutes",
    "break": "break_minutes",
}


def block_minutes(block: Mapping[str, Any]) -> int:
    return timeutil.minutes_of_day(block["end_time"]) - timeutil.minutes_of_day(block["start_time"])


def group_of(category: str | None) -> str | None:
    return BUDGET_GROUP_OF(category) if category else None


def empty_groups() -> dict[str, int]:
    return {group: 0 for group in BUDGET_GROUPS}


def work_minutes_by_group(blocks: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """Scheduled work minutes per budget group. Every group is present (0 when unused)."""
    totals = empty_groups()
    for block in blocks:
        if block["kind"] != "work" or block.get("status") == "cancelled":
            continue
        group = group_of(block.get("category"))
        if group is not None:
            totals[group] = totals.get(group, 0) + block_minutes(block)
    return totals


def kind_totals(blocks: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """{'work_minutes','class_minutes','flex_minutes','break_minutes'} over non-cancelled blocks."""
    totals = {key: 0 for key in KIND_KEYS.values()}
    for block in blocks:
        if block.get("status") == "cancelled":
            continue
        key = KIND_KEYS.get(block["kind"])
        if key:
            totals[key] += block_minutes(block)
    return totals


def load_of(blocks: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """{'total_minutes', 'by_group'}: the scheduled work load of a set of blocks."""
    by_group = work_minutes_by_group(blocks)
    return {"total_minutes": sum(by_group.values()), "by_group": by_group}


def targets_of(budget: Mapping[str, int] | None) -> dict[str, int]:
    """Weekly target minutes for every budget group (0 when the template does not budget it)."""
    budget = budget or {}
    return {group: int(budget.get(group, 0)) for group in BUDGET_GROUPS}


def compare_to_budget(
    scheduled: Mapping[str, int], budget: Mapping[str, int] | None
) -> dict[str, dict[str, int]]:
    """{group: {'scheduled_minutes', 'target_minutes'}} for every group."""
    targets = targets_of(budget)
    return {
        group: {"scheduled_minutes": int(scheduled.get(group, 0)), "target_minutes": targets[group]}
        for group in BUDGET_GROUPS
    }


def template_weekly_report(
    template_blocks: Iterable[Mapping[str, Any]], budget: Mapping[str, int] | None
) -> dict[str, Any]:
    """One week of a template set: totals by kind and per-group scheduled minutes against the budget.

    `matches_budget` is True when every group's scheduled minutes equal its target, i.e. the template is
    internally consistent (the seeded default is: 2100 minutes, per group equal to the budget).
    """
    blocks = list(template_blocks)
    scheduled = work_minutes_by_group(blocks)
    groups = compare_to_budget(scheduled, budget)
    totals = kind_totals(blocks)
    return {
        **totals,
        "by_group": groups,
        "target_total_minutes": sum(g["target_minutes"] for g in groups.values()),
        "matches_budget": all(g["scheduled_minutes"] == g["target_minutes"] for g in groups.values()),
    }
