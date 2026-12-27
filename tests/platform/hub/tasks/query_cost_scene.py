"""A large workgroup for the cost tests of the query language (ADR-906 section 6; work package WM-10): tens of
thousands of tasks written straight into the tables - the API writes one task per request -, spread over every
status, urgency, state, situation, many topics and people, and one task with as many links as a task may hold."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent_hub.attention.derive import CLOSED, DONE, SITUATIONS
from agent_hub.tasks import links
from agent_hub.tasks.links import KINDS
from tests.platform.hub.tasks.support import Desk

TASKS = 40_000
LINKS = links.LIST_MAX - 1
"""The links of the hub task: one below the bound, the most a task holds."""
TOPICS = 40
PEOPLE = 25
FIRST_NUMBER = 1000
"""The seeded tasks have the numbers after this one; the first of them is the task with the links."""
OTHER = "other_reason"
SITUATION_ROWS = [(category, OTHER if reasons is None else reasons[0]) for category, reasons in SITUATIONS.values()]
"""One attention record per situation: its category and one of its reasons. Five tasks in a row share a situation: every
fifth task is closed, so by the number alone a list of ten situations would leave two without an open task."""


def task_id(index: int) -> str:
    return f"0193b000-0000-7000-8000-{index:012x}"


def topic_id(index: int) -> str:
    return f"0193b001-0000-7000-8000-{index:012x}"


def person_id(index: int) -> str:
    return f"0193b002-0000-7000-8000-{index:012x}"


@dataclass(frozen=True)
class Large:
    """The seeded workgroup: the number and the ID of the task with the links."""

    hub_number: int
    hub_task: str
    tasks: int


def seed(desk: Desk, source: str, tasks: int = TASKS) -> Large:
    """Clone the task `source` (created through the API) `tasks` times, with attention records and links."""
    topics = [topic_id(index) for index in range(TOPICS)]
    people = [person_id(index) for index in range(PEOPLE)]
    desk.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, state_reason, created_at, state_at,"
        " last_activity_at, closed_at, number, status, urgency, assignee_id, topic_id, model_consent)"
        " SELECT ('0193b000-0000-7000-8000-' || lpad(to_hex(g), 12, '0'))::uuid, s.org_id, s.wg_id,"
        " CASE WHEN g %% 7 = 0 THEN (%s::uuid[])[1 + g %% %s] ELSE s.owner_id END,"
        " CASE WHEN g %% 5 = 0 THEN 'closed' ELSE s.state END, s.state_reason,"
        " s.created_at + g * interval '1 minute', s.state_at, s.last_activity_at + (g %% 1000) * interval '1 hour',"
        " CASE WHEN g %% 5 = 0 THEN s.created_at + g * interval '2 minutes' END, %s + g,"
        " CASE WHEN g %% 5 = 0 THEN 'completed' WHEN g %% 2 = 0 THEN 'todo' ELSE 'inProgress' END,"
        " (ARRAY['low', 'normal', 'high', 'urgent'])[1 + g %% 4],"
        " CASE WHEN g %% 3 = 0 THEN NULL ELSE (%s::uuid[])[1 + g %% %s] END,"
        " CASE WHEN g %% 4 = 0 THEN NULL ELSE (%s::uuid[])[1 + g %% %s] END, s.model_consent"
        " FROM hub.task s, generate_series(1, %s) g WHERE s.id = %s",
        people,
        PEOPLE,
        FIRST_NUMBER,
        people,
        PEOPLE,
        topics,
        TOPICS,
        tasks,
        source,
    )
    categories = [category for category, _reason in SITUATION_ROWS]
    reasons = [reason for _category, reason in SITUATION_ROWS]
    desk.execute(
        "INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq,"
        " subagents_total, subagents_active, updated_at)"
        " SELECT t.id, t.org_id, t.wg_id, t.owner_id,"
        " CASE WHEN t.state = 'closed' THEN %s ELSE (%s::text[])[1 + (t.number / 5) %% %s] END,"
        " CASE WHEN t.state = 'closed' THEN %s ELSE (%s::text[])[1 + (t.number / 5) %% %s] END,"
        " t.created_at, 1, 0, 0, t.created_at FROM hub.task t WHERE t.number > %s AND t.number %% 11 <> 0"
        " ON CONFLICT (task_id) DO NOTHING",
        DONE,
        categories,
        len(categories),
        CLOSED,
        reasons,
        len(reasons),
        FIRST_NUMBER,
    )
    desk.execute(
        "INSERT INTO hub.task_link (id, org_id, from_task_id, to_task_id, kind, created_by, created_at)"
        " SELECT ('0193b003-0000-7000-8000-' || lpad(to_hex(g), 12, '0'))::uuid, s.org_id, %s,"
        " ('0193b000-0000-7000-8000-' || lpad(to_hex(g + 1), 12, '0'))::uuid, (%s::text[])[1 + g %% %s],"
        " s.owner_id, s.created_at FROM hub.task s, generate_series(1, %s) g WHERE s.id = %s",
        task_id(1),
        list(KINDS),
        len(KINDS),
        LINKS,
        source,
    )
    return Large(FIRST_NUMBER + 1, task_id(1), tasks)


def values_of(kind: str, count: int) -> list[Any]:
    """`count` values of a field's kind that exist in the seeded workgroup where the kind has such values."""
    if kind == "task":
        return [{"number": FIRST_NUMBER + 1 + index} for index in range(count)]
    if kind == "number":
        return [FIRST_NUMBER + 1 + index for index in range(count)]
    if kind == "user":
        return [person_id(index) for index in range(count)]
    return [topic_id(index) for index in range(count)]
