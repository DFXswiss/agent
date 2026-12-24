"""U-HUB-automation-runs-total (ADR-906 section 8 and invariant 7): the answer of
`GET /v1/orgs/{org}/rules/{rule}/runs` names the total of the rule's runs on the tasks of its workgroup (`total`), on
every page alike and bounded - the count reads at most `RUNS_TOTAL_MAX` + 1 runs, which then means more than
`RUNS_TOTAL_MAX`; the total and the rows come from one statement, so a run recorded while the page is read is in both
or in neither, and the statement reads one range of the index `automation_run_rule` for both."""

from __future__ import annotations

import json
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.automation import store
from agent_hub.db.pool import transaction
from tests.platform.hub.automation.support import ok, rule, spec
from tests.platform.hub.tasks.support import Desk

DONE = {"kind": "status", "status": "completed"}
_SEED = (
    "INSERT INTO hub.automation_run (id, rule_id, rule_version, org_id, wg_id, task_id, trigger, seq, event_key,"
    " chain_id, depth, outcome, acted_as, at)"
    " SELECT format('00000000-0000-7000-8000-%%s', lpad(to_hex(n), 12, '0'))::uuid, %(rule)s, 1, %(org)s, %(wg)s,"
    " format('00000001-0000-7000-8000-%%s', lpad(to_hex(n), 12, '0'))::uuid, 'task_created', 1, 'seed:' || n,"
    " gen_random_uuid(), 0, 'done', %(person)s, now()"
    " FROM generate_series(%(first)s::int, %(last)s::int) AS n"
)


def _runs(owner: psycopg.Connection[Any], desk: Desk, rule_id: str, wg: str, *, first: int, last: int) -> None:
    """The runs `first` to `last` of `rule_id` on tasks of `wg`, their IDs ordered by the numbers."""
    owner.execute(
        _SEED,
        {"rule": rule_id, "org": desk.org, "wg": wg, "person": desk.scene.admin.id, "first": first, "last": last},
    )


def _page(desk: Desk, rule_id: str, wg: str, **params: str) -> dict[str, Any]:
    path = f"/v1/orgs/{desk.org}/rules/{rule_id}/runs"
    return ok(desk.scene.reader.browser.get(path, params={"workgroup": wg, **params}))


def test_the_runs_name_their_total_on_every_page(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    saved, other = rule(desk, spec("task_created", DONE)), rule(desk, spec("task_created", DONE))
    assert _page(desk, saved, desk.wg) == {"runs": [], "next_before": None, "total": 0}
    _runs(owner, desk, saved, desk.wg, first=1, last=5)
    # runs of the rule in another workgroup and of another rule in this one count for nothing
    _runs(owner, desk, saved, str(UUID(int=7)), first=6, last=9)
    _runs(owner, desk, other, desk.wg, first=10, last=12)
    first = _page(desk, saved, desk.wg, limit="2")
    assert (len(first["runs"]), first["total"]) == (2, 5)
    later = _page(desk, saved, desk.wg, limit="2", before=first["next_before"])
    assert (len(later["runs"]), later["total"]) == (2, 5)
    last = _page(desk, saved, desk.wg, limit="2", before=later["runs"][-1]["run_id"])
    assert (len(last["runs"]), last["next_before"], last["total"]) == (1, None, 5)
    # a page after the oldest run is empty and still names the total
    assert _page(desk, saved, desk.wg, before=last["runs"][-1]["run_id"]) == {
        "runs": [],
        "next_before": None,
        "total": 5,
    }
    assert _page(desk, other, desk.wg)["total"] == 3


def test_the_total_counts_at_most_one_run_more_than_its_bound(
    desk: Desk, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`RUNS_TOTAL_MAX` exactly, and one more for every count above it: the answer says "more than", never how many."""
    monkeypatch.setattr(store, "RUNS_TOTAL_MAX", 3)
    saved = rule(desk, spec("task_created", DONE))
    _runs(owner, desk, saved, desk.wg, first=1, last=3)
    assert _page(desk, saved, desk.wg)["total"] == 3
    _runs(owner, desk, saved, desk.wg, first=4, last=4)
    assert _page(desk, saved, desk.wg)["total"] == 4
    _runs(owner, desk, saved, desk.wg, first=5, last=9)
    page = _page(desk, saved, desk.wg, limit="2")
    assert (len(page["runs"]), page["total"]) == (2, 4)


class _Interleaved:
    """A reading connection that lets `write` commit on another connection right after its first statement that reads
    `hub.automation_run`: a page that took its total in a statement of its own would count other runs than the rows it
    answers."""

    def __init__(self, connection: Any, write: Any) -> None:
        self._connection, self._write, self.done = connection, write, False

    def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
        cursor = self._connection.execute(query, *args, **kwargs)
        if not self.done and "hub.automation_run" in str(query):
            self.done = True
            self._write()
        return cursor

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


def test_the_total_counts_the_runs_the_rows_name(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    saved = rule(desk, spec("task_created", DONE))
    _runs(owner, desk, saved, desk.wg, first=1, last=2)
    with desk.hub.pool.connection() as connection:
        reading = _Interleaved(connection, lambda: _runs(owner, desk, saved, desk.wg, first=3, last=3))
        answer = store.rule_runs(
            cast(Any, reading),
            UUID(desk.scene.reader.id),
            UUID(desk.org),
            UUID(saved),
            workgroup=UUID(desk.wg),
            before=None,
            limit=store.RUNS_MAX,
        )
    assert reading.done
    assert (len(answer["runs"]), answer["total"]) == (2, 2)
    assert _page(desk, saved, desk.wg)["total"] == 3


def _scans(node: dict[str, Any], found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if "Index Name" in node or node["Node Type"].startswith("Seq Scan"):
        found.append(node)
    for child in node.get("Plans", []):
        _scans(child, found)
    return found


def test_the_count_reads_at_most_its_bound_of_the_rule_s_own_range(
    desk: Desk, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The statement the route sends, explained with its values and its setting: the total and the page each read the
    range of the index `automation_run_rule`, never the primary key and never a sort, and the count at most
    `RUNS_TOTAL_MAX` + 1 of its entries however many runs the rule has in the workgroup."""
    monkeypatch.setattr(store, "RUNS_TOTAL_MAX", 100)
    saved = rule(desk, spec("task_created", DONE))
    _runs(owner, desk, saved, desk.wg, first=1, last=3000)
    _runs(owner, desk, saved, str(UUID(int=7)), first=3001, last=9000)
    owner.execute("ANALYZE hub.automation_run")
    values = {"rule": saved, "wg": desk.wg, "limit": 11, "bound": store.RUNS_TOTAL_MAX + 1}
    with transaction(desk.hub.pool) as connection:
        connection.execute("SET LOCAL random_page_cost = 50")
        # the setting the route runs the statement with (`store.rule_runs`)
        connection.execute(store.RUNS_PINNED)
        statement = store.rule_runs_sql("")
        explained = connection.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + statement, values, prepare=False)
        plan: Any = cast(tuple[Any, ...], explained.fetchone())[0]
        rows = connection.execute(statement, values, prepare=False).fetchall()
    root = (plan if isinstance(plan, list) else json.loads(plan))[0]["Plan"]
    scans = _scans(root, [])
    assert [scan.get("Index Name") for scan in scans] == ["automation_run_rule", "automation_run_rule"], scans
    assert max(scan["Actual Rows"] for scan in scans) <= store.RUNS_TOTAL_MAX + 1
    assert "Sort" not in json.dumps(root)
    assert (rows[0][0], len(rows)) == (101, 11)
