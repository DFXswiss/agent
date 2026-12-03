"""U-HUB-consumption cost warning (03-api.md section 4.11b; `agent_hub.consumption.warning`, the notification
`task.cost` of `agent_hub.notifications.rules`): the thresholds of an organization through `GET`/`PUT
/v1/orgs/{org}/cost-warning` with their rights and audit, and the job that tells the task owner once per task, measure
and threshold - it only informs, the task keeps working.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.consumption import read, warning
from agent_hub.consumption.jobs import JOBS
from tests.platform.hub.consumption.test_consumption import AI, _execute, _rows, add_session, add_task
from tests.platform.hub.monitoring.support import Watch

PATH = "/v1/orgs/{org}/cost-warning"
DEFAULTS = {
    "usd_micro": warning.DEFAULT_USD_MICRO,
    "requests": warning.DEFAULT_REQUESTS,
    "usd_micro_default": True,
    "requests_default": True,
}


def usage(watch: Watch, session: str, *, requests: int, cost: int, ago: timedelta = timedelta(0)) -> None:
    """The session's usage counter, last changed `ago` before the hub's clock."""
    _execute(
        watch.hub,
        f"INSERT INTO hub.usage_counter (session_id, {', '.join(AI)}, cost_micro_usd, cost_basis, context_used_tokens,"
        " context_window_tokens, last_provider, updated_at) VALUES (%s, %s, 0, 0, 0, 0, 0, %s, 'list_price', 0, 200000,"
        " NULL, %s) ON CONFLICT (session_id) DO UPDATE SET requests = EXCLUDED.requests,"
        " cost_micro_usd = EXCLUDED.cost_micro_usd, updated_at = EXCLUDED.updated_at",
        session,
        requests,
        cost,
        watch.now() - ago,
    )


LONG_AGO = timedelta(days=3)
ENDED = timedelta(seconds=warning.ENDED_SECONDS)


def costly(
    watch: Watch, *, requests: int, cost: int, ago: timedelta = timedelta(0), ended: timedelta | None = None
) -> str:
    """A task with a main session and a subagent that share the usage, both working (`ended` None) or ended `ended`
    ago (the usage then changed at the latest when they ended); the task ID."""
    task = add_task(watch)
    state = "working" if ended is None else "stopped"
    created = timedelta(hours=1) + (ended or timedelta(0))
    main = add_session(watch, task, created=created, ended=ended, state=state)
    child = add_session(watch, task, created=created, ended=ended, parent=main, depth=1, state=state)
    usage(watch, main, requests=requests - requests // 2, cost=cost - cost // 2, ago=max(ago, ended or ago))
    usage(watch, child, requests=requests // 2, cost=cost // 2, ago=max(ago, ended or ago))
    return task


def warnings(watch: Watch, task: str) -> list[tuple[Any, ...]]:
    """The task's `task.cost` rows `(recipient, ref, org, wg)`, ordered by `ref` (bytewise, not by the collation)."""
    found = _rows(
        watch.hub,
        "SELECT recipient_id::text, ref, org_id::text, wg_id::text FROM hub.notification"
        " WHERE kind = 'task.cost' AND task_id = %s",
        task,
    )
    return sorted(found, key=lambda row: str(row[1]))


def run(watch: Watch) -> int:
    return warning.check(watch.hub.app.state.hub)


def test_the_thresholds_of_an_org(watch: Watch) -> None:
    org, admin, member = watch.mine.id, watch.admin, watch.member
    path = PATH.format(org=org)
    # the defaults for every member; nobody outside the org reads them
    for actor in (admin, member):
        response = actor.browser.get(path)
        assert (response.status_code, response.json()) == (200, DEFAULTS)
    assert watch.other.founder.browser.get(path).status_code in (403, 404)
    read_log = "SELECT count(*) FROM hub.audit WHERE action = 'read.org.cost_warning' AND org_id = %s"
    assert _rows(watch.hub, read_log, org)[0][0] >= 1
    # an admin chooses 50 USD and keeps the default of the requests; a member may not
    assert member.browser.put(path, json={"usd_micro": 50_000_000, "requests": None}).status_code in (403, 404)
    response = admin.browser.put(path, json={"usd_micro": 50_000_000, "requests": None})
    chosen = {**DEFAULTS, "usd_micro": 50_000_000, "usd_micro_default": False}
    assert (response.status_code, response.json()) == (200, chosen)
    assert member.browser.get(path).json() == chosen
    audited = "SELECT detail FROM hub.audit WHERE action = 'org.cost_warning' AND org_id = %s ORDER BY seq"
    assert [row[0] for row in _rows(watch.hub, audited, org)] == [{"usd_micro": 50_000_000, "requests": None}]
    # the same values again change nothing and write no audit row
    assert admin.browser.put(path, json={"usd_micro": 50_000_000, "requests": None}).json() == chosen
    assert len(_rows(watch.hub, audited, org)) == 1
    # both chosen, then both back to the default: the row stays with the time of the change (the job sees it)
    both = {"usd_micro": 1, "requests": 10}
    assert admin.browser.put(path, json=both).json() == {**both, "usd_micro_default": False, "requests_default": False}
    assert admin.browser.put(path, json={"usd_micro": None, "requests": None}).json() == DEFAULTS
    stored = "SELECT usd_micro, requests, updated_by::text FROM hub.org_cost_warning WHERE org_id = %s"
    assert _rows(watch.hub, stored, org) == [(None, None, str(admin.id))]
    assert [row[0] for row in _rows(watch.hub, audited, org)][1:] == [both, {"usd_micro": None, "requests": None}]
    # the same defaults again: unchanged
    assert admin.browser.put(path, json={"usd_micro": None, "requests": None}).json() == DEFAULTS
    assert len(_rows(watch.hub, audited, org)) == 3
    # an org that never chose: defaults again change nothing either
    other = watch.other.founder.browser.put(PATH.format(org=watch.other.id), json={"usd_micro": None, "requests": None})
    assert other.json() == DEFAULTS
    assert _rows(watch.hub, stored, watch.other.id) == []
    # the other org keeps its defaults
    assert watch.other.founder.browser.get(PATH.format(org=watch.other.id)).json() == DEFAULTS


@pytest.mark.parametrize(
    "body",
    [
        {"usd_micro": 0, "requests": None},
        {"usd_micro": None, "requests": 1_000_000_001},
        {"usd_micro": 1_000_000_000_001, "requests": None},
        {"usd_micro": "150", "requests": None},
        {"usd_micro": None},
        {"usd_micro": None, "requests": None, "x": 1},
    ],
)
def test_a_body_out_of_range_is_refused(watch: Watch, body: dict[str, Any]) -> None:
    # an invalid body on purpose: past the client-side contract check
    response = watch.admin.browser.put(PATH.format(org=watch.mine.id), json=body, extensions={"contract": False})
    assert response.status_code == 400, response.text
    assert _rows(watch.hub, "SELECT 1 FROM hub.org_cost_warning") == []


def test_the_task_totals(watch: Watch) -> None:
    task = UUID(costly(watch, requests=7, cost=1_234_567))
    with watch.hub.pool.connection() as connection:
        assert read.task_totals(connection, task) == (1_234_567, 7)
        assert read.task_totals(connection, UUID(add_task(watch))) == (0, 0)


def test_the_owner_is_told_once_per_measure_and_threshold(watch: Watch) -> None:
    owner, org, wg = str(watch.admin.id), str(watch.mine.id), str(watch.mine.default_wg)
    cheap = costly(watch, requests=10, cost=1_000_000)
    usd = costly(watch, requests=10, cost=warning.DEFAULT_USD_MICRO)
    many = costly(watch, requests=warning.DEFAULT_REQUESTS, cost=1_000_000)
    assert run(watch) == 2
    assert warnings(watch, cheap) == []
    assert warnings(watch, usd) == [(owner, f"usd:{warning.DEFAULT_USD_MICRO}", org, wg)]
    assert warnings(watch, many) == [(owner, f"requests:{warning.DEFAULT_REQUESTS}", org, wg)]
    # the owner lists them like every notification (the response is checked against its contract)
    response = watch.admin.browser.get("/v1/notifications")
    assert response.status_code == 200, response.text
    listed = {(row["task_id"], row["ref"]) for row in response.json()["notifications"] if row["kind"] == "task.cost"}
    assert listed == {(usd, f"usd:{warning.DEFAULT_USD_MICRO}"), (many, f"requests:{warning.DEFAULT_REQUESTS}")}
    # once: the next pass writes nothing; the task keeps working
    assert run(watch) == 0
    assert _rows(watch.hub, "SELECT state FROM hub.task WHERE id = ANY(%s::uuid[])", [usd, many]) == [
        ("working",),
        ("working",),
    ]
    # lower thresholds of the org warn again: each task now reaches both
    watch.admin.browser.put(PATH.format(org=org), json={"usd_micro": 1_000_000, "requests": 10})
    assert run(watch) == 6
    assert [ref for _o, ref, _g, _w in warnings(watch, cheap)] == ["requests:10", "usd:1000000"]
    assert [ref for _o, ref, _g, _w in warnings(watch, usd)] == [
        "requests:10",
        "usd:1000000",
        f"usd:{warning.DEFAULT_USD_MICRO}",
    ]


def test_the_tasks_whose_figures_can_have_grown_are_looked_at(watch: Watch) -> None:
    """Recent usage, a session that has not ended or ended within a day; not a task that ended long ago and did not
    change since."""
    window, second = timedelta(seconds=warning.WINDOW_SECONDS), timedelta(seconds=1)
    many = warning.DEFAULT_REQUESTS
    recent = costly(watch, requests=many, cost=0, ago=window - second, ended=window - second)
    stale = costly(watch, requests=many, cost=0, ago=window + second, ended=ENDED + second)
    # usage changed long ago, but a session still holds its VMs or ended within the day
    live = costly(watch, requests=many, cost=0, ago=LONG_AGO)
    ended_today = costly(watch, requests=many, cost=0, ago=ENDED - second, ended=ENDED - second)
    assert run(watch) == 3
    assert warnings(watch, stale) == []
    assert [len(warnings(watch, task)) for task in (recent, live, ended_today)] == [1, 1, 1]


def test_reservations_alone_can_reach_the_threshold(watch: Watch) -> None:
    """A task that holds a dedicated Mac without a model request: its equivalent grows with the reservation."""
    task = costly(watch, requests=1, cost=0, ago=LONG_AGO)
    (session,) = _rows(watch.hub, "SELECT id::text FROM hub.session WHERE task_id = %s AND depth = 0", task)[0]
    _execute(
        watch.hub,
        "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
        " VALUES (%s, 'mac-1', 'mac', 'mac', 5, %s)",
        session,
        1000 * 3_600_000,
    )
    with watch.hub.pool.connection() as connection:
        usd, requests = read.task_totals(connection, UUID(task))
    assert (usd >= warning.DEFAULT_USD_MICRO, requests) == (True, 1)
    assert run(watch) == 1
    assert [ref for _o, ref, _g, _w in warnings(watch, task)] == [f"usd:{warning.DEFAULT_USD_MICRO}"]


def test_a_lowered_threshold_reaches_open_tasks_that_no_longer_grow(watch: Watch) -> None:
    open_task = costly(watch, requests=50, cost=0, ago=LONG_AGO, ended=LONG_AGO)
    closed = costly(watch, requests=50, cost=0, ago=LONG_AGO, ended=LONG_AGO)
    _execute(watch.hub, "UPDATE hub.task SET state = 'idle' WHERE id = %s", open_task)
    _execute(watch.hub, "UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s", watch.now(), closed)
    assert run(watch) == 0
    path = PATH.format(org=watch.mine.id)
    watch.admin.browser.put(path, json={"usd_micro": None, "requests": 40})
    assert run(watch) == 1
    assert [ref for _o, ref, _g, _w in warnings(watch, open_task)] == ["requests:40"]
    assert warnings(watch, closed) == []
    # once the change is older than the window the idle task is no longer looked at (a row written without a new time)
    watch.hub.clock.advance(warning.WINDOW_SECONDS + 1)
    _execute(watch.hub, "UPDATE hub.org_cost_warning SET requests = 30 WHERE org_id = %s", watch.mine.id)
    assert run(watch) == 0
    # the next change through the endpoint is seen
    watch.admin.browser.put(path, json={"usd_micro": None, "requests": 20})
    assert run(watch) == 1
    assert [ref for _o, ref, _g, _w in warnings(watch, open_task)] == ["requests:20", "requests:40"]


def test_an_owner_who_no_longer_reads_the_workgroup_is_not_told(watch: Watch) -> None:
    """The task's owner without access to its workgroup (here: a person of another org) gets nothing."""
    task = costly(watch, requests=warning.DEFAULT_REQUESTS, cost=0)
    _execute(watch.hub, "UPDATE hub.task SET owner_id = %s WHERE id = %s", watch.other.founder.id, task)
    assert run(watch) == 0
    assert warnings(watch, task) == []


def test_the_job_runs_every_interval() -> None:
    (job,) = [job for job in JOBS if job.name == "consumption.cost_warning"]
    assert (job.interval_seconds, job.run) == (warning.INTERVAL_SECONDS, warning.check)
    assert warning.WINDOW_SECONDS == 2 * warning.INTERVAL_SECONDS
