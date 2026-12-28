"""U-HUB-contexts (ADR-608, amendment of 2026-12-12): every open task with a linked pull request in a conflict has its
current conflict told within a bound, or the hub shows and audits why not (`agent_hub.contexts.watch`).

Red on the old state (each test names the cause it reproduces):

- cause b/c: an idle or suspended session was left to the branch keeper's round alone, and the hub never ordered the
  watch to tell a conflict that stayed untold - a kept notice of an older key waited without end (`tell`);
- cause a: a link the device could not read was reported a bare `checking`, so nobody saw why (`reason`);
- the bound: nothing showed or audited a conflict that stayed untold, or a link nobody read (`untold`, the job);
- cause d: the link of a pull request belongs to the task that opened it, and once that task was closed nobody watched
  the pull request, also while another open task worked on it (`hub.pr_involvement`).
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.attention import store as attention_store
from agent_hub.contexts import jobs
from agent_hub.contexts import watch as hub_watch
from agent_hub.crypto import context
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.notifications import signals as notification_signals
from agent_hub.sessions.effects import Effects
from agent_hub.stream import publish
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints, error
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG, sealed
from tests.platform.hub.contexts.test_pr_links import link as person_link
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_watch import (
    KEY,
    NEWER,
    NOTICE,
    answer,
    checkpoints_wg,
    failed,
    item,
    links,
    report,
    scene,
    state,
    watched,
)
from tests.platform.hub.tasks.support import audit_rows

pytestmark = without_auto_fix
"""The conflict watch as ADR-608 specifies it: auto-fix off (ADR-1088 section 1; `tests.platform.hub.autofix`)."""

NEWEST = "E" * 42 + "w"
LATER = "F" * 42 + "A"


def online(checkpoints: Checkpoints, *, connected: bool = True) -> None:
    """The scene's device is connected now (or disconnected): the hub's own fact of its presence."""
    desk, device = checkpoints.outbox.desk, checkpoints.outbox.device.id
    now = checkpoints.outbox.hub.clock()
    desk.execute(
        "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
        " VALUES (%s, 'hub-1', %s, %s) ON CONFLICT (device_id)"
        " DO UPDATE SET last_heartbeat_at = EXCLUDED.last_heartbeat_at, disconnected_at = NULL",
        device,
        now,
        now,
    )
    if not connected:
        desk.execute("UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s", now, device)


def later(checkpoints: Checkpoints, seconds: int) -> None:
    """Time passes while the device stays connected."""
    checkpoints.outbox.hub.clock.advance(seconds)
    online(checkpoints)


def tell(checkpoints: Checkpoints) -> bool:
    [entry] = watched(checkpoints)["items"]
    return bool(entry["tell"])


def untold(checkpoints: Checkpoints) -> Any:
    [row] = links(checkpoints)
    return row["untold"]


def test_an_untold_conflict_is_ordered_told_by_the_watch(checkpoints: Checkpoints) -> None:
    """Causes b and c: the device left an idle or suspended session to the branch keeper's round, whose failures the
    hub never learned of, and relayed a kept notice only while the round read the very key it names - a key `develop`
    replaces within minutes. Now the hub orders the conflict told (`tell`) once it is untold for `TELL_AFTER_S`, or at
    once while a notice waits for it; a told or settled conflict is never ordered."""
    _task, session = scene(checkpoints)
    hub = checkpoints.outbox.hub
    assert report(checkpoints, item(reason="keeper")) == (200, {"items": [answer()]})
    assert tell(checkpoints) is False  # the keeper's round has its two ticks first
    hub.clock.advance(hub_watch.TELL_AFTER_S - 2)  # `report` advances one second itself
    assert report(checkpoints, item(reason="keeper"))[0] == 200  # the same key keeps its time
    assert tell(checkpoints) is False
    hub.clock.advance(1)
    assert tell(checkpoints) is True
    # a newer key of a conflict nobody was told of (the base moved) keeps its time (review 2, defect 1), and
    # `conflict_since` spans both
    since = links(checkpoints)[0]["watch"]["conflict_since"]
    assert report(checkpoints, item(key=NEWER))[0] == 200
    assert tell(checkpoints) is True
    assert links(checkpoints)[0]["watch"]["conflict_since"] == since
    # told: never ordered again for this key
    assert report(checkpoints, item(key=NEWER, told_session_id=session)) == (200, {"items": [answer("told")]})
    assert tell(checkpoints) is False
    hub.clock.advance(hub_watch.TELL_AFTER_S)
    assert tell(checkpoints) is False
    # the first key after a told one starts the time anew
    assert report(checkpoints, item(key=LATER))[0] == 200
    assert tell(checkpoints) is False
    hub.clock.advance(hub_watch.TELL_AFTER_S)
    assert tell(checkpoints) is True
    assert report(checkpoints, item(key=LATER, told_session_id=session)) == (200, {"items": [answer("told")]})
    assert tell(checkpoints) is False
    # a notice waits for the link (the session ended, the hub started the next one, which is idle now): ordered at once
    desk = checkpoints.outbox.desk
    state(checkpoints, session, "stopped")
    assert report(checkpoints, item(key=NEWEST, notice=NOTICE)) == (200, {"items": [answer("started")]})
    [(started,)] = desk.rows("SELECT id::text FROM hub.session WHERE task_id = %s AND id <> %s", _task, session)
    desk.execute(
        "UPDATE hub.session SET device_id = %s, state = 'idle' WHERE id = %s", checkpoints.outbox.device.id, started
    )
    assert tell(checkpoints) is True
    assert report(checkpoints, item("clean"))[0] == 200
    assert tell(checkpoints) is False


def test_a_moving_base_does_not_defer_tell_or_untold(checkpoints: Checkpoints) -> None:
    """Review 2, defect 1: the conflict key binds the base tip, so every commit to `develop` gave the conflict a new
    key, and each new key restarted `conflict_at`, from which `tell` and `untold` count: a conflict nobody was ever
    told of was never ordered told, never `untold` and never audited. A newer key of a conflict nobody was told of
    keeps the time now, so with a new key every four minutes the conflict is ordered told after `TELL_AFTER_S` and is
    `untold` after `BOUND_S`, counted from its first report."""
    hub = checkpoints.outbox.hub
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(device_online_seconds=120))
    online(checkpoints)
    scene(checkpoints)
    keys = [letter * 42 + "A" for letter in "GHIJKLMN"]
    assert report(checkpoints, item(key=keys[0], reason="keeper"))[0] == 200
    first = format_time(hub.clock())
    told = untold_at = None
    for step, key in enumerate(keys[1:], start=1):
        later(checkpoints, 240)  # `develop` moved: a new key
        assert report(checkpoints, item(key=key, reason="keeper"))[0] == 200
        online(checkpoints)
        elapsed = step * 241
        if told is None and tell(checkpoints):
            told = elapsed
        if untold_at is None and untold(checkpoints) is not None:
            untold_at = elapsed
    assert told is not None  # ordered told once 300 s had passed, not later than the next key
    assert hub_watch.TELL_AFTER_S <= told < hub_watch.TELL_AFTER_S + 241
    assert untold_at is not None
    assert hub_watch.BOUND_S <= untold_at < hub_watch.BOUND_S + 241
    assert untold(checkpoints) == {"since": first, "basis": "conflict", "reason": "keeper"}
    assert jobs.pr_watch_untold(context) == 1


def test_the_device_says_why_it_did_not_read_or_tell(checkpoints: Checkpoints) -> None:
    """Cause a: a link the device could not read was a bare `checking` (no person who still writes, no identity, not
    connected, a repository outside the workgroup's list, the quota, GitHub's refusal); now its report carries the
    reason, which the hub keeps with the state until a report settles it; a reason with a settled state is refused."""
    desk = checkpoints.outbox.desk
    _task, _session = scene(checkpoints)

    def kept() -> list[tuple[Any, ...]]:
        return desk.rows("SELECT state, reason FROM hub.pr_link_watch")

    assert report(checkpoints, item("checking", reason="identity"))[0] == 200
    assert kept() == [("checking", "identity")]
    assert report(checkpoints, item(reason="waiting"))[0] == 200
    assert kept() == [("conflict", "waiting")]
    assert report(checkpoints, item("checking", reason="pending"))[0] == 200  # the conflict stays, with the reason
    assert kept() == [("conflict", "pending")]
    assert report(checkpoints, item())[0] == 200  # no reason given: none kept
    assert kept() == [("conflict", None)]
    assert report(checkpoints, item("clean"))[0] == 200
    assert kept() == [("clean", None)]
    for state_ in ("clean", "merged", "closed"):
        assert report(checkpoints, item(state_, reason="pending")) == (
            400,
            {"error": "request_invalid", "detail": {"pointers": ["/items/0/reason"]}},
        )
    assert report(checkpoints, item("checking", reason="nonsense"), extensions=NOT_CONTRACT)[0] == 400
    assert kept() == [("clean", None)]


def test_a_link_past_the_bound_shows_why_it_is_untold(checkpoints: Checkpoints) -> None:
    """The bound: a link of an open task whose current conflict no session of the task was told of, or that no report
    read, for `BOUND_S`, is `untold` with the hub's reason before the device's - shown in the list and the single
    read; within the bound, told, or settled and read, it is not."""
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    online(checkpoints)
    _task, session = scene(checkpoints)
    linked = links(checkpoints)[0]["created_at"]
    assert untold(checkpoints) is None
    later(checkpoints, hub_watch.BOUND_S)
    assert untold(checkpoints) == {"since": linked, "basis": "linked", "reason": "unreported"}  # never reported at all
    assert report(checkpoints, item("checking", reason="identity"))[0] == 200
    online(checkpoints)
    first = links(checkpoints)[0]["watch"]["checked_at"]
    assert untold(checkpoints) is None
    later(checkpoints, hub_watch.BOUND_S)
    assert untold(checkpoints) == {"since": first, "basis": "read", "reason": "identity"}  # read by no report since
    assert report(checkpoints, item("checking"))[0] == 200
    online(checkpoints)
    assert untold(checkpoints) == {"since": first, "basis": "read", "reason": "unread"}
    # a conflict counts from the first report of its key
    assert report(checkpoints, item(reason="keeper"))[0] == 200
    online(checkpoints)
    conflict_at = format_time(hub.clock())
    assert untold(checkpoints) is None
    later(checkpoints, hub_watch.BOUND_S)
    assert untold(checkpoints) == {"since": conflict_at, "basis": "conflict", "reason": "keeper"}
    assert report(checkpoints, item())[0] == 200
    online(checkpoints)
    assert untold(checkpoints) == {"since": conflict_at, "basis": "conflict", "reason": "untold"}
    path = f"/v1/workgroups/{checkpoints.outbox.desk.wg}/pr-links/1/{TAG}"
    assert error(checkpoints.scene.reader.browser.get(path))[1]["untold"] == untold(checkpoints)
    # the hub's own facts first: the session ended, its device is away, it is on no device
    state(checkpoints, session, "failed")
    assert untold(checkpoints)["reason"] == "session_ended"
    state(checkpoints, session, "working")
    online(checkpoints, connected=False)
    assert untold(checkpoints)["reason"] == "device_away"
    online(checkpoints)
    desk.execute("UPDATE hub.session SET device_id = NULL WHERE id = %s", session)
    assert untold(checkpoints)["reason"] == "unplaced"
    desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", checkpoints.outbox.device.id, session)
    # told: none
    assert report(checkpoints, item(told_session_id=session))[0] == 200
    later(checkpoints, hub_watch.BOUND_S)
    assert untold(checkpoints) is None
    # read clean: none within the bound, `unread` past it
    assert report(checkpoints, item("clean"))[0] == 200
    online(checkpoints)
    assert untold(checkpoints) is None
    later(checkpoints, hub_watch.BOUND_S)
    assert untold(checkpoints)["reason"] == "unread"
    # a closed task's link is no task's work any more: none
    closed = checkpoints.scene.writer.browser.post(f"/v1/tasks/{_task}/close", json={})
    assert closed.status_code == 200, closed.text
    assert untold(checkpoints) is None


def test_the_hub_reasons_without_any_session_or_body(checkpoints: Checkpoints) -> None:
    """Review 2, defect 6: the hub's reasons `unsealed` and `no_session`, reached through the routes and read from
    the link list: a device link an older runner registered without a sealed body (no device can open it), and a
    person's link on a task that has no main session (a captured task nobody started)."""
    writer = checkpoints.scene.writer
    online(checkpoints)
    _task, session = scene(checkpoints)
    assert device_link(checkpoints, session, tag=OTHER)[0] == 200  # an older runner: no sealed body
    bare = checkpoints.scene.new_task()  # as the tasks area stores a captured task: no session
    person = context.pr_link_tag(context.pr_link_key(WK), "example-org/example-repo", 99)
    body = sealed(bare, f"user:{writer.id}", tag=person)
    assert person_link(checkpoints, bare, tag=person, sealed=body)[0] == 201
    later(checkpoints, hub_watch.BOUND_S)
    reasons = {row["tag"]: (row["untold"] or {}).get("reason") for row in links(checkpoints)}
    assert reasons == {TAG: "unreported", OTHER: "unsealed", person: "no_session"}
    assert hub_watch.untold(None, UUID(int=0), [], now=None, online_seconds=60) == {}  # type: ignore[arg-type]
    assert set(hub_watch.DEVICE_REASONS).isdisjoint(hub_watch.HUB_REASONS)


@pytest.fixture
def online_scene(checkpoints: Checkpoints) -> tuple[str, str]:
    """The device connected and a task with a working session and its device link, seeded before the test's call as
    marked fixture setup (`tests/platform/hub/statement_budget.py`): a slow seed statement of the test's own is
    reported with the test; one of the link's request, which the hub owns, still fails."""
    with statement_budget.fixture_setup("online_scene"):
        online(checkpoints)
        return scene(checkpoints)


def test_the_job_audits_each_untold_link_once_per_reason(
    checkpoints: Checkpoints, online_scene: tuple[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    """The bound also holds where no device reports any more: the job `contexts.pr_watch_untold` audits a link past
    the bound on its task (`pr.conflict {epoch, event: untold, reason}`, actor the hub) once per reason since the time
    it counts from - so the task and its owner see why no session was told, and since when."""
    caplog.set_level("INFO", logger="agent_hub.contexts")
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    job = jobs.JOBS[1]
    assert (job.name, job.interval_seconds, job.run) == ("contexts.pr_watch_untold", 60.0, jobs.pr_watch_untold)
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(device_online_seconds=120))
    task, session = online_scene
    assert report(checkpoints, item(reason="waiting"))[0] == 200
    online(checkpoints)
    assert jobs.pr_watch_untold(context) == 0  # within the bound
    later(checkpoints, hub_watch.BOUND_S)
    assert jobs.pr_watch_untold(context) == 1
    assert jobs.pr_watch_untold(context) == 0  # once per reason
    assert caplog.messages == ["contexts.pr_watch_untold audited=1"]
    state(checkpoints, session, "failed")  # another reason: audited once more
    assert jobs.pr_watch_untold(context) == 1
    assert jobs.pr_watch_untold(context) == 0
    rows = [row for row in audit_rows(desk, "pr.conflict") if row[3]["event"] == "untold"]
    assert [(row[0], row[1], row[2], row[3]) for row in rows] == [
        ("hub", None, TAG, {"epoch": 1, "event": "untold", "reason": "waiting"}),
        ("hub", None, TAG, {"epoch": 1, "event": "untold", "reason": "session_ended"}),
    ]
    assert desk.rows(
        "SELECT DISTINCT task_id::text FROM hub.audit WHERE action = 'pr.conflict' AND detail ->> 'event' = 'untold'"
    ) == [(task,)]
    # a newer key of the conflict nobody was told of is the same untold time: its reason is not audited again
    state(checkpoints, session, "working")
    assert report(checkpoints, item(key=NEWER, reason="waiting"))[0] == 200
    later(checkpoints, hub_watch.BOUND_S)
    assert jobs.pr_watch_untold(context) == 0
    # once told, a newer conflict counts anew: the same reason is audited again for it
    assert report(checkpoints, item(key=NEWER, told_session_id=session))[0] == 200
    assert report(checkpoints, item(key=NEWEST, reason="waiting"))[0] == 200
    later(checkpoints, hub_watch.BOUND_S)
    assert jobs.pr_watch_untold(context) == 1


def test_a_link_the_scan_finds_audited_is_neither_locked_nor_audited_again(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 section 4 (develop 82805c81: 403 durable commits of row locks in every pass after the first over 401
    links): the scan leaves out a link whose reason is audited already, so the pass neither re-reads nor locks it; a
    link another pass audits between the scan and the link's own transaction is found audited under the audit lock and
    audited once all the same."""
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(device_online_seconds=120))
    online(checkpoints)
    _task, _session = scene(checkpoints)
    assert report(checkpoints, item(reason="waiting"))[0] == 200
    online(checkpoints)
    later(checkpoints, hub_watch.BOUND_S)
    scan, reread = hub_watch.untold_scan, hub_watch._reread
    reread_links: list[Any] = []

    def counted(connection: Any, scanned: Any, **options: Any) -> Any:
        reread_links.extend(scanned)
        return reread(connection, scanned, **options)

    def scan_then_other_pass(connection: Any, **options: Any) -> Any:
        links_, tasks = scan(connection, **options)
        for link in links_:  # another pass audits the link right after this scan, before its own transaction
            with hub.pool.connection() as other, other.transaction():
                assert hub_watch.untold_link(other, link, effects=Effects(), **options) is not None
        return links_, tasks

    monkeypatch.setattr(hub_watch, "_reread", counted)
    monkeypatch.setattr(hub_watch, "untold_scan", scan_then_other_pass)
    assert jobs.pr_watch_untold(context) == 0  # the other pass audited it: found under the lock, not audited twice
    assert len(reread_links) == 2  # the other pass's re-read and this pass's
    monkeypatch.setattr(hub_watch, "untold_scan", scan)
    assert jobs.pr_watch_untold(context) == 0
    assert len(reread_links) == 2  # the next pass found it audited in its scan: no re-read, no lock
    rows = [row for row in audit_rows(desk, "pr.conflict") if row[3]["event"] == "untold"]
    assert [row[3] for row in rows] == [{"epoch": 1, "event": "untold", "reason": "waiting"}]


def test_an_untold_link_is_the_tasks_attention_and_its_owner_is_notified(checkpoints: Checkpoints) -> None:
    """Goal 2 of the amendment: why a conflict cannot be told is shown to the task and its owner. An idle task with a
    link past the bound is `blocked/conflict_untold` (the record the web shows on the task) once the job ran, and the
    existing `task.attention` notification reaches its owner - once for the occasion; told, the record leaves it. A
    working task keeps its record (its session takes the notice at its next step). The involvement read that `pr
    show` reads carries `untold` like the other link reads."""
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(device_online_seconds=120))
    online(checkpoints)
    task, session = scene(checkpoints)

    def record() -> tuple[Any, ...]:
        [found] = desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task)
        return found

    def notified() -> list[tuple[Any, ...]]:
        notification_signals.wait()  # the notification subscribers' worker wrote what the signals asked for
        return desk.rows(
            "SELECT kind, ref, recipient_id::text FROM hub.notification WHERE task_id = %s ORDER BY created_at", task
        )

    notification_signals.bind(hub.app.state.hub)  # the existing notification path, as the running hub binds it
    try:
        _untold_task(checkpoints, context, (task, session), record, notified)
    finally:
        notification_signals.bind(None)


def _untold_task(checkpoints: Checkpoints, context: Any, scene_: tuple[str, str], record: Any, notified: Any) -> None:
    desk = checkpoints.outbox.desk
    task, session = scene_
    assert report(checkpoints, item(reason="in_turn"))[0] == 200
    later(checkpoints, hub_watch.BOUND_S)
    jobs.pr_watch_untold(context)
    assert record()[0] == "working"  # in a turn: its session takes the notice at its next step
    assert notified() == []
    involvement = f"/v1/workgroups/{desk.wg}/pr-involvement/1/{TAG}"
    assert error(checkpoints.scene.reader.browser.get(involvement))[1]["link"]["untold"] == untold(checkpoints)
    desk.execute("UPDATE hub.task SET state = 'idle' WHERE id = %s", task)
    state(checkpoints, session, "idle")
    assert report(checkpoints, item(reason="keeper"))[0] == 200
    later(checkpoints, 60)
    jobs.pr_watch_untold(context)
    assert record() == ("blocked", "conflict_untold")
    [(kind, ref, recipient)] = notified()
    assert (kind, ref.split(":")[:2]) == ("task.attention", ["blocked", "conflict_untold"])
    assert desk.rows("SELECT owner_id::text FROM hub.task WHERE id = %s", task) == [(recipient,)]  # the owner
    later(checkpoints, 60)
    jobs.pr_watch_untold(context)  # the same occasion: no second notification
    assert len(notified()) == 1
    assert report(checkpoints, item(told_session_id=session))[0] == 200
    jobs.pr_watch_untold(context)
    assert record() != ("blocked", "conflict_untold")
    assert error(checkpoints.scene.reader.browser.get(involvement))[1]["link"]["untold"] is None


def test_a_link_nobody_read_claims_no_conflict_on_the_task(checkpoints: Checkpoints) -> None:
    """Review 1, defect 3: `blocked/conflict_untold` names a merge conflict, so only a link in a stored `conflict` past
    the bound makes it. A link no report read past the bound - never reported, or a `clean` read that is old - shows
    `untold` with its own reason on the link and is audited, but leaves the task's record: the hub knows nothing of the
    pull request (`done/pull_unread`)."""
    desk = checkpoints.outbox.desk
    context = SimpleNamespace(pool=checkpoints.outbox.hub.pool, clock=checkpoints.outbox.hub.clock)
    context.config = SimpleNamespace(device_online_seconds=120)
    online(checkpoints)
    task, session = scene(checkpoints)
    desk.execute("UPDATE hub.task SET state = 'idle' WHERE id = %s", task)
    state(checkpoints, session, "idle")

    def record() -> tuple[Any, ...]:
        [found] = desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task)
        return found

    later(checkpoints, hub_watch.BOUND_S)
    assert untold(checkpoints)["reason"] == "unreported"
    assert jobs.pr_watch_untold(context) == 1
    assert record() == ("done", "pull_unread")
    assert report(checkpoints, item("clean"))[0] == 200
    later(checkpoints, hub_watch.BOUND_S)
    assert untold(checkpoints)["reason"] == "unread"
    assert jobs.pr_watch_untold(context) == 1
    assert record() == ("done", "pull_unread")
    # a conflict past the bound does claim one
    assert report(checkpoints, item(reason="keeper"))[0] == 200
    later(checkpoints, hub_watch.BOUND_S)
    jobs.pr_watch_untold(context)
    assert record() == ("blocked", "conflict_untold")


def test_a_conflict_at_the_previous_hub_code_left_behind_counts_no_more(checkpoints: Checkpoints) -> None:
    """Review 1, defect 4: the previous hub code writes `hub.pr_link_watch` during the deployment without `conflict_at`
    (it does not know the column), so a conflict it starts after a settled state kept the `conflict_at` of an earlier
    conflict, and `COALESCE(conflict_at, conflict_since)` counted the new conflict from that old time: ordered told at
    once and `untold` at once. The later of both counts (`GREATEST`), also when the new code reports the key again."""
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    online(checkpoints)
    _task, _session = scene(checkpoints)
    assert report(checkpoints, item(reason="keeper"))[0] == 200
    later(checkpoints, 2 * hub_watch.BOUND_S)
    # the previous hub code: the conflict ended, then a new one began - `conflict_at` stays as it was
    desk.execute(
        "UPDATE hub.pr_link_watch SET state = 'clean', conflict_key = NULL, conflict_since = NULL, checked_at = %s",
        hub.clock(),
    )
    later(checkpoints, 60)
    began = hub.clock()
    desk.execute(
        "UPDATE hub.pr_link_watch SET state = 'conflict', conflict_key = %s, conflict_since = %s, checked_at = %s",
        NEWER,
        began,
        began,
    )
    assert desk.rows("SELECT conflict_at < conflict_since FROM hub.pr_link_watch") == [(True,)]
    assert tell(checkpoints) is False
    assert untold(checkpoints) is None
    assert report(checkpoints, item(key=NEWER, reason="keeper"))[0] == 200  # the new code keeps the key's time
    online(checkpoints)
    assert tell(checkpoints) is False
    assert untold(checkpoints) is None
    later(checkpoints, hub_watch.TELL_AFTER_S)
    assert tell(checkpoints) is True
    later(checkpoints, hub_watch.BOUND_S)
    assert untold(checkpoints) == {"since": format_time(began), "basis": "conflict", "reason": "keeper"}


def test_a_failed_refresh_is_made_up_by_the_next_pass(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 2, defect 2: the job refreshed only the tasks it audited in this pass or whose record was already
    `blocked/conflict_untold`, so one failed refresh (an exception, a restart) was never redone - the task never
    became `blocked/conflict_untold` and its owner was never told. Now the pass names the tasks from the stored state
    in every pass, and the failure of one task's refresh neither stops the others nor stays: the next pass makes it
    up."""
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(device_online_seconds=120))
    online(checkpoints)
    first, first_session = scene(checkpoints)
    second, second_session = checkpoints.outbox.session()
    body = sealed(second, f"device:{second_session}", tag=OTHER)
    assert device_link(checkpoints, second_session, tag=OTHER, sealed=body)[0] == 200
    for task, session in ((first, first_session), (second, second_session)):
        desk.execute("UPDATE hub.task SET state = 'idle' WHERE id = %s", task)
        state(checkpoints, session, "idle")
    assert report(checkpoints, item(reason="keeper"), item(tag=OTHER, reason="keeper"))[0] == 200
    later(checkpoints, hub_watch.BOUND_S)

    def record(task: str) -> tuple[Any, ...]:
        [found] = desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task)
        return tuple(found)

    refresh = attention_store.refresh

    def failing(connection: Any, task_id: Any, now: Any, effects: Any) -> Any:
        if str(task_id) == first:
            raise RuntimeError("the refresh failed")
        return refresh(connection, task_id, now, effects)

    caplog.set_level("ERROR", logger="agent_hub.contexts")
    monkeypatch.setattr(attention_store, "refresh", failing)
    assert jobs.pr_watch_untold(context) == 2  # both audited; the first task's refresh fails
    assert record(first) != ("blocked", "conflict_untold")
    assert record(second) == ("blocked", "conflict_untold")  # the other task is refreshed all the same
    assert [message for message in caplog.messages if "failed" in message] == [
        f"contexts.pr_watch_untold task {first} failed"
    ]
    monkeypatch.setattr(attention_store, "refresh", refresh)
    assert jobs.pr_watch_untold(context) == 0  # nothing new to audit
    assert record(first) == ("blocked", "conflict_untold")  # made up from the stored state


def involve(checkpoints: Checkpoints, task: str, session: str, role: str) -> str:
    """A row of ADR-650 (`hub.pr_involvement`): the task's session took part in the pull request of `TAG`."""
    body = sealed(task, f"device:{session}")
    now = checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, user_id, role, sealed, at,"
        " created_at) VALUES (%s, %s, 1, %s, %s, %s, NULL, %s, %s, %s, %s)",
        uuid7(),
        checkpoints.outbox.desk.wg,
        TAG,
        task,
        session,
        role,
        body,
        now,
        now,
    )
    return body


def test_a_closed_tasks_link_is_listed_for_the_open_task_that_works_on_it(checkpoints: Checkpoints) -> None:
    """Review 1 of the bound, round 2, defect 2: the open task that watches a closed task's link gets its
    `blocked/conflict_untold`, so its own list (`?task=`) holds the link with its `untold`, marked `watching_task_id`;
    the closed task's list keeps it unmarked, a task that only read the pull request lists nothing, and once the
    working task is closed too the link is nobody's again."""
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    checkpoints_wg[0] = str(desk.wg)
    online(checkpoints)
    old_task, old_session = checkpoints.outbox.session()
    assert device_link(checkpoints, old_session, sealed=sealed(old_task, f"device:{old_session}"))[0] == 200
    task, session = checkpoints.outbox.session()
    reader, _ = checkpoints.outbox.session()
    involve(checkpoints, reader, session, "read")

    def listed(of: str) -> list[dict[str, Any]]:
        path = f"/v1/workgroups/{desk.wg}/pr-links?task={of}"
        status, body = error(checkpoints.scene.reader.browser.get(path))
        assert status == 200, body
        return list(body["items"])

    involve(checkpoints, task, session, "resolved_conflicts")
    assert listed(task) == []  # the task that opened it is open: the link is that task's alone
    assert writer.browser.post(f"/v1/tasks/{old_task}/close", json={}).status_code == 200
    assert report(checkpoints, item(reason="keeper"))[0] == 200
    later(checkpoints, hub_watch.BOUND_S)
    [row] = listed(task)
    assert (row["tag"], row["task_id"], row["watching_task_id"]) == (TAG, old_task, task)
    assert row["untold"] == {"since": row["untold"]["since"], "basis": "conflict", "reason": "keeper"}
    [own] = listed(old_task)
    assert own["tag"] == TAG
    assert "watching_task_id" not in own
    assert listed(reader) == []
    assert "watching_task_id" not in links(checkpoints)[0]  # the workgroup's list marks nothing
    assert writer.browser.post(f"/v1/tasks/{task}/close", json={}).status_code == 200
    assert listed(task) == []


def test_the_live_frame_carries_untold_and_clears_it(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """Review 1 of the bound, round 2, defect 1: the `pr_watch` frame carried only `watch`, so an open page kept an
    old reason after a session was told and never showed one when the bound passed. Now the frame carries `untold` as
    the list serves it: the job sends it when it audits a link past the bound, and a report sends it when `untold`
    changes although the kept state does not (another reason, a session told)."""
    context = SimpleNamespace(pool=checkpoints.outbox.hub.pool, clock=checkpoints.outbox.hub.clock)
    context.config = SimpleNamespace(device_online_seconds=120)
    online(checkpoints)
    _task, session = scene(checkpoints)

    def frames() -> list[dict[str, Any]]:
        found = [dict(entry.data) for entry in published.items() if entry.frame == hub_watch.FRAME]
        published.clear()
        return found

    published.clear()
    assert report(checkpoints, item(reason="keeper"))[0] == 200
    [first] = frames()
    assert (first["watch"]["state"], first["untold"]) == ("conflict", None)
    later(checkpoints, hub_watch.BOUND_S)
    assert frames() == []  # no report: the page learns of the bound from the job
    assert jobs.pr_watch_untold(context) == 1
    [passed] = frames()
    assert (passed["untold"], passed["watch"]) == (untold(checkpoints), links(checkpoints)[0]["watch"])
    assert passed["untold"]["reason"] == "keeper"
    assert jobs.pr_watch_untold(context) == 0
    assert frames() == []  # audited once: nothing new to show
    assert report(checkpoints, item(reason="waiting"))[0] == 200  # the same current conflict, another reason
    [reason] = frames()
    assert reason["untold"]["reason"] == "waiting"
    assert report(checkpoints, item(reason="waiting"))[0] == 200  # nothing changed: nothing sent
    assert frames() == []
    assert report(checkpoints, item(told_session_id=session))[0] == 200  # told: the reason goes
    [told] = frames()
    assert (told["watch"]["state"], told["untold"]) == ("conflict", None)


def test_a_report_between_the_jobs_scan_and_its_lock_wins(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of the bound, round 3, defect 1: the job read its candidates and their `watch` before it took the
    audit lock, so a report that told the session and committed in between was followed by an `untold` audit and by a
    frame with the old reason after the report's frame that cleared it. The job now reads the links again under the
    lock and decides on that read: no `untold` after `told`, and the last frame the page gets clears the reason."""
    desk = checkpoints.outbox.desk
    context = SimpleNamespace(pool=checkpoints.outbox.hub.pool, clock=checkpoints.outbox.hub.clock)
    context.config = SimpleNamespace(device_online_seconds=120)
    online(checkpoints)
    _task, session = scene(checkpoints)
    assert report(checkpoints, item(reason="keeper"))[0] == 200
    later(checkpoints, hub_watch.BOUND_S)
    assert untold(checkpoints)["reason"] == "keeper"  # the job's scan sees it past the bound
    published.clear()
    lock = hub_watch._lock_audit

    def told_in_between(connection: Any) -> None:
        # the device tells the session and its report commits after the job's scan, before the job's lock
        assert report(checkpoints, item(told_session_id=session))[0] == 200
        lock(connection)

    monkeypatch.setattr(hub_watch, "_lock_audit", told_in_between)
    assert jobs.pr_watch_untold(context) == 0
    events = [row[3]["event"] for row in audit_rows(desk, "pr.conflict")]
    assert events == ["detected", "told"]  # no `untold` after `told`
    shown = [dict(entry.data)["untold"] for entry in published.items() if entry.frame == hub_watch.FRAME]
    assert shown == [None]  # only the report's frame, which cleared the reason
    assert untold(checkpoints) is None


def test_the_job_never_waits_for_a_row_a_report_holds(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """Review 1 of the bound, round 4: the job held the watch rows of the links past the bound `FOR SHARE` after it
    took the audit lock, while a report without a conflict item locks its watch rows in the device's order and may want
    the audit lock after them - two links locked in reverse key order deadlocked. Now the job skips a link a report
    holds (its `hub.pr_link` row `FOR UPDATE SKIP LOCKED`, round 5): it does not wait, it audits and frames only the
    links it holds, and the next pass takes the skipped link. Transactions hold what a report in flight holds of the
    links a report in reverse key order locks first: the key share of the link's row and its watch row."""
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(device_online_seconds=120))
    online(checkpoints)
    task, session = scene(checkpoints)
    assert device_link(checkpoints, session, tag=OTHER, sealed=sealed(task, f"device:{session}", tag=OTHER))[0] == 200
    assert report(checkpoints, item(reason="keeper"), item(tag=OTHER, reason="keeper"))[0] == 200
    later(checkpoints, hub_watch.BOUND_S)
    held, free = max(TAG, OTHER), min(TAG, OTHER)  # a report in reverse key order holds the higher key first
    published.clear()

    def untold_audits() -> list[str]:
        return [row[2] for row in audit_rows(desk, "pr.conflict") if row[3]["event"] == "untold"]

    def hold(tag: str) -> psycopg.Connection[Any]:
        """A report's transaction in flight: it took the key share of the link's row (`watch._lock`) and holds the
        link's watch row (it locked it, and goes on with other rows)."""
        report_tx: psycopg.Connection[Any] = hub.pool.getconn()
        report_tx.execute("SELECT 1 FROM hub.pr_link WHERE tag = %s FOR KEY SHARE", (tag,)).fetchall()
        report_tx.execute("SELECT 1 FROM hub.pr_link_watch WHERE tag = %s FOR UPDATE", (tag,)).fetchall()
        return report_tx

    def pass_while(*reports: psycopg.Connection[Any]) -> int:
        """One pass of the job while the reports hold their rows; a pass that waits for a row fails the test after
        15 seconds instead of hanging (the reports end then, so it goes on)."""
        outcome: list[int] = []
        job = threading.Thread(target=lambda: outcome.append(jobs.pr_watch_untold(context)))
        job.start()
        job.join(timeout=15)
        waited = job.is_alive()
        for report_tx in reports:
            report_tx.rollback()
            hub.pool.putconn(report_tx)
        job.join()
        assert not waited, "the job waited for a watch row a report holds"
        return outcome[0]

    def framed() -> list[str]:
        return [dict(entry.data)["tag"] for entry in published.items() if entry.frame == hub_watch.FRAME]

    assert pass_while(hold(held), hold(free)) == 0  # both held: nothing audited, nothing framed
    assert (untold_audits(), framed()) == ([], [])
    assert pass_while(hold(held)) == 1  # the link it holds, not the held one
    assert untold_audits() == [free]
    assert framed() == [free]
    later(checkpoints, 60)
    assert jobs.pr_watch_untold(context) == 1  # the next pass takes the skipped link
    assert untold_audits() == [free, held]
    assert jobs.pr_watch_untold(context) == 0  # each once per reason


WAITS_S = 10
"""How long `_waits` looks for a report's wait for a lock before it says the report does not wait."""


def _waits(checkpoints: Checkpoints, reporting: threading.Thread) -> bool:
    """Whether the report `reporting` runs waits for a lock (a lock of the database not granted), looked for every
    millisecond while it runs; False once it ended without one."""
    deadline = time.monotonic() + WAITS_S
    with checkpoints.outbox.hub.pool.connection() as probe:
        probe.autocommit = True
        while reporting.is_alive() and time.monotonic() < deadline:
            if probe.execute("SELECT count(*) FROM pg_locks WHERE NOT granted").fetchone() != (0,):
                return True
            time.sleep(0.001)
    return False


def test_a_report_waits_for_one_link_of_the_pass_not_for_the_whole_pass(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 (#1656: a report's `FOR KEY SHARE` of `POST /v1/device/pr-watch` waited 2,994.9 ms for the pass): the
    pass held the rows of all its links from the re-read to its one commit, so a report of its first link waited for
    the audits of all the others. Each link is now a transaction of its own (`watch.untold_link`): the report of the
    first link, started while the pass holds that link, has ended - after the pass's frame of that link - before the
    pass takes the second link."""
    context = SimpleNamespace(pool=checkpoints.outbox.hub.pool, clock=checkpoints.outbox.hub.clock)
    context.config = SimpleNamespace(device_online_seconds=120)
    online(checkpoints)
    task, session = scene(checkpoints)
    assert device_link(checkpoints, session, tag=OTHER, sealed=sealed(task, f"device:{session}", tag=OTHER))[0] == 200
    assert report(checkpoints, item(reason="keeper"), item(tag=OTHER, reason="keeper"))[0] == 200
    later(checkpoints, hub_watch.BOUND_S)
    first, second = sorted((TAG, OTHER))
    published.clear()
    reread, lock = hub_watch._reread, hub_watch._lock_audit
    reports: list[threading.Thread] = []
    answers: list[tuple[int, Any]] = []
    ended: list[bool] = []
    waited: list[str] = []

    def lock_after_the_report(connection: Any) -> None:
        for reporting in reports:  # the report of the link before ends without the pass's next transaction
            reporting.join(WAITS_S)
        ended.append(all(not reporting.is_alive() for reporting in reports))
        lock(connection)

    def reread_then_report(connection: Any, scanned: Any, **options: Any) -> Any:
        [(_wg, _epoch, tag)] = scanned
        found = reread(connection, scanned, **options)
        if tag == first:  # the device reports the link the pass holds now (`clean`: no audit lock)
            reporting = threading.Thread(target=lambda: answers.append(report(checkpoints, item("clean", tag=first))))
            reporting.start()
            reports.append(reporting)
            if _waits(checkpoints, reporting):
                waited.append(tag)
        return found

    monkeypatch.setattr(hub_watch, "_lock_audit", lock_after_the_report)
    monkeypatch.setattr(hub_watch, "_reread", reread_then_report)
    assert jobs.pr_watch_untold(context) == 2
    for reporting in reports:
        reporting.join()
    assert waited == [first]  # the report waited for the link the pass held ...
    assert ended == [True, True]  # ... and ended before the pass took the next link
    assert [status for status, _body in answers] == [200]
    shown = [
        (dict(entry.data)["tag"], dict(entry.data)["untold"] is None)
        for entry in published.items()
        if entry.frame == hub_watch.FRAME
    ]
    assert shown == [(first, False), (first, True), (second, False)]  # the report's frame follows the pass's


def test_a_first_report_after_the_jobs_reread_waits_for_its_commit(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of the bound, round 5: a link never reported has no watch row, so the job held nothing of it; a first
    report without a conflict item (no audit lock) inserted the watch row and committed while the job held the audit
    lock, and the job's frame with `unreported` came after the report's frame that cleared it. Now the job holds the
    link's row `FOR UPDATE SKIP LOCKED`, which every report takes `FOR KEY SHARE` first: a report that starts after the
    job's re-read waits for the job's commit, so the last frame a page gets is the report's, as the hub holds it."""
    context = SimpleNamespace(pool=checkpoints.outbox.hub.pool, clock=checkpoints.outbox.hub.clock)
    context.config = SimpleNamespace(device_online_seconds=120)
    online(checkpoints)
    scene(checkpoints)
    later(checkpoints, hub_watch.BOUND_S)
    assert untold(checkpoints)["reason"] == "unreported"  # never reported: no watch row
    published.clear()
    reread = hub_watch._reread
    started: list[threading.Thread] = []
    answers: list[tuple[int, Any]] = []
    waiting: list[bool] = []

    def reread_then_report(connection: Any, scanned: Any, **options: Any) -> Any:
        found = reread(connection, scanned, **options)
        # the device's first report of the link (`clean`: no conflict item, no audit lock) after the re-read; the job
        # goes on as soon as the report waits for its lock (ADR-1191: the test holds the lock no longer than that)
        first = threading.Thread(target=lambda: answers.append(report(checkpoints, item("clean"))))
        first.start()
        waiting.append(_waits(checkpoints, first))  # it waits for the commit of the link's transaction
        started.append(first)
        return found

    monkeypatch.setattr(hub_watch, "_reread", reread_then_report)
    assert jobs.pr_watch_untold(context) == 1  # `unreported`, true when the job read it
    for first in started:
        first.join()
    assert waiting == [True]
    assert [status for status, _body in answers] == [200]
    shown = [dict(entry.data)["untold"] for entry in published.items() if entry.frame == hub_watch.FRAME]
    assert [None if value is None else value["reason"] for value in shown] == ["unreported", None]
    assert untold(checkpoints) is None  # the last frame is what the hub holds


def test_a_closed_tasks_link_is_watched_for_the_open_task_that_works_on_it(checkpoints: Checkpoints) -> None:
    """Cause d: a pull request's link belongs to the task that opened it (ADR-084 section 1), and the watch assigned
    only the links of open tasks - so once that task was closed, nobody watched the pull request, also while another
    open task worked on it (it continued it: `github.merge_base`, a push). Now such a link is watched for the open task
    that took part in it last by a working role (`hub.pr_involvement`), with that task's sealed body and origin, which
    its device opens; a conflict an old task's session was told of is not this task's."""
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    checkpoints_wg[0] = str(desk.wg)
    old_task, old_session = checkpoints.outbox.session()
    assert device_link(checkpoints, old_session, sealed=sealed(old_task, f"device:{old_session}"))[0] == 200
    assert report(checkpoints, item(told_session_id=old_session)) == (200, {"items": [answer("told")]})
    assert writer.browser.post(f"/v1/tasks/{old_task}/close", json={}).status_code == 200
    assert watched(checkpoints)["items"] == []
    task, session = checkpoints.outbox.session()
    involve(checkpoints, task, session, "read")  # reading it is no work on it
    assert watched(checkpoints)["items"] == []
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer(found=False)]})
    body = involve(checkpoints, task, session, "resolved_conflicts")
    [entry] = watched(checkpoints)["items"]
    assert (entry["task_id"], entry["session_id"], entry["sealed"], entry["origin"]) == (
        task,
        session,
        body,
        f"device:{session}",
    )
    # the old task's session was told this key; this task's was not
    assert (entry["state"], entry["told_key"]) == ("conflict", None)
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("live")]})
    assert desk.rows("SELECT task_id::text, conflict_key FROM hub.pr_link_notice") == [(task, KEY)]
    assert [notice["session_id"] for notice in watched(checkpoints)["notices"]] == [session]
    assert report(checkpoints, item(told_session_id=session)) == (200, {"items": [answer("told")]})
    assert watched(checkpoints)["items"][0]["told_key"] == KEY
    # the adopting task closed as well: nobody's again
    assert writer.browser.post(f"/v1/tasks/{task}/close", json={}).status_code == 200
    assert watched(checkpoints)["items"] == []
    failed(checkpoints, session, "guest_unreachable")
    assert report(checkpoints, item(key=NEWER, notice=NOTICE)) == (200, {"items": [answer(found=False)]})


SCANNED, AUDITS, EXECUTIONS = 200, 6, 16
"""The links of the scan below, the untold audits of each, and the executions on one connection: the first five are
planned for their values, from the sixth the statement is prepared on the server, which may then keep one plan."""
AUDITED = f"""
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, target_kind, target_id, detail, prev_hash,
  hash)
SELECT s.base + row_number() OVER (), date_trunc('milliseconds', now() - make_interval(mins => k)), 'hub',
  '{hub_watch.AUDIT}', 'ok', %(org)s::uuid, l.task_id, 'pr_link', l.tag,
  jsonb_build_object('epoch', 1 + k %% 2, 'event', '{hub_watch.UNTOLD_EVENT}', 'reason', 'r' || k),
  md5(l.tag || 'p' || k) || md5(l.tag || 'q' || k), md5(l.tag || 'h' || k) || md5(l.tag || 'j' || k)
FROM (SELECT coalesce(max(seq), 1) AS base FROM hub.audit) s,
  unnest(%(tasks)s::uuid[], %(tags)s::text[]) AS l(task_id, tag) CROSS JOIN generate_series(1, {AUDITS}) k
"""
"""`AUDITS` untold audits of each pair as `untold_link` writes them, each with an epoch and a reason of its own, after
the chain's newest row (after 1 in an empty chain: only the row 1 goes without `prev_hash`)."""


def test_the_scan_of_the_untold_audits_looks_up_each_link_in_a_generic_plan(migrated_db: HubDatabase) -> None:
    """`watch._LAST_AUDITED` (ADR-1191, Review 2 of #1725): also once the server keeps one generic plan for the
    prepared statement it looks up each pair of task and link in the partial index `audit_untold`. Its earlier shape,
    `task_id = ANY(...) AND target_id = ANY(...)`, left the links to a filter compared element by element there. Every
    execution answers every link's newest audit per epoch and reason."""
    links = sorted((str(uuid7()), f"untold-plan-{index:05d}") for index in range(SCANNED))
    tasks, tags = [task for task, _tag in links], [tag for _task, tag in links]
    with migrated_db.admin() as admin:
        admin.execute(AUDITED, {"org": uuid7(), "tasks": tasks, "tags": tags})
        admin.execute("VACUUM ANALYZE hub.audit")
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
        for _ in range(EXECUTIONS):
            assert len(connection.execute(hub_watch._LAST_AUDITED, (tasks, tags)).fetchall()) == SCANNED * AUDITS
        # the connection prepared nothing but the statement: exactly one row
        [(custom, generic)] = connection.execute(
            "SELECT custom_plans, generic_plans FROM pg_catalog.pg_prepared_statements"
        ).fetchall()
        numbered = hub_watch._LAST_AUDITED.replace("%s::uuid[]", "$1::uuid[]").replace("%s::text[]", "$2::text[]")
        plan = "\n".join(row[0] for row in connection.execute(f"EXPLAIN (GENERIC_PLAN) {numbered}").fetchall())
    assert generic > 0, f"the server kept no generic plan ({custom} custom plans)"
    assert "audit_untold" in plan, plan
    assert "Index Cond: ((task_id = l.task_id) AND (target_id = l.target_id))" in plan, plan
    assert "ANY" not in plan, plan
