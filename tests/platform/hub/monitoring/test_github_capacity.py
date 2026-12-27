"""U-HUB ADR-1914: the GitHub capacity per credential, and a defect for every wait for a GitHub quota.

The owner's rule of 2026-12-21: no task may ever be slowed by a GitHub quota, and every wait for one is a bug. The
hub adds the executors' budget reports up per hour and answers each credential's consumption against the limit GitHub
names (`GET /v1/platform/github-capacity`); every hold a report or the hub's own clients name (`hub_meter`) is counted
and writes the audit row `github.quota_wait`, in every lane, and the textfile carries the counter the alerts fire on.
Red on the old state: there was no hour table, no capacity route, no audit action and no counter - only the current
view.
"""

from __future__ import annotations

import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from agent_hub import github_calls
from agent_hub.github_budgets import capacity, defects, hub_meter, jobs, store
from agent_hub.storage import textfile
from agent_hub.storage.sizes import Sizes
from tests.platform.hub.monitoring import test_github_budgets
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_budgets import SESSION_A, SESSION_B, item

CAPACITY = "/v1/platform/github-capacity"
NO_CONTRACT = {"contract": False}


def sent(calls: github_calls.Calls, identity: str, resource: str = "core", lane: str = "read", times: int = 1) -> None:
    """`times` requests of a hub client that GitHub counted, in ADR-2032 S0's counter: the one count of the hub's
    requests, which the meter takes its counted requests from (ADR-1914 section 2a; the meter counts none)."""
    exit_name = github_calls.MERGE_WRITER if lane == "write" else github_calls.READER
    method, path = ("POST", "/graphql") if resource == "graphql" else ("GET", "/repos/o/n")
    for _ in range(times):
        request = httpx.Request(method, f"https://api.github.test{path}", extensions=github_calls.identified(identity))
        calls.count(exit_name, request, "ok")


def fold(watch: Watch) -> int:
    """The passes of the job `github_budgets.fold` until no report is left (ADR-1914 section 2b); the reports."""
    total = 0
    while folded := jobs.fold_reports(watch.hub):
        total += folded
    return total


def report(watch: Watch, device: Any, *items: dict[str, Any]) -> Any:
    """A report of `device`, then the job's folds of it, as the hub does within seconds (ADR-1914 section 2b)."""
    answer = test_github_budgets.report(watch, device, *items)
    fold(watch)
    return answer


def _hour(watch: Watch, hours: int) -> None:
    """Move the hub's clock `hours` whole hours on, to the start of that hour plus five minutes."""
    now = watch.now()
    target = (now + timedelta(hours=hours)).replace(minute=5, second=0, microsecond=0)
    watch.hub.clock.advance((target - now).total_seconds())


def test_the_request_keeps_the_report_and_the_job_folds_it_once(watch: Watch) -> None:
    """ADR-1914 section 2b (Review 2 of b0fee99: a report at the contract's maximum took 151 ms): the request writes
    only the word, the minute and the window, as ADR-1051 did, and keeps the report in one row; the job
    `github_budgets.fold` writes the hour, the change of the limit and the defect of the hold, once, and deletes the
    report row in the same pass (the owner's exception to E-66 of 2026-12-22, ADR-1914 gap G6)."""
    _hour(watch, 0)
    sent = item(watch, 4000, counted={"read": 5}, held={"read": 1}, longest={"read": 3}, sessions=[SESSION_A])
    assert test_github_budgets.report(watch, watch.shared, sent).status_code == 200
    rows = watch.desk.rows
    assert rows("SELECT counted_read, held_read FROM hub.github_budget_count") == [(5, 1)]
    assert rows("SELECT cardinality(sessions) FROM hub.github_budget_window") == [(1,)]
    assert rows("SELECT count(*) FROM hub.github_budget_report") == [(1,)]
    for table in ("hub.github_budget_hour", "hub.github_limit_change", "hub.github_quota_wait"):
        assert rows(f"SELECT count(*) FROM {table}") == [(0,)], table
    assert rows("SELECT count(*) FROM hub.audit WHERE action = 'github.quota_wait'") == [(0,)]
    assert fold(watch) == 1
    assert _hours(watch) == [(6750, 4000, 5, 1)]
    assert rows("SELECT rate_limit FROM hub.github_limit_change") == [(6750,)]
    assert rows("SELECT lane, waits, longest_s FROM hub.github_quota_wait") == [("read", 1, 3)]
    audits = rows("SELECT actor_kind, device_id::text FROM hub.audit WHERE action = 'github.quota_wait'")
    assert audits == [("device", str(watch.shared.id))]
    assert rows("SELECT count(*) FROM hub.github_budget_report") == [(0,)]  # deleted by the pass that folded it
    assert fold(watch) == 0  # a folded report is never folded again
    assert _hours(watch) == [(6750, 4000, 5, 1)]
    assert rows("SELECT count(*) FROM hub.audit WHERE action = 'github.quota_wait'") == [(1,)]


def test_the_writer_never_changes_a_report_but_locks_and_deletes_it(watch: Watch) -> None:
    """ADR-1914 gap G6: the owner's exception to E-66 covers only the fold's delete. The writer's UPDATE right on `id`
    exists for the row lock of `FOR UPDATE SKIP LOCKED`; the trigger `github_budget_report_no_update` refuses every
    UPDATE, also `SET id = DEFAULT`, which the identity alone would let renumber a row, while the lock and the fold's
    delete still work."""
    _hour(watch, 0)
    sent = item(watch, 4000, counted={"read": 5})
    assert test_github_budgets.report(watch, watch.shared, sent).status_code == 200
    ids = watch.desk.rows("SELECT id FROM hub.github_budget_report")
    assert len(ids) == 1
    with watch.hub.pool.connection() as connection, pytest.raises(psycopg.errors.RaiseException):
        connection.execute("UPDATE hub.github_budget_report SET id = DEFAULT")
    assert watch.desk.rows("SELECT id FROM hub.github_budget_report") == ids
    with watch.hub.pool.connection() as connection, connection.transaction():
        locked = connection.execute(store.FOLD_ROWS, (store.FOLD_MAX_REPORTS,)).fetchall()
    assert [(row[0],) for row in locked] == ids
    assert fold(watch) == 1
    assert watch.desk.rows("SELECT count(*) FROM hub.github_budget_report") == [(0,)]


def test_a_failed_pass_neither_folds_nor_deletes_its_reports(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1914 gap G6 (the owner's exception to E-66 of 2026-12-22): the fold deletes a report only in the transaction
    that wrote what it held. A pass that fails after its writes rolls back the writes and the delete alike, so the
    report stays and the next pass folds it once."""
    _hour(watch, 0)
    sent = item(watch, 4000, counted={"read": 5}, held={"read": 1}, longest={"read": 3})
    assert test_github_budgets.report(watch, watch.shared, sent).status_code == 200

    def broken(connection: Any, rows: Any) -> Any:
        raise RuntimeError("the audit append failed")

    with monkeypatch.context() as patched:
        patched.setattr(defects, "append_audits", broken)
        with pytest.raises(RuntimeError):
            jobs.fold_reports(watch.hub)
    rows = watch.desk.rows
    assert rows("SELECT count(*) FROM hub.github_budget_report") == [(1,)]
    assert rows("SELECT count(*) FROM hub.github_budget_hour") == [(0,)]
    assert rows("SELECT count(*) FROM hub.github_quota_wait") == [(0,)]
    assert fold(watch) == 1
    assert rows("SELECT count(*) FROM hub.github_budget_report") == [(0,)]
    assert _hours(watch) == [(6750, 4000, 5, 1)]
    assert rows("SELECT lane, waits FROM hub.github_quota_wait") == [("read", 1)]


def test_a_pass_folds_within_its_weight_each_report_as_of_its_receipt(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One pass takes at most `store.FOLD_MAX_WEIGHT` of work (always one report at least), and each report goes into
    the hour of its receipt, however late the pass runs."""
    monkeypatch.setattr(store, "FOLD_MAX_WEIGHT", 2)
    _hour(watch, 0)
    test_github_budgets.report(watch, watch.shared, item(watch, 4000, counted={"read": 1}))
    test_github_budgets.report(watch, watch.shared, item(watch, 3900, counted={"read": 2}))
    _hour(watch, 2)
    test_github_budgets.report(watch, watch.shared, item(watch, 6000, counted={"read": 4}))
    test_github_budgets.report(watch, watch.shared, item(watch, 5000, identity="account:7", counted={"read": 8}))
    test_github_budgets.report(watch, watch.shared, item(watch, 5000, identity="account:8"))
    assert [jobs.fold_reports(watch.hub) for _ in range(4)] == [2, 2, 1, 0]
    assert _hours(watch) == [(6750, 3900, 3, 0), (6750, 6000, 4, 0)]


def test_a_pass_takes_at_most_its_reports_and_its_weight(watch: Watch) -> None:
    """The shipped bounds of a pass (ADR-1914 section 2b, a quarter of the earlier ones): small reports go
    `FOLD_MAX_REPORTS` to a pass; reports of a weight near `FOLD_MAX_WEIGHT` go one or two to a pass, one at least."""
    assert (store.FOLD_MAX_REPORTS, store.FOLD_MAX_WEIGHT) == (8, 250)
    _hour(watch, 0)
    for remaining in range(4000, 3991, -1):  # nine reports of one budget each, weight 1
        test_github_budgets.report(watch, watch.shared, item(watch, remaining, counted={"read": 1}))
    assert [jobs.fold_reports(watch.hub) for _ in range(3)] == [8, 1, 0]
    labels = [{"kind": "keeper", "endpoint": f"GET /e{n}", "outcome": "counted", "count": 1} for n in range(200)]
    for _ in range(3):  # weight 201 each: one to a pass, the second would pass the weight
        heavy = {**item(watch, 3000, counted={"read": 1}), "calls": labels}
        assert test_github_budgets.report(watch, watch.shared, heavy).status_code == 200
    assert [jobs.fold_reports(watch.hub) for _ in range(4)] == [1, 1, 1, 0]
    assert watch.desk.rows("SELECT count(*) FROM hub.github_budget_report") == [(0,)]


def test_a_fold_and_a_meter_pass_with_holds_on_one_hour_both_commit(watch: Watch) -> None:
    """Review 1 of 4994c25, finding 1: a fold pass takes the global audit lock only after every row of the pass, so it
    never holds it while it waits for a row the hub's meter holds. The meter's transaction holds the hour row of
    `installation:2` (as `record_hub` does before its own audit append), the fold of two reports with holds waits for
    that row, and the meter then writes its own hold and audit row and commits; then the fold commits. Red before: the
    fold held the audit lock after the first report and waited for the hour row, the meter waited for the audit lock
    - a deadlock, one of them aborted."""
    _hour(watch, 0)
    test_github_budgets.report(watch, watch.shared, item(watch, 4000, identity="installation:2"))
    fold(watch)  # the hour row of installation:2 exists
    for identity in ("installation:1", "installation:2"):
        held = item(watch, 3900, identity=identity, counted={"read": 1}, held={"read": 1}, longest={"read": 2})
        test_github_budgets.report(watch, watch.shared, held)
    hour = watch.now().replace(minute=0, second=0, microsecond=0)
    failures: list[BaseException] = []

    def run_fold() -> None:
        try:
            jobs.fold_reports(watch.hub)
        except BaseException as error:  # the test reports it
            failures.append(error)

    calls = github_calls.Calls()
    meter = hub_meter.Meter(calls)
    reset = int(watch.now().timestamp()) + 600
    sent(calls, "installation:2")
    meter.reading("installation:2", "core", limit=6750, remaining=3800, reset=reset)
    meter.held("installation:2", "core", lane="read", seconds=5)
    with watch.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "SELECT 1 FROM hub.github_budget_hour WHERE identity = 'installation:2' AND hour = %s FOR UPDATE", (hour,)
        )
        folding = threading.Thread(target=run_fold)
        folding.start()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not watch.desk.rows(
            "SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND query LIKE %s", "%github_budget_hour%"
        ):
            time.sleep(0.001)
        store.record_hub(connection, meter.drain(), watch.hub.clock())
    folding.join(10)
    assert not folding.is_alive()
    assert failures == []
    waits = watch.desk.rows("SELECT identity, lane, waits FROM hub.github_quota_wait ORDER BY identity")
    assert waits == [("installation:1", "read", 1), ("installation:2", "read", 2)]
    assert watch.desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'github.quota_wait'") == [(3,)]
    assert watch.desk.rows("SELECT count(*) FROM hub.github_budget_report") == [(0,)]


def test_an_idle_report_keeps_no_report_row_and_the_hours_stay_the_same(watch: Watch) -> None:
    """Review 1 of 4994c25, finding 2: the kept reports grow with use, not with time. A report whose words did not move
    and that counted, held and broke down nothing keeps no row; a lower remaining, another window, another limit, the
    device's first word in an hour or any count does - and the hours show what they showed before."""
    _hour(watch, 0)

    def kept(sent: dict[str, Any]) -> int:
        """The rows the request of `sent` kept for the fold (0 or 1), then the fold of them."""
        assert test_github_budgets.report(watch, watch.shared, sent).status_code == 200
        found = watch.desk.rows("SELECT count(*) FROM hub.github_budget_report")[0][0]
        fold(watch)
        return int(found)

    first = item(watch, 4000, counted={"read": 2})
    idle = {**first, "counted": {"write": 0, "read": 0, "background": 0}}
    assert kept(first) == 1
    watch.hub.clock.advance(10)
    assert kept(idle) == 0  # the same word, nothing counted
    assert watch.desk.rows("SELECT counted_read FROM hub.github_budget_count") == [(2,)]  # the minute (ADR-1051)
    lower = {**idle, "remaining": 3990}  # another consumer took 10
    assert kept(lower) == 1
    raised = {**lower, "limit": 12500}  # another limit
    assert kept(raised) == 1
    window = {**raised, "reset": first["reset"] + 1800}  # a new window
    assert kept(window) == 1
    assert kept(window) == 0  # the same again: idle
    _hour(watch, 1)
    assert kept(window) == 1  # the device's first word in the new hour
    assert [row[:2] for row in _hours(watch)] == [(12500, 3990), (12500, 3990)]


def test_two_reporters_of_one_device_keep_the_lower_remaining_in_a_new_hour(watch: Watch) -> None:
    """Review 1 of 3e3dd5c: one device carries two reporters of one budget (the CI controller and its runner's daemon),
    in one window that spans two hours. The controller named 100 remaining in the first hour, the daemon keeps
    repeating its idle 4000. In the next hour the daemon's word comes first and is kept (the device's first word in
    the hour), the controller's 100 after it is not (nothing counted, not lower than the device's word): the kept
    word carries the device's merged word, so the hour keeps 100. Red on 3e3dd5c: the hour showed 4000 remaining."""
    _hour(watch, 0)
    window = item(watch, 4000, reset_in=4000)  # resets in the next hour
    controller = {**window, "remaining": 100, "counted": {"write": 0, "read": 5, "background": 0}}
    controller_idle = {**controller, "counted": {"write": 0, "read": 0, "background": 0}}
    daemon_idle = window
    report(watch, watch.shared, controller)
    report(watch, watch.shared, daemon_idle)
    _hour(watch, 1)
    report(watch, watch.shared, daemon_idle)  # the device's first word in the new hour, kept
    report(watch, watch.shared, controller_idle)  # not kept: nothing counted, not lower than the device's word
    assert [row[:2] for row in _hours(watch)] == [(6750, 100), (6750, 100)]
    [budget] = admin(watch).browser.get(CAPACITY, params={"hours": "1"}).json()["budgets"]
    assert budget["hours"][-1]["used"] == 6650


def test_two_reporters_of_one_device_keep_one_word_in_a_new_hour_after_a_raise(watch: Watch) -> None:
    """ADR-1051 addendum "limit and remaining of one word": one device, two reporters of one budget, one window over
    two hours. The controller names the raised limit (500 used of 12500), the daemon repeats its idle word of the old
    limit (100 used of 5000). In the next hour the daemon comes first and is kept: its kept budget carries the device's
    word with the most used, both figures of it (`_merged_word`), and the controller's unchanged word after it is not
    kept. Red before: the kept budget kept the daemon's own word, so the hour showed 100 used of 5000."""
    _hour(watch, 0)
    window = item(watch, 4900, reset_in=4000)  # resets in the next hour
    daemon_idle = {**window, "limit": 5000}
    controller = {**window, "limit": 12500, "remaining": 12000, "counted": {"write": 0, "read": 5, "background": 0}}
    report(watch, watch.shared, daemon_idle)
    watch.hub.clock.advance(10)
    report(watch, watch.shared, {**controller, "seen": int(watch.now().timestamp())})
    assert watch.desk.rows("SELECT rate_limit, remaining FROM hub.github_budget_word") == [(12500, 12000)]
    _hour(watch, 1)
    report(watch, watch.shared, daemon_idle)  # the device's first word in the new hour, kept
    assert watch.desk.rows("SELECT rate_limit, remaining FROM hub.github_budget_word") == [(12500, 12000)]
    watch.hub.clock.advance(10)
    controller_idle = {**controller, "counted": {"write": 0, "read": 0, "background": 0}}
    assert test_github_budgets.report(watch, watch.shared, controller_idle).status_code == 200
    assert watch.desk.rows("SELECT count(*) FROM hub.github_budget_report") == [(0,)]  # not kept: the word did not move
    assert [row[:2] for row in _hours(watch)] == [(12500, 12000), (12500, 12000)]


def test_an_idle_reporter_of_an_ended_window_with_an_older_limit_keeps_no_row(watch: Watch) -> None:
    """Review 1 of a6f8aa2: a reporter repeating the word of an ended window that named an older limit (5000) differs
    from the device's word (`WORD_UPSERT` keeps the live window's limit 6750 against it); the limit counts only within
    the device's window, so its second report in the same hour keeps no row - the kept reports grow with use, not with
    time. Red before: every report of it was kept for a fold with nothing to fold, one row every 10 seconds."""
    _hour(watch, 0)
    live = item(watch, 4000, reset_in=4500)
    report(watch, watch.shared, live)
    _hour(watch, 1)
    stale = {**item(watch, 4900), "limit": 5000, "reset": live["reset"] - 7200}
    report(watch, watch.shared, stale)  # kept and folded: the device's first report in this hour
    watch.hub.clock.advance(10)
    assert test_github_budgets.report(watch, watch.shared, stale).status_code == 200
    assert watch.desk.rows("SELECT count(*) FROM hub.github_budget_report") == [(0,)]
    assert watch.desk.rows("SELECT rate_limit, remaining FROM hub.github_budget_word") == [(6750, 4000)]


def test_an_idle_reporter_of_an_ended_window_first_in_an_hour_keeps_the_device_s_live_word(watch: Watch) -> None:
    """Review 2 of d833f1e: one device, two reporters of one budget. Reporter B names the live window W (reset in the
    next hour, 4000 remaining); reporter A repeats the word of a window that ended two hours before. In the next hour A
    reports first: it is kept (the device's first report in the hour) and moves the device's `received_at` into the
    hour, while `WORD_UPSERT` keeps W. B's unchanged word after it is not kept. The kept budget of A carries the
    device's word W (`_merged_word`), so the hour shows W, whichever reporter came first. Red before: A's kept budget
    carried its own ended window, which names no consumption, and the hour had no row."""
    _hour(watch, 0)
    live = item(watch, 4000, reset_in=4500)  # W: resets in the next hour
    report(watch, watch.shared, live)
    _hour(watch, 1)
    stale = {**item(watch, 6000), "reset": live["reset"] - 7200}  # A: a window that ended
    report(watch, watch.shared, stale)  # kept: the device's first report in this hour
    assert watch.desk.rows("SELECT remaining FROM hub.github_budget_word") == [(4000,)]  # WORD_UPSERT kept W
    report(watch, watch.shared, {**live, "seen": int(watch.now().timestamp())})  # not kept: W did not move
    assert [row[:2] for row in _hours(watch)] == [(6750, 4000), (6750, 4000)]
    [budget] = admin(watch).browser.get(CAPACITY, params={"hours": "1"}).json()["budgets"]
    assert budget["hours"][-1]["used"] == 2750  # W's limit 6750 minus its remaining 4000


def test_a_word_of_an_earlier_live_window_with_more_used_reaches_the_hour(watch: Watch) -> None:
    """GitHub keeps two overlapping windows of one budget (observed, not documented by GitHub), both count the same
    calls, and the one that binds is the one with the most used. Production, 2026-12-24, 09 to 10 UTC (limit 7 850):
    the lowest remaining in `hub.github_budget_count` was 2 384 in the window to 09:58, while the hour's
    `remaining_min` was 4 611 of the window to 10:20. A device names the later window first (4 611 left, reset in
    1 500 s), then the earlier one, still live, with 2 384 left (reset in 300 s): the hour shows 2 384, and the
    device's row keeps the later window as before (`WORD_UPSERT`). Red before: `_merged_word` took the device's row of
    the later window for the earlier word, so the hour kept 4 611."""
    _hour(watch, 0)
    later = {**item(watch, 4611, reset_in=1500), "limit": 7850}
    report(watch, watch.shared, later)
    watch.hub.clock.advance(10)
    earlier = {**item(watch, 2384, reset_in=290), "limit": 7850}
    report(watch, watch.shared, earlier)
    assert [row[:2] for row in _hours(watch)] == [(7850, 2384)]
    assert watch.desk.rows("SELECT rate_limit, remaining FROM hub.github_budget_word") == [(7850, 4611)]
    [budget] = admin(watch).browser.get(CAPACITY, params={"hours": "1"}).json()["budgets"]
    assert budget["hours"][-1]["used"] == 7850 - 2384
    watch.hub.clock.advance(10)
    less = {**item(watch, 6000, reset_in=280), "limit": 7850}  # the earlier window, less used than the device's row
    report(watch, watch.shared, less)
    assert [row[:2] for row in _hours(watch)] == [(7850, 2384)]  # the hour keeps its most used


def test_each_report_adds_to_its_hour_and_the_view_names_peak_p95_and_margin(watch: Watch) -> None:
    _hour(watch, 0)
    # hour 1: two reports, the lower remaining and the summed counts win
    report(watch, watch.shared, item(watch, 6000, counted={"write": 10, "read": 100, "background": 40}))
    report(watch, watch.shared, item(watch, 5400, counted={"write": 5, "read": 50, "background": 20}))
    _hour(watch, 1)
    # hour 2: the peak, with a held read (a defect) and held background demand
    report(
        watch,
        watch.shared,
        item(watch, 1350, counted={"read": 900}, held={"read": 3, "background": 7}, longest={"read": 40}),
    )
    _hour(watch, 1)
    report(watch, watch.shared, item(watch, 4050, counted={"write": 2}))  # hour 3
    hours = watch.desk.rows(
        "SELECT counted_write, counted_read, counted_background, held_read, held_background, remaining_min"
        " FROM hub.github_budget_hour ORDER BY hour"
    )
    assert hours == [(15, 150, 60, 0, 0, 5400), (0, 900, 0, 3, 7, 1350), (2, 0, 0, 0, 0, 4050)]
    answer = admin(watch).browser.get(CAPACITY, params={"hours": "24"})
    assert answer.status_code == 200, answer.text
    found = answer.json()
    assert (found["hours"], found["target_share"]) == (24, capacity.TARGET_SHARE)
    [budget] = found["budgets"]
    assert (budget["identity"], budget["resource"], budget["limit"]) == ("installation:31", "core", 6750)
    shown = [(h["used"], h["share"], h["margin"], h["counted"]["read"], h["held"]) for h in budget["hours"]]
    assert shown == [
        (1350, 0.2, 5400, 150, {"write": 0, "read": 0, "background": 0}),
        (5400, 0.8, 1350, 900, {"write": 0, "read": 3, "background": 7}),
        (2700, 0.4, 4050, 0, {"write": 0, "read": 0, "background": 0}),
    ]
    summary = budget["summary"]
    assert summary["peak_hour"] == budget["hours"][1]["hour"]
    assert (summary["peak_used"], summary["peak_share"], summary["p95_used"]) == (5400, 0.8, 5400)
    assert (summary["margin_at_peak"], summary["margin_at_peak_share"]) == (1350, 0.2)
    assert (summary["hours"], summary["person_held_hours"], summary["over_target"]) == (3, 1, True)
    assert summary["held"] == {"write": 0, "read": 3, "background": 7}
    # one hour back covers only the current hour
    recent = admin(watch).browser.get(CAPACITY, params={"hours": "1"}).json()["budgets"][0]
    assert [h["used"] for h in recent["hours"]] == [2700]
    assert recent["summary"]["over_target"] is False


def test_a_change_of_the_limit_github_names_is_kept_and_shown(watch: Watch) -> None:
    """The owner's addition of 2026-12-21: the real limit GitHub names per identity is recorded over time, so a change
    of an installation's limit is visible; a report with the same limit adds nothing."""
    _hour(watch, 0)
    report(watch, watch.shared, item(watch, 6000))
    report(watch, watch.shared, item(watch, 5900))  # the same limit: no new row
    watch.hub.clock.advance(60)
    report(watch, watch.shared, {**item(watch, 9000), "limit": 12500})
    report(watch, watch.shared, {**item(watch, 9000, identity="account:7"), "limit": 5000})
    rows = watch.desk.rows("SELECT identity, rate_limit FROM hub.github_limit_change ORDER BY identity, at")
    assert rows == [("account:7", 5000), ("installation:31", 6750), ("installation:31", 12500)]
    found = admin(watch).browser.get(CAPACITY, params={"hours": "2"}).json()["budgets"]
    shown = {entry["identity"]: [change["limit"] for change in entry["limits"]] for entry in found}
    assert shown == {"account:7": [5000], "installation:31": [6750, 12500]}
    installation = next(entry for entry in found if entry["identity"] == "installation:31")
    assert installation["limit"] == 12500
    # the hour's figures are those of the one word with the highest consumption (Review 2 of 1a21641, finding 1):
    # 12500 - 9000, never 12500 against the 5900 remaining of the window of 6750
    hour = installation["hours"][-1]
    assert (hour["limit"], hour["used"], hour["margin"]) == (12500, 3500, 9000)


@pytest.mark.parametrize("together", [False, True])
@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        # GitHub raised the limit: the old window used 200 of 5000, the new one 100 of 12500
        ((5000, 4800, 600), (12500, 12400, 3000), (5000, 4800, 200, 0.04)),
        # GitHub lowered it: the old window used 500 of 12500, the new one 100 of 5000
        ((12500, 12000, 600), (5000, 4900, 3000), (12500, 12000, 500, 0.04)),
    ],
)
def test_an_hour_takes_its_consumption_from_one_word_when_the_limit_changes(
    watch: Watch,
    first: tuple[int, int, int],
    second: tuple[int, int, int],
    expected: tuple[int, int, int, float],
    together: bool,
) -> None:
    """Review 2 of 1a21641, finding 1: an hour's `used` is the limit minus the remaining of one word - the one that
    named the highest consumption -, in the upsert across reports and in the merge within one report. Red before: the
    highest limit and the lowest remaining of different windows gave 7700 for a rising limit and 7600 (over the
    target) for a falling one, though at most 500 were consumed."""
    _hour(watch, 0)
    words = [
        {**item(watch, remaining, reset_in=reset_in), "limit": limit} for limit, remaining, reset_in in (first, second)
    ]
    if together:
        report(watch, watch.shared, *words)
    else:
        for word in words:
            report(watch, watch.shared, word)
    limit, remaining, used, ratio = expected
    assert _hours(watch) == [(limit, remaining, 0, 0)]
    # the minute pairs them the same way (`store._minutes` within one report, `MINUTE_UPSERT` across reports)
    assert watch.desk.rows("SELECT rate_limit, remaining_min FROM hub.github_budget_count") == [(limit, remaining)]
    [budget] = admin(watch).browser.get(CAPACITY, params={"hours": "1"}).json()["budgets"]
    [hour] = budget["hours"]
    assert (hour["limit"], hour["used"], hour["margin"], hour["share"]) == (limit, used, remaining, ratio)
    assert budget["summary"]["over_target"] is False


def test_a_budget_named_twice_in_one_report_adds_up_as_two_reports(watch: Watch) -> None:
    """The report's minutes, hours, windows and wait counters are one statement each for all its budgets (ADR-1191,
    Review 2 of 4ac0b44: a report at the contract's maximum); one device can carry two reporters of one budget (the CI
    controller and its runner's daemon), so a budget named twice adds up as before, never failing the report."""
    _hour(watch, 0)
    first = item(watch, 5000, counted={"read": 4}, held={"read": 1}, longest={"read": 9}, sessions=[SESSION_A])
    second = item(watch, 4000, counted={"read": 6}, held={"read": 2}, longest={"read": 3}, sessions=[SESSION_B])
    answer = report(watch, watch.shared, first, second)
    assert answer.status_code == 200, answer.text
    figures = "rate_limit, remaining_min, counted_read, held_read, longest_read"
    assert watch.desk.rows(f"SELECT {figures} FROM hub.github_budget_count") == [(6750, 4000, 10, 3, 9)]
    assert watch.desk.rows(f"SELECT {figures} FROM hub.github_budget_hour") == [(6750, 4000, 10, 3, 9)]
    assert watch.desk.rows("SELECT cardinality(sessions) FROM hub.github_budget_window") == [(2,)]
    waits = watch.desk.rows("SELECT lane, waits, longest_s FROM hub.github_quota_wait WHERE identity <> 'any'")
    assert waits == [("read", 3, 9)]
    audits = watch.desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'github.quota_wait'")
    assert audits == [(2,)]  # one audit row per budget and lane of the report, as before
    assert watch.desk.rows("SELECT rate_limit FROM hub.github_limit_change") == [(6750,)]


def _hours(watch: Watch, identity: str = "installation:31") -> list[Any]:
    return watch.desk.rows(
        "SELECT rate_limit, remaining_min, counted_read, held_read FROM hub.github_budget_hour"
        " WHERE identity = %s ORDER BY hour",
        identity,
    )


def test_an_idle_reporter_s_word_of_an_ended_window_names_no_consumption_of_later_hours(watch: Watch) -> None:
    """Review 2 finding 1 of 4ac0b44: an executor keeps reporting the word of a window that ended long ago; it never
    goes into a later hour's remaining - without counts or holds it writes no hour row, with them it adds only those.
    Red before: every later hour showed `used` 4500 of 5000, share 0.9, with nothing counted."""
    _hour(watch, 0)
    old = {**item(watch, 500, counted={"read": 7}), "limit": 5000}
    report(watch, watch.shared, old)  # a live word: hour 0 shows used 4500
    _hour(watch, 2)
    idle = {**old, "counted": {**old["counted"], "read": 0}}
    report(watch, watch.shared, idle)  # two hours later, the same word of the ended window, nothing counted
    assert _hours(watch) == [(5000, 500, 7, 0)]  # no row for the idle hour
    report(
        watch, watch.shared, {**idle, "counted": {**idle["counted"], "read": 3}, "held": {**idle["held"], "read": 1}}
    )
    assert _hours(watch) == [(5000, 500, 7, 0), (5000, 5000, 3, 1)]  # counts and the hold, no consumption
    found = admin(watch).browser.get(CAPACITY, params={"hours": "24"}).json()["budgets"][0]
    assert [hour["used"] for hour in found["hours"]] == [4500, 0]
    assert (found["summary"]["hours"], found["summary"]["p95_used"]) == (2, 4500)


def test_a_live_word_replaces_the_higher_limit_an_old_word_set_in_its_hour(watch: Watch) -> None:
    """GitHub lowered the limit: an older word (its window ended before the hour) with the higher limit creates the
    hour's row first with its counts; the live word with the lower limit then sets the hour's limit and remaining, and
    a later old word adds only its counts again. Red before: the hour kept 12500 against the live 4000 remaining, so
    used, share and margin were measured against a limit GitHub no longer gave."""
    _hour(watch, 0)
    old = {**item(watch, 12000, reset_in=-600, counted={"read": 2}), "limit": 12500}
    report(watch, watch.shared, old)
    assert _hours(watch) == [(12500, 12500, 2, 0)]  # no consumption from the old word
    report(watch, watch.shared, {**item(watch, 4000, counted={"read": 3}), "limit": 5000})
    assert _hours(watch) == [(5000, 4000, 5, 0)]
    report(watch, watch.shared, old)
    assert _hours(watch) == [(5000, 4000, 7, 0)]  # the old word adds its counts, never its limit
    [budget] = admin(watch).browser.get(CAPACITY, params={"hours": "1"}).json()["budgets"]
    [hour] = budget["hours"]
    assert (hour["limit"], hour["used"], hour["margin"], hour["share"]) == (5000, 1000, 4000, 0.2)


def test_the_hub_meter_takes_an_old_word_into_no_later_hour_and_no_limit_from_a_hold(watch: Watch) -> None:
    """The same for the hub's meter: a pass with only holds carries the newest word of a window that ended; the hour
    takes the holds, not the old remaining, and no change of the limit comes from it (Review 2 findings 1 and 2)."""
    _hour(watch, 0)
    calls = github_calls.Calls()
    meter = hub_meter.Meter(calls)
    reset = int(watch.now().timestamp()) + 600
    sent(calls, HUB_APP)
    meter.reading(HUB_APP, "core", limit=5000, remaining=200, reset=reset)
    jobs.flush_hub_meter(watch.hub, meter)
    _hour(watch, 2)
    meter.held(HUB_APP, "core", lane="read", seconds=30)  # a pass of a hold alone, with the word of hour 0
    [taken] = meter.drain()
    assert (taken.remaining, taken.reset, taken.read) == (200, reset, False)
    meter.restore([taken])
    jobs.flush_hub_meter(watch.hub, meter)
    assert _hours(watch, HUB_APP) == [(5000, 200, 1, 0), (5000, 5000, 0, 1)]
    assert watch.desk.rows("SELECT rate_limit FROM hub.github_limit_change WHERE identity = %s", HUB_APP) == [(5000,)]


def test_an_idle_reporter_s_old_limit_never_alternates_with_a_live_one(watch: Watch) -> None:
    """Review 2 finding 2 of 4ac0b44: two reporters of one installation, one idle with the word of an ended window
    and another limit; only the live word's change is kept, however often both report. Red before: a row every
    report, alternating between the two limits, kept forever (E-66)."""
    _hour(watch, 0)
    ended = {**item(watch, 900, reset_in=-60), "limit": 5000}
    other, _ = watch.fleet.platform_device()
    for _ in range(5):
        report(watch, watch.shared, {**item(watch, 9000), "limit": 12500})
        report(watch, other, ended)
        watch.hub.clock.advance(10)
    rows = watch.desk.rows("SELECT rate_limit FROM hub.github_limit_change WHERE identity = 'installation:31'")
    assert rows == [(12500,)]
    found = admin(watch).browser.get(CAPACITY, params={"hours": "1"}).json()["budgets"][0]
    assert [change["limit"] for change in found["limits"]] == [12500]


def test_the_limits_of_a_budget_are_bounded_to_the_newest(watch: Watch) -> None:
    """The read of the changes of the limit is bounded (`capacity.MAX_LIMITS` per budget, the contract's `maxItems`)."""
    _hour(watch, 0)
    for number in range(capacity.MAX_LIMITS + 5):
        report(watch, watch.shared, {**item(watch, 100), "limit": 1000 + number})
        watch.hub.clock.advance(1)
    found = admin(watch).browser.get(CAPACITY, params={"hours": "1"}).json()["budgets"][0]
    limits = [change["limit"] for change in found["limits"]]
    assert limits == [1000 + number for number in range(5, capacity.MAX_LIMITS + 5)]  # the newest, oldest first


def test_only_platform_admins_read_it_and_the_hours_are_bounded(watch: Watch) -> None:
    assert watch.world.user().browser.get(CAPACITY).status_code == 403
    reader = admin(watch).browser
    assert reader.get(CAPACITY).json() == {"hours": 168, "target_share": capacity.TARGET_SHARE, "budgets": []}
    for bad in ("0", "169", "024", "-1", "x"):
        refused = reader.get(CAPACITY, params={"hours": bad}, extensions=NO_CONTRACT)
        assert refused.status_code == 400, (bad, refused.text)
    assert reader.get(CAPACITY, params={"hours": "168"}).status_code == 200


def test_the_summary_takes_the_nearest_rank_percentile() -> None:
    assert capacity.percentile([], 0.95) == 0
    assert capacity.percentile(list(range(1, 101)), 0.95) == 95
    assert capacity.percentile([7], 0.95) == 7
    assert capacity.share(1, 0) == 0.0


def _waits(watch: Watch) -> list[Any]:
    return watch.desk.rows("SELECT identity, resource, lane, waits, longest_s FROM hub.github_quota_wait ORDER BY lane")


def test_every_hold_of_a_report_is_a_recorded_defect(watch: Watch, tmp_path: Path) -> None:
    held = {"write": 1, "read": 2, "background": 5}
    longest = {"write": 30, "read": 12, "background": 900}
    assert report(watch, watch.shared, item(watch, 900, held=held, longest=longest)).status_code == 200
    assert report(watch, watch.shared, item(watch, 900, held={"read": 1}, longest={"read": 50})).status_code == 200
    assert report(watch, watch.shared, item(watch, 900, identity="account:7")).status_code == 200  # no hold
    assert _waits(watch) == [
        ("installation:31", "core", "background", 5, 900),
        ("installation:31", "core", "read", 3, 50),
        ("installation:31", "core", "write", 1, 30),
    ]
    rows = watch.desk.rows(
        "SELECT actor_kind, device_id::text, target_kind, target_id, detail FROM hub.audit"
        " WHERE action = 'github.quota_wait' ORDER BY seq"
    )
    device = str(watch.shared.id)
    # every lane is a defect (ADR-1914 section 1): background holds delay auto-merge and the outcomes, so they are
    # audited too - red before review finding 2, when only write and read got a row
    assert [row[:4] for row in rows] == [("device", device, "github_budget", "installation:31.core")] * 4
    assert [row[4] for row in rows] == [
        {
            "source": "budget",
            "lane": "write",
            "identity": "installation:31",
            "resource": "core",
            "held": 1,
            "seconds": 30,
        },
        {
            "source": "budget",
            "lane": "read",
            "identity": "installation:31",
            "resource": "core",
            "held": 2,
            "seconds": 12,
        },
        {
            "source": "budget",
            "lane": "background",
            "identity": "installation:31",
            "resource": "core",
            "held": 5,
            "seconds": 900,
        },
        {
            "source": "budget",
            "lane": "read",
            "identity": "installation:31",
            "resource": "core",
            "held": 1,
            "seconds": 50,
        },
    ]
    with watch.hub.pool.connection() as connection:
        written = textfile.write(connection, tmp_path, watch.now().timestamp()).read_text(encoding="utf-8")
    metric = "agent_hub_github_quota_waits_total"
    assert f'{metric}{{identity="installation:31",resource="core",lane="read"}} 3' in written
    assert f'{metric}{{identity="installation:31",resource="core",lane="background"}} 5' in written
    # a budget without a wait and the operations have a zero line, so the first wait is an increase
    assert f'{metric}{{identity="account:7",resource="core",lane="write"}} 0' in written
    assert f'{metric}{{identity="any",resource="any",lane="operation"}} 0' in written
    assert metric not in textfile.render(Sizes(1, ()), 1, 0.0)


HUB_APP = "installation:6080269"


def test_the_hub_s_own_clients_reach_the_capacity_view_and_every_hold_of_theirs_is_a_defect(
    watch: Watch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1914 section 2a (review finding 1): the pull reader's and the merge writer's installation appears in
    `GET /v1/platform/github-capacity` with GitHub's limit, the counted and held requests of its lanes and its margin,
    and each hold writes the audit row with `source: hub`, the counter and the textfile line the alert fires on. Red
    before: the hub's own clients were measured nowhere, so a throttled reader made auto-merge wait unseen."""
    calls = github_calls.Calls()
    meter = hub_meter.Meter(calls)
    monkeypatch.setattr(hub_meter, "METER", meter)
    _hour(watch, 0)
    reset = int(watch.now().timestamp()) + 1800
    for remaining in (4000, 3900, 3800):
        sent(calls, HUB_APP, "graphql")
        meter.reading(HUB_APP, "graphql", limit=5000, remaining=remaining, reset=reset)
    meter.held(HUB_APP, "graphql", lane="read", seconds=600)
    meter.held(HUB_APP, "graphql", lane="read", seconds=900)
    sent(calls, HUB_APP, "core", "write")
    meter.reading(HUB_APP, "core", limit=15000, remaining=14990, reset=reset)
    meter.held("installation:9", "core", lane="read", seconds=30)  # held before GitHub named any limit
    assert jobs.flush_hub_meter(watch.hub, meter) == 3
    assert jobs.flush_hub_meter(watch.hub, meter) == 0  # nothing new: the next pass writes nothing
    found = admin(watch).browser.get(CAPACITY, params={"hours": "1"}).json()["budgets"]
    shown = {(entry["identity"], entry["resource"]): entry for entry in found}
    assert set(shown) == {(HUB_APP, "core"), (HUB_APP, "graphql")}  # no hour row without a limit GitHub named
    [hour] = shown[(HUB_APP, "graphql")]["hours"]
    assert (hour["limit"], hour["used"], hour["margin"]) == (5000, 1200, 3800)
    assert (hour["counted"], hour["held"]) == (
        {"write": 0, "read": 3, "background": 0},
        {"write": 0, "read": 2, "background": 0},
    )
    assert hour["longest"]["read"] == 900
    assert shown[(HUB_APP, "graphql")]["summary"]["person_held_hours"] == 1
    assert shown[(HUB_APP, "core")]["hours"][0]["counted"]["write"] == 1
    assert sorted(_waits(watch)) == [(HUB_APP, "graphql", "read", 2, 900), ("installation:9", "core", "read", 1, 30)]
    rows = watch.desk.rows(
        "SELECT actor_kind, actor_id, device_id, target_id, detail FROM hub.audit"
        " WHERE action = 'github.quota_wait' ORDER BY seq"
    )
    assert [row[:4] for row in rows] == [
        ("hub", None, None, f"{HUB_APP}.graphql"),
        ("hub", None, None, "installation:9.core"),
    ]
    assert rows[0][4] == {
        "source": "hub",
        "lane": "read",
        "identity": HUB_APP,
        "resource": "graphql",
        "held": 2,
        "seconds": 900,
    }
    with watch.hub.pool.connection() as connection:
        written = textfile.write(connection, tmp_path, watch.now().timestamp()).read_text(encoding="utf-8")
    metric = "agent_hub_github_quota_waits_total"
    assert f'{metric}{{identity="{HUB_APP}",resource="graphql",lane="read"}} 2' in written
    # a hub identity without a wait yet has its zero line, so its first wait is an increase
    assert f'{metric}{{identity="{HUB_APP}",resource="core",lane="write"}} 0' in written


def test_the_hub_s_own_requests_never_change_the_executors_view_or_floors(watch: Watch) -> None:
    """Review finding 1 of 344b5f8: for an installation the hub and the executors share, a pass of the hub's meter adds
    to the hour (the capacity view) but never to the minute rows the executors' view reads, so the rates, floors and
    holds the hub hands the executors - and `GET /v1/platform/github-budgets` - stay theirs. Red before, when
    `record_hub` wrote the minute rows too."""
    _hour(watch, 0)
    report(watch, watch.shared, item(watch, 5000, counted={"read": 40, "background": 20}))
    with watch.hub.pool.connection() as connection:
        before = store.views(connection, watch.now())
    minutes = watch.desk.rows("SELECT * FROM hub.github_budget_count ORDER BY identity, resource, minute")
    shown_before = admin(watch).browser.get("/v1/platform/github-budgets").json()["budgets"]
    calls = github_calls.Calls()
    meter = hub_meter.Meter(calls)
    reset = int(watch.now().timestamp()) + 1800
    sent(calls, "installation:31", times=500)
    meter.reading("installation:31", "core", limit=6750, remaining=4000, reset=reset)
    for _ in range(30):
        meter.held("installation:31", "core", lane="read", seconds=60)
    assert jobs.flush_hub_meter(watch.hub, meter) == 1
    with watch.hub.pool.connection() as connection:
        after = store.views(connection, watch.now())
    assert after == before  # rates, floors, held, person_held and the alarms: unchanged
    assert [(found.floors, found.held, found.person_held) for found in after] == [
        (found.floors, found.held, found.person_held) for found in before
    ]
    assert watch.desk.rows("SELECT * FROM hub.github_budget_count ORDER BY identity, resource, minute") == minutes
    assert admin(watch).browser.get("/v1/platform/github-budgets").json()["budgets"] == shown_before
    assert shown_before[0]["held"] == {"write": 0, "read": 0, "background": 0}
    # the hour holds both: the executors' 40 reads and the hub's 500, the hub's 30 held reads, GitHub's lower remaining
    hour = watch.desk.rows(
        "SELECT counted_read, held_read, remaining_min FROM hub.github_budget_hour WHERE identity = 'installation:31'"
    )
    assert hour == [(540, 30, 4000)]


def test_a_failed_write_of_the_hub_meter_keeps_its_figures_for_the_next_pass() -> None:
    """`Meter.restore` puts back everything a failed pass drained - the counted requests, by going back to S0's counts
    of the last pass that wrote, as well as the holds - and later requests add to what came back."""
    calls = github_calls.Calls()
    meter = hub_meter.Meter(calls)
    sent(calls, HUB_APP, lane="write")
    sent(calls, HUB_APP)
    meter.reading(HUB_APP, "core", limit=5000, remaining=3990, reset=200)
    meter.held(HUB_APP, "core", lane="write", seconds=5)

    class Broken:
        """A context whose database does not answer."""

        pool = None

    with pytest.raises(AttributeError):
        jobs.flush_hub_meter(Broken(), meter)
    sent(calls, HUB_APP)  # after it
    meter.reading(HUB_APP, "core", limit=5000, remaining=3980, reset=200)
    [kept] = meter.drain()
    assert (dict(kept.held), dict(kept.longest)) == ({"write": 1}, {"write": 5})
    assert dict(kept.counted) == {"write": 1, "read": 2}  # the restored one and the later one add up
    assert (kept.remaining, kept.read) == (3980, True)


ENDED = 10_000.0
"""A time after every reset of the two tests below: their earlier windows have ended, so they change nothing (a word
of an earlier window that is still live and shows more used binds:
`test_the_meter_keeps_the_word_of_the_binding_one_of_two_live_windows`)."""


def test_the_meter_keeps_github_s_newest_word_and_names_only_installations() -> None:
    calls = github_calls.Calls()
    meter = hub_meter.Meter(calls, wall=lambda: ENDED)
    sent(calls, HUB_APP)
    meter.reading(HUB_APP, "core", limit=5000, remaining=10, reset=200)
    meter.reading(HUB_APP, "core", limit=5000, remaining=50, reset=100)  # an earlier window that ended
    meter.reading(HUB_APP, "core", limit=5000, remaining=20, reset=200)  # higher, same
    meter.reading(None, "core", limit=5000, remaining=1, reset=300)  # no identity
    meter.held(HUB_APP, "core", lane="other", seconds=5)  # no lane
    [taken] = meter.drain()
    assert (taken.remaining, taken.reset, dict(taken.counted), dict(taken.held)) == (10, 200, {"read": 1}, {})
    meter.reading(HUB_APP, "core", limit=None, remaining=None, reset=None)
    [again] = meter.drain()
    assert (again.limit, again.remaining, again.counted) == (5000, 10, {})  # the word stays, the counts start again


def test_the_meter_keeps_limit_and_remaining_of_one_answer() -> None:
    """Review 2 of 0070dd5: the meter took the limit of every answer and the remaining only of the same or a later
    window, so a late answer of an earlier window with another limit paired its limit with the newer remaining (5 000
    with 59 left: an hour `used` 4 941 instead of 101, and limit changes 5 000 -> 60 -> 5 000 kept forever). Red
    before. The earlier windows here have ended (`ENDED`)."""
    meter = hub_meter.Meter(github_calls.Calls(), wall=lambda: ENDED)
    meter.reading(HUB_APP, "core", limit=5000, remaining=4900, reset=1000)
    meter.reading(HUB_APP, "core", limit=60, remaining=59, reset=3400)  # a later window: its whole word
    meter.reading(HUB_APP, "core", limit=5000, remaining=4899, reset=1000)  # late, of the earlier window: nothing
    [taken] = meter.drain()
    assert (taken.limit, taken.remaining, taken.reset) == (60, 59, 3400)
    later = hub_meter.Meter(github_calls.Calls(), wall=lambda: ENDED)
    later.reading(HUB_APP, "core", limit=15000, remaining=14990, reset=3600)
    later.reading(HUB_APP, "core", limit=5000, remaining=100, reset=1800)  # an earlier window that ended: nothing
    later.reading(HUB_APP, "core", limit=15000, remaining=14995, reset=3600)  # less used in the window: nothing
    later.reading(HUB_APP, "core", limit=15100, remaining=15080, reset=3600)  # a raise in the window, more used
    later.reading(HUB_APP, "core", limit=None, remaining=10, reset=3600)  # no whole word: nothing
    [word] = later.drain()
    assert (word.limit, word.remaining, word.reset) == (15100, 15080, 3600)


def test_the_meter_keeps_the_word_of_the_binding_one_of_two_live_windows() -> None:
    """GitHub keeps two overlapping windows of one budget (observed, not documented by GitHub), both count the same
    calls, and its answers name either in turn; the one that binds is the one with the most used (the recorded figures
    of 2026-12-24: 2 384 left in the window to 09:58, 4 611 in the window to 10:20). While both windows are live, a word
    of the other window replaces the meter's word only when it shows more used, in either order; once the kept word's
    window ended, a later window replaces it as before. Red before: a word of an earlier window changed nothing, and
    every later one replaced the word, so a pass named the window to 10:20 with 4 611 left."""
    now = [1000.0]
    meter = hub_meter.Meter(github_calls.Calls(), wall=lambda: now[0])
    meter.reading(HUB_APP, "core", limit=7850, remaining=4611, reset=2500)  # the later window
    meter.reading(HUB_APP, "core", limit=7850, remaining=2384, reset=1300)  # the earlier one, live, more used
    [taken] = meter.drain()
    assert (taken.limit, taken.remaining, taken.reset) == (7850, 2384, 1300)
    meter.reading(HUB_APP, "core", limit=7850, remaining=4600, reset=2500)  # the later window, less used: nothing
    meter.reading(HUB_APP, "core", limit=7850, remaining=6000, reset=1250)  # an earlier one, less used: nothing
    [kept] = meter.drain()
    assert (kept.remaining, kept.reset) == (2384, 1300)
    meter.reading(HUB_APP, "core", limit=7850, remaining=2300, reset=2500)  # the later window, more used: it binds
    [moved] = meter.drain()
    assert (moved.remaining, moved.reset) == (2300, 2500)
    meter.reading(HUB_APP, "core", limit=7850, remaining=2000, reset=900)  # a window that ended: nothing
    [same] = meter.drain()
    assert (same.remaining, same.reset) == (2300, 2500)
    now[0] = 2600.0
    meter.reading(HUB_APP, "core", limit=7850, remaining=7800, reset=4100)  # the kept window ended: as before
    [after] = meter.drain()
    assert (after.remaining, after.reset) == (7800, 4100)


def test_a_401_names_no_word_of_the_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of 0070dd5: GitHub did not accept the credential of a `401`, and its rate headers may be the
    per-address bucket's (limit 60); taken as the credential's word they set a false limit. Red before."""
    meter = hub_meter.Meter(github_calls.Calls())
    monkeypatch.setattr(hub_meter, "METER", meter)
    ours = {"x-ratelimit-limit": "5000", "x-ratelimit-remaining": "4900", "x-ratelimit-reset": "1000"}
    meter.headers(HUB_APP, ours, default="core", status=200)
    bad = {"x-ratelimit-limit": "60", "x-ratelimit-remaining": "59", "x-ratelimit-reset": "3400"}
    meter.headers(HUB_APP, bad, default="core", status=401)
    hub_meter.measure(HUB_APP, 401, bad, lane="read", resource="core", now=0.0)  # the synchronous clients' path
    [taken] = meter.drain()
    assert (taken.limit, taken.remaining, taken.reset, dict(taken.held)) == (5000, 4900, 1000, {})


def test_the_meter_counts_no_request_and_takes_the_counted_ones_from_s0() -> None:
    """The owner's rule of 2026-12-22 (one counter per fact): the meter's counted requests are exactly ADR-2032 S0's
    `counted` ones of the credential since the last pass - a `304` and a refusal for GitHub's rate limit count in
    neither, a request with the App's JWT counts for the App's own bucket under `core`, the merge writer's in `write`,
    and a meter counts from its start. Red before: every client counted into the meter as well (a second count of the
    same requests, which counted a rate-limit refusal that S0 does not)."""
    calls = github_calls.Calls()
    sent(calls, "installation:31", times=7)  # before the meter: not its
    meter = hub_meter.Meter(calls)
    sent(calls, "installation:31", "graphql", times=2)
    sent(calls, "installation:31", lane="write")
    refused = httpx.Request("GET", "https://api.github.test/repos/o/n", extensions=github_calls.identified(HUB_APP))
    calls.count(github_calls.READER, refused, "rate_limited")
    calls.count(github_calls.READER, refused, "not_modified")
    minted = httpx.Request(
        "POST",
        "https://api.github.test/app/installations/31/access_tokens",
        extensions=github_calls.identified("app:9"),
    )
    calls.count(github_calls.INSTALLATION, minted, "ok")
    taken = {(item.identity, item.resource): dict(item.counted) for item in meter.drain()}
    assert taken == {
        (HUB_APP, "core"): {},  # its `304` only, which the breakdown keeps (`Taken.calls`)
        ("app:9", "core"): {"read": 1},
        ("installation:31", "core"): {"write": 1},
        ("installation:31", "graphql"): {"read": 2},
    }
    assert meter.drain() == []  # nothing new
    assert hub_meter.identity_of(77) == "installation:77"
    assert [hub_meter.identity_of(value) for value in (0, "07", "x", None, "1" * 21)] == [None] * 5
    assert hub_meter.resource_of("graphql", "core") == "graphql"
    assert [hub_meter.resource_of(value, "core") for value in (None, "", "Core", "a" * 33)] == ["core"] * 4
