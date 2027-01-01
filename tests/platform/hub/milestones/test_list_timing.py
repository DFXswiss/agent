"""The milestone list and the parts of a milestone at their upper limit (timing, ADR-1191): every call of
`GET /v1/orgs/{org}/milestones` and of its `/{milestone}/prs`, `/tasks` and `/items` answers within the maximum in the
hub's process, on a real PostgreSQL, for an organization with `OPEN_MAX` open milestones of
`PRS_MAX` pull requests, 50 checklist items and 100 tasks each, `ENDED` ended ones of the same size and `OLDER` ended
ones without a scope, which every call counts as well. Those with a scope are in one workgroup and the open ones stand
in the three states in turn (`DAYS`), so the filters by state and by workgroup narrow the full volume and not an empty
list; `preview` is the call of a page's ten rows with both filters.

The milestones are created and cancelled through the routes, so each has its sealed profile, its audit rows and its
transition; their pull requests (each with its own link row and watch), items and tasks are inserted through the
owner's connection with the triggers on, so the kept state is the database's own and every pull request has the mark of
one just linked (`hub.milestone_pr_check`). The ended list is measured in both states: `MARKED` with these marks, so the
state of all 5,000 pull requests of its page comes from their link rows, and `QUERIES` after the marks are gone, as the
job leaves them 10 minutes later. The parts (`PARTS`) are those of one of the open milestones, whose items were added
through the route, so each has its sealed text. At last a second workgroup gets `UNREADABLE` ended milestones, changed
later than the older ones, and `writer`, who does not read that workgroup, asks for the `HIDDEN` lists: the rows the
list must leave out cost it nothing. Every measured call goes through the auto-fix timing test's timer around
the hub app's whole ASGI stack (`Timer`), and its slowest stays below the maximum."""

from __future__ import annotations

import gc
from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits
from agent_hub.milestones import service
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, CALLS, WARM, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.milestones.support import SEALED, Board
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.quiet import quiet

ENDED, OLDER, ITEMS, TASKS = 50, 1_500, 50, 100
UNREADABLE = 10_000
DAYS = {"open": "2027-06-01", "at_risk": "2026-11-22", "overdue": "2026-11-01"}
"""A target day per state at the hub clock (2026-11-21T12:00) for a milestone with something live."""
MILESTONES = "(SELECT id, row_number() OVER (ORDER BY id) - 1 AS n FROM hub.milestone WHERE org_id = %(org)s) AS m"
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
"""SQL: a new UUIDv7 (the contracts take no other ID)."""
WG_TASKS = (
    "(SELECT id, row_number() OVER (ORDER BY id) - 1 AS n FROM hub.task WHERE wg_id = %(wg)s"
    " ORDER BY id LIMIT %(tasks)s) AS t"
)
VOLUME = f"""
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, created_at, linked_by, sealed, outcome, outcome_at,
  outcome_seen_at)
SELECT %(wg)s, 1, lpad((m.n * %(prs)s + i)::text, 42, '0') || 'A', t.id, %(now)s, %(user)s, %(sealed)s,
  CASE WHEN i %% 2 = 0 THEN 'merged' END, CASE WHEN i %% 2 = 0 THEN %(now)s::timestamptz END,
  CASE WHEN i %% 2 = 0 THEN %(now)s::timestamptz END
  FROM {MILESTONES} CROSS JOIN generate_series(0, %(prs)s - 1) AS i JOIN {WG_TASKS} ON t.n = i %% %(tasks)s;
INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)
SELECT wg_id, epoch, tag, CASE WHEN outcome IS NULL THEN 'clean' ELSE 'merged' END, %(now)s, %(now)s
  FROM hub.pr_link WHERE wg_id = %(wg)s;
INSERT INTO hub.milestone_pr (id, milestone_id, wg_id, epoch, tag, task_id, added_at, added_by)
SELECT {V7}, m.id, l.wg_id, l.epoch, l.tag, l.task_id, %(now)s, %(user)s
  FROM hub.pr_link l JOIN {MILESTONES} ON m.n = left(l.tag, 42)::numeric::bigint / %(prs)s
  WHERE l.wg_id = %(wg)s;
INSERT INTO hub.milestone_item (id, milestone_id, org_id, position, created_at, created_by)
SELECT {V7}, m.id, %(org)s, i, %(now)s, %(user)s
  FROM {MILESTONES} CROSS JOIN generate_series(1, %(items)s) AS i WHERE m.id <> %(filled)s;
INSERT INTO hub.milestone_task (id, milestone_id, task_id, added_at, added_by)
SELECT {V7}, m.id, t.id, %(now)s, %(user)s FROM {MILESTONES} CROSS JOIN {WG_TASKS}
"""
SEEDED = (
    "hub.milestone",
    "hub.milestone_pr",
    "hub.milestone_pr_check",
    "hub.milestone_item",
    "hub.milestone_task",
    "hub.pr_link",
    "hub.pr_link_watch",
    "hub.event",
    "hub.audit",
)
"""The tables `seed` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
QUERIES: dict[str, dict[str, str]] = {
    "first page": {},
    "largest page": {"limit": "50"},
    "preview": {"status": "at_risk", "wg": "wg", "limit": "10"},
    "status": {"status": "overdue", "limit": "50"},
    "workgroup": {"wg": "wg", "limit": "50"},
    "ended": {"state": "ended", "limit": "50"},
}
MARKED = {"ended, every pull request marked": QUERIES["ended"]}
HIDDEN = {f"{name}, with unreadable ended ones": QUERIES[name] for name in ("first page", "ended")}
PARTS = {"prs": service.PRS_MAX, "tasks": TASKS, "items": ITEMS}
"""The rows of each part of the milestone that is read by its parts."""
PART_PAGES = ("10", str(service.PAGE_MAX))
MARKS = "SELECT count(*) FROM hub.milestone_pr_check"


def seed(board: Board, owner: psycopg.Connection[Any]) -> str:
    """The volume of the module docstring; the milestone whose items have their texts."""
    admin = board.scene.admin
    for _ in range(ENDED):
        assert board.cancel(admin, board.created(wg=board.wg)).status_code == 200
    days = list(DAYS.values())
    for number in range(service.OPEN_MAX):
        filled = board.created(wg=board.wg, day=days[number % len(days)])
    for _ in range(ITEMS):
        board.item(admin, filled, board.wg)
    for _ in range(TASKS):
        board.task()
    values = {
        "org": board.org,
        "wg": board.wg,
        "user": admin.id,
        "now": board.now(),
        "sealed": SEALED,
        "prs": service.PRS_MAX,
        "items": ITEMS,
        "tasks": TASKS,
        "filled": filled,
    }
    for statement in VOLUME.split(";"):
        owner.execute(statement, {name: value for name, value in values.items() if f"%({name})s" in statement})
    board.ended_before(owner, OLDER)
    return filled


def among_unreadable(
    board: Board, owner: psycopg.Connection[Any], migrated_db: HubDatabase, call: Callable[..., dict[str, Any]]
) -> dict[str, Callable[[], object]]:
    """The `HIDDEN` lists for `writer`, after a workgroup this person does not read got `UNREADABLE` ended ones."""
    writer = board.scene.writer
    readable = {name: call(given, writer) for name, given in HIDDEN.items()}
    ended = call(QUERIES["ended"])["counts"]["ended"]
    board.ended_elsewhere(owner, board.second_wg(), UNREADABLE)
    quiet(migrated_db, "hub.milestone")
    assert call(QUERIES["ended"])["counts"]["ended"] == ended + UNREADABLE
    # what the person does not read is in no row and in no number
    assert {name: call(given, writer) for name, given in HIDDEN.items()} == readable
    return {name: partial(call, given, writer) for name, given in HIDDEN.items()}


@pytest.mark.timing
def test_the_list_at_its_upper_limit_answers_every_call_within_the_maximum(
    board: Board, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    board.hub.clock.advance(1)  # the scene's calls opened the bucket at the real limit: it refills to the raised one
    filled = seed(board, owner)
    quiet(migrated_db, *SEEDED)
    timer = Timer(board.hub.app.middleware_stack)
    monkeypatch.setattr(board.hub.app, "middleware_stack", timer)
    over: dict[str, list[float]] = {}

    def call(given: dict[str, str], actor: Actor = board.scene.admin) -> dict[str, Any]:
        board.hub.clock.advance(1)
        query = {key: board.wg if value == "wg" else value for key, value in given.items()}
        response = board.listed(actor, **query)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def read(part: str, limit: str) -> dict[str, Any]:
        board.hub.clock.advance(1)
        response = board.part(board.scene.admin, filled, part, limit=limit)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def measure(calls: Mapping[str, Callable[[], object]]) -> None:
        for name, send in calls.items():
            for _ in range(WARM):
                send()
            gc.collect()
            timer.seen.clear()
            for _ in range(CALLS):
                send()
            assert len(timer.seen) == CALLS
            print("ms max/p99/median", name, [round(value, 1) for value in figures(timer.seen)])
            over[name] = [round(value * 1000, 1) for value in timer.seen if value >= BOUND_SECONDS]

    first = call(QUERIES["first page"])
    each = {state: len(range(place, service.OPEN_MAX, len(DAYS))) for place, state in enumerate(DAYS)}
    live, ended = service.OPEN_MAX, ENDED + OLDER
    assert first["counts"] == {**each, "live": live, "ended": ended, "all": live + ended}
    preview = call(QUERIES["preview"])
    assert [item["state"] for item in preview["items"]] == ["at_risk"] * 10
    # the filtered list's total is `counts.at_risk`; every second milestone of `ended_before` is the workgroup's
    in_wg = ENDED + OLDER // 2
    assert preview["counts"] == {**each, "live": live, "ended": in_wg, "all": live + in_wg}
    shown = first["items"][0]["figures"]
    half = service.PRS_MAX // 2
    assert shown["prs"] == {"total": 2 * half, "merged": half, "closed": 0, "missing": 0, "open": half}
    assert (shown["items"], shown["tasks"]) == ({"total": ITEMS, "done": 0}, {"total": TASKS})
    assert owner.execute(MARKS).fetchone() == ((live + ENDED) * service.PRS_MAX,)
    marked = call(QUERIES["ended"])
    assert [item["figures"] for item in marked["items"]] == [shown] * ENDED
    measure({name: partial(call, given) for name, given in MARKED.items()})
    owner.execute("DELETE FROM hub.milestone_pr_check")
    quiet(migrated_db, "hub.milestone_pr_check")
    assert call(QUERIES["ended"])["items"] == marked["items"]
    measure({name: partial(call, given) for name, given in QUERIES.items()})
    for part, total in PARTS.items():
        page = read(part, PART_PAGES[-1])
        assert (len(page[part]), page["total"]) == (service.PAGE_MAX, total)
    assert len(page["item_texts"]) == ITEMS
    measure({f"{part}, {limit} rows": partial(read, part, limit) for part in PARTS for limit in PART_PAGES})
    measure(among_unreadable(board, owner, migrated_db, call))
    assert not any(over.values()), over
