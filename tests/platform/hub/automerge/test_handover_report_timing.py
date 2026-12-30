"""ADR-1191 sections 1 and 6 for the merge hand-over of ADR-1660 section 3: `POST /v1/device/pr-watch` answers every
single report within the maximum while auto-merge hands its links to the hub's merge executor, at the volume of
`tests/platform/hub/automerge/reasons_timing.py` (its module docstring) and with the figures of #1751:

- `HANDED` links of the report's 50 candidates are finished (passing kept facts of their current head) and of a
  repository in its organization's kept and coordinated scope (`Kept.in_scope`), and the hand-over is on: the reports
  that hand them over (two per report, `HAND_OVERS_PER_REPORT`) run first, outside the measurement, until every one of
  them waits in the executor's queue; then each measured report reads the executor's requests and leaves them waiting.
- `STOPPED` such links are handed, then the hand-over ends: each measured report stops all of them (the queued
  requests are cancelled, nothing is counted against the head, and the link waits `executor_unavailable`, since no
  device gets an order since WP-29a); before each call,
  outside the measurement, the links' states and the requests are set back to the handed snapshot (`Restore`).

Each call is measured by the timer around the hub app's whole ASGI stack (`reasons_timing.measure`): `WARM` calls first,
then `CALLS`, every one below the maximum (ADR-1191 section 1, no percentile). Marked `timing`: it runs only in a
measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from agent_hub.automerge import review_columns
from agent_hub.automerge.rules import checks
from agent_hub.merging import policy
from tests.platform.hub.autofix.test_autofix_timing import Timer, figures
from tests.platform.hub.automerge import reasons_timing as rt
from tests.platform.hub.automerge.support import LINK_ONLY
from tests.platform.hub.automerge.test_decision import facts, merge_item
from tests.platform.hub.automerge.test_executor_handover import kept as kept_constraints
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_pr_watch import TARGET
from tests.platform.hub.quiet import quiet

HANDED = 25
STOPPED = 22
MANDATE = "dfxswiss/agent"
"""The full name the seed's repository is renamed to; it stays kept, listed and coordinated, so it is in its
organization's scope for the hub's merges (`Kept.in_scope`)."""
PASSING = """
INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,
  source_read_at)
SELECT repo_id, number, org_id, head_sha, 'develop', %(facts)s, true, %(at)s, GREATEST(read_at, changed_at)
FROM hub.core_pull WHERE org_id = %(org)s AND number = ANY(%(numbers)s)
  AND repo_id = (SELECT id FROM hub.core_repo WHERE full_name = %(repo)s)
ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts,
  checks_read = true, built_at = EXCLUDED.built_at, source_read_at = EXCLUDED.source_read_at
"""
"""The hub's build of the passing facts of the current head of each finished pull request, as of `at`."""
FRESH = (
    "UPDATE hub.core_pull_facts SET built_at = %(at)s WHERE org_id = %(org)s AND number = ANY(%(numbers)s)"
    " AND repo_id = (SELECT id FROM hub.core_repo WHERE full_name = %(repo)s)"
)
"""The builds as of the hub's time before each call (outside the measurement), so they stay fresh as the clock runs."""
ELIGIBLE = (
    "SELECT number FROM hub.core_pull WHERE org_id = %(org)s AND number = ANY(%(numbers)s) AND state = 'open'"
    " AND base = 'develop' AND NOT draft AND repo_id = (SELECT id FROM hub.core_repo WHERE full_name = %(repo)s)"
)
HANDED_SQL = "SELECT count(*) FROM hub.auto_merge_state WHERE handed = attempt"
QUEUED_SQL = "SELECT count(*) FROM hub.merge_request WHERE actor_kind = 'hub' AND state = 'queued'"
ROUTES = (f"POST /v1/device/pr-watch ({HANDED} handed)", f"POST /v1/device/pr-watch ({STOPPED} stopped)")


@pytest.fixture(autouse=True)
def hand_over_reset() -> Iterator[None]:
    yield
    policy.set_hand_over(False)


class Restore:
    """Set the rows of `table` back to a snapshot taken now (`take`), by its key `key`, through the owner's
    connection: no call of the hub, so outside the measurement."""

    def __init__(self, owner: psycopg.Connection[Any], table: str, key: tuple[str, ...]) -> None:
        self.owner, self.key = owner, key
        self.snapshot = sql.Identifier(f"snap_{table}")
        self.table = sql.Identifier("hub", table)
        columns = [
            str(row[0])
            for row in owner.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = %s"
                " AND is_generated = 'NEVER' AND identity_generation IS NULL ORDER BY ordinal_position",
                (table,),
            ).fetchall()
            if row[0] not in key
        ]
        self.update = sql.SQL("UPDATE {table} t SET {sets} FROM {snapshot} s WHERE {match}").format(
            table=self.table,
            sets=sql.SQL(", ").join(sql.SQL("{c} = s.{c}").format(c=sql.Identifier(column)) for column in columns),
            snapshot=self.snapshot,
            match=sql.SQL(" AND ").join(sql.SQL("t.{c} = s.{c}").format(c=sql.Identifier(column)) for column in key),
        )
        owner.execute(
            sql.SQL("CREATE TEMP TABLE {snapshot} AS SELECT * FROM {table}").format(
                snapshot=self.snapshot, table=self.table
            )
        )

    def __call__(self) -> None:
        self.owner.execute(self.update)


def handed_over(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, count: int
) -> tuple[Timer, Callable[[], Any], list[int]]:
    """The seeded volume (`reasons_timing.prepare`) with `count` finished candidates of the mandate handed to the
    executor: the timer, the report of all candidates (outside the timer, it refreshes the builds first) and the
    positions of the finished links in the report. The finished links are the first candidates whose pull request the
    seed holds open into `develop` and not as a draft (`ELIGIBLE`): the seed's release pull requests (into `staging`)
    the executor's queue refuses, as it must."""
    timer, _routes = rt.prepare(checkpoints, owner, monkeypatch)
    hub, org = checkpoints.outbox.hub, str(checkpoints.scene.org)
    device = checkpoints.client()
    owner.execute("UPDATE hub.core_repo SET full_name = %s WHERE full_name = %s", (MANDATE, rt.REPO))
    candidates = [rt.NUMBER - index for index in range(rt.CANDIDATES)]  # the measured link's, then `candidates`
    eligible = {
        int(row[0]) for row in owner.execute(ELIGIBLE, {"org": org, "numbers": candidates, "repo": MANDATE}).fetchall()
    }
    positions = [index for index, number in enumerate(candidates) if number in eligible][:count]
    assert len(positions) == count, "the seed holds too few candidates open into develop"
    numbers = [candidates[index] for index in positions]
    values = {"org": org, "numbers": numbers, "repo": MANDATE}
    # kept as a build of the hub keeps them, with the mark of the switch `records_decide` while it is on
    kept = {name: value for name, value in facts().items() if name not in LINK_ONLY}
    kept |= {checks.ROWS: "success"} | review_columns.mark()
    owner.execute(PASSING, {**values, "facts": Jsonb(kept), "at": hub.clock()})
    item = merge_item(None)
    body = {"items": [item] + [{**item, "tag": rt.tag_of(index)} for index in range(1, rt.CANDIDATES)]}

    def report() -> Any:
        hub.clock.advance(1)
        owner.execute(FRESH, {**values, "at": hub.clock()})
        return rt.ok(device.post(TARGET, json=body, extensions=NOT_CONTRACT))

    kept_constraints(checkpoints)  # the workgroup's defaults, so the executor can judge it (ADR-1316 D-7, #1751)
    policy.set_hand_over(True)
    for _ in range(count):  # two hand-overs per report: at most `count` reports until all of them wait
        report()
        if owner.execute(HANDED_SQL).fetchone() == (count,):
            break
    assert owner.execute(HANDED_SQL).fetchone() == (count,), "not every finished link was handed over"
    assert owner.execute(QUEUED_SQL).fetchone() == (count,)
    return timer, report, positions


def measured(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    database: HubDatabase,
) -> list[float]:
    """The durations of the route's `CALLS` calls (module docstring), after the seeded and written tables are quieted
    (`tests/platform/hub/quiet.py`)."""
    tables = (*rt.SEEDED, "hub.merge_request", "hub.core_pull_facts", "hub.auto_merge_state")
    if route == ROUTES[0]:
        timer, report, positions = handed_over(checkpoints, owner, monkeypatch, HANDED)
        quiet(database, *tables)

        def steady() -> None:
            answer = report()
            handed = [answer["items"][index]["auto_merge"] for index in positions]
            assert all((found["state"], found["attempt"]) == ("merging", None) for found in handed), handed
            assert owner.execute(QUEUED_SQL).fetchone() == (HANDED,)  # every request still waits for the executor

        return rt.measure(timer, steady)
    timer, report, positions = handed_over(checkpoints, owner, monkeypatch, STOPPED)
    states = Restore(owner, "auto_merge_state", ("wg_id", "epoch", "tag"))
    requests = Restore(owner, "merge_request", ("id",))
    policy.set_hand_over(False)  # the executor stopped: every handed link is stopped at its next report
    quiet(database, *tables)

    def stop() -> None:
        states()
        requests()
        answer = report()
        stopped = [answer["items"][index]["auto_merge"] for index in positions]
        # decided again on the same report: they wait, no device is ordered (WP-29a); the queued requests are
        # cancelled
        assert all((found["reason"], found["attempt"]) == ("executor_unavailable", None) for found in stopped), stopped
        assert owner.execute(QUEUED_SQL).fetchone() == (0,)

    return rt.measure(timer, stop)


@pytest.mark.timing
@pytest.mark.parametrize("route", ROUTES)
def test_the_report_of_the_merge_hand_over_stays_below_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    durations = measured(checkpoints, owner, monkeypatch, route, migrated_db)
    print("ms max/p99/median", route, [round(value, 1) for value in figures(durations)])
    over = [round(value * 1000, 1) for value in durations if value >= rt.BOUND_SECONDS]
    assert not over, {route: over}
