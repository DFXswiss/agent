"""U-HUB-autofix (ADR-1088): the hub orders the fix of a confirmed merge conflict of a linked pull request as priority 1
(`agent_hub.autofix.store`, behind the feature `auto_fix_conflicts`), against a real PostgreSQL.

Red on the old state: the watch of ADR-608 only told a conflict; there was no order, no responsible task, no wake for
it, no report of what cannot be done, no setting per pull request and no early read of an unknown state.
"""

from __future__ import annotations

from typing import Any, cast

from agent_hub.autofix import jobs, notification_kinds
from agent_hub.autofix import store as autofix
from agent_hub.contexts import watch as hub_watch
from agent_hub.crypto import context as crypto_context
from agent_hub.crypto.ids import is_uuid7, uuid7
from agent_hub.features import AUTO_FIX_CONFLICTS
from agent_hub.sessions import prompts
from agent_hub.stream import publish
from tests.platform.hub.autofix.support import WITHOUT_AUTO_FIX
from tests.platform.hub.automerge.test_decision import session_agent
from tests.platform.hub.conftest import SWITCHED_OFF, contracts_registry, switched_off
from tests.platform.hub.contexts.support import WK, Checkpoints, error
from tests.platform.hub.contexts.test_pr_links import TAG, sealed
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_watch import (
    KEY,
    NEWER,
    failed,
    item,
    links,
    report,
    scene,
    state,
    watched,
)
from tests.platform.hub.contexts.test_pr_watch_bound import involve, online
from tests.platform.hub.tasks.support import audit_rows

HEAD = "H" * 42 + "A"
HEAD2 = "J" * 42 + "A"
THIRD = "K" * 42 + "A"
STEP = "c2VhbGVkLXN0ZXA"


def facts(head: str = HEAD, *, writable: bool = True, unwritable: str | None = None, step: str | None = None) -> Any:
    return {"head_key": head, "writable": writable, "unwritable": unwritable, "sealed_step": step}


def fix(
    state_: str = "conflict",
    *,
    key: str = KEY,
    head: str = HEAD,
    found: Any = "default",
    outcome: Any = None,
    **extra: Any,
) -> dict[str, Any]:
    """A report item with `auto_fix` (the device's facts of a conflict, the outcome of an order)."""
    measured = (facts(head) if state_ == "conflict" else None) if found == "default" else found
    return item(state_, key=key, auto_fix={"facts": measured, "outcome": outcome}, **extra)


def fixed(checkpoints: Checkpoints, *items: dict[str, Any], device: Any = None) -> list[Any]:
    """Report and return the `auto_fix` of each answer item (None where it has none), checked against the contract."""
    status, body = report(checkpoints, *items, device=device)
    assert status == 200, body
    contracts_registry().validate("api/device-pr-watch-post.response.json", body)
    return [answer.get("auto_fix") for answer in body["items"]]


def orders(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return checkpoints.outbox.desk.rows(
        "SELECT state, reason, conflict_key, head_key, task_id::text FROM hub.pr_link_fix ORDER BY ordered_at, id"
    )


def events(checkpoints: Checkpoints) -> list[tuple[Any, Any]]:
    rows = audit_rows(checkpoints.outbox.desk, autofix.AUDIT)
    return [(row[3]["event"], row[3]["reason"]) for row in rows]


def notified(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return checkpoints.outbox.desk.rows(
        "SELECT recipient_id::text, ref, task_id::text FROM hub.notification WHERE kind = %s ORDER BY created_at",
        autofix.NOTIFICATION,
    )


def outcome(order_id: str, kind: str, session: str | None = None, code: str | None = None) -> dict[str, Any]:
    return {"id": order_id, "outcome": kind, "session_id": session, "code": code}


def turn_ended(checkpoints: Checkpoints, session: str) -> None:
    """The session's turn ended: a transition `idle` after the order was taken."""
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at, reported_by)"
        " SELECT %s, COALESCE(max(seq), 0) + 1, 'idle', NULL, %s, %s, %s FROM hub.session_transition"
        " WHERE session_id = %s",
        session,
        now,
        now,
        checkpoints.outbox.device.id,
        session,
    )


KEPT: dict[str, tuple[Any, ...]] = {}


def waits_for_person(checkpoints: Checkpoints, task: str, waiting: bool) -> None:
    """The task's attention record says that it waits for a person's answer (`human.question`), or what it said."""
    desk = checkpoints.outbox.desk
    if waiting:
        [KEPT[task]] = desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task)
        category, reason = "needs_decision", "question"
    else:
        category, reason = KEPT.pop(task)
    desk.execute("UPDATE hub.task_attention SET category = %s, reason = %s WHERE task_id = %s", category, reason, task)


def owner(checkpoints: Checkpoints, task: str) -> str:
    [(found,)] = checkpoints.outbox.desk.rows("SELECT owner_id::text FROM hub.task WHERE id = %s", task)
    return cast(str, found)


def close(checkpoints: Checkpoints, task: str) -> None:
    response = checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert response.status_code == 200, response.text


def setting(checkpoints: Checkpoints, value: str, client: Any = None) -> tuple[int, Any]:
    path = f"/v1/workgroups/{checkpoints.outbox.desk.wg}/pr-links/1/{TAG}/auto-fix"
    return cast(tuple[int, Any], error((client or checkpoints.scene.writer.browser).put(path, json={"setting": value})))


def recheck(checkpoints: Checkpoints, tag: str = TAG, client: Any = None) -> tuple[int, Any]:
    path = f"/v1/workgroups/{checkpoints.outbox.desk.wg}/pr-links/1/{tag}/recheck"
    return cast(tuple[int, Any], error((client or checkpoints.scene.writer.browser).post(path, json={})))


# ------------------------------------------------------------------------------------------------------- detection


def test_only_a_confirmed_conflict_orders_and_an_unknown_state_is_read_again(checkpoints: Checkpoints) -> None:
    """Point 1: `checking` with reason `pending` (GitHub's unknown `mergeable`) is never a conflict: no order, and the
    answer orders an early read at 15, 30 and 60 seconds, then none (the tick reads on); a confirmed `conflict` of the
    responsible task on a writable branch makes an order of priority 1, which every later assignment carries."""
    assert links(checkpoints) == []  # a workgroup without links: an empty list with the feature on
    task, _session = scene(checkpoints)
    [entry] = watched(checkpoints)["items"]
    assert entry["auto_fix"] == {"in_effect": True, "read_only": False, "responsible": "link_task", "order": None}
    unknown = fix("checking", reason="pending", found=facts())  # measured facts change nothing without a conflict
    assert [fixed(checkpoints, unknown)[0]["again_s"] for _ in range(4)] == [15, 30, 60, None]
    assert orders(checkpoints) == []
    # another reason, or a clean read, ends the row: a later unknown state is read early again
    assert fixed(checkpoints, fix("checking", reason="github", found=None))[0]["again_s"] is None
    assert fixed(checkpoints, unknown)[0]["again_s"] == 15
    assert fixed(checkpoints, fix("clean"))[0] == {"state": "idle", "reason": None, "order": None, "again_s": None}
    assert fixed(checkpoints, unknown)[0]["again_s"] == 15
    # a conflict the device has not measured (an older device) orders nothing
    assert fixed(checkpoints, fix(found=None))[0]["order"] is None
    [answer] = fixed(checkpoints, fix(key=NEWER))
    order = answer["order"]
    assert is_uuid7(order["id"])  # the device derives the prompt ID from it (ADR-1088 section 6)
    assert (answer["state"], order["conflict_key"], order["head_key"], order["priority"], order["state"]) == (
        "ordered",
        NEWER,
        HEAD,
        1,
        "ordered",
    )
    assert orders(checkpoints) == [("ordered", None, NEWER, HEAD, task)]
    assert watched(checkpoints)["items"][0]["auto_fix"]["order"] == order
    assert events(checkpoints) == [("ordered", None)]
    [link] = links(checkpoints)
    assert link["auto_fix"]["state"] == "ordered"
    assert link["auto_fix"]["order"]["id"] == order["id"]
    assert link["auto_fix"]["last_ordered_at"] is not None


def test_the_recheck_puts_the_link_first_and_hints_its_device(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """Point 1 (section 2 point 4): a client's fresh read that finds a conflict asks the hub to read again; the hub
    decides nothing on it, sets the link first in the next assignment and hints the watching device."""
    task, session = scene(checkpoints)
    other = crypto_context.pr_link_tag(crypto_context.pr_link_key(WK), "example-org/example-repo", 5)
    assert device_link(checkpoints, session, tag=other, sealed=sealed(task, f"device:{session}", tag=other))[0] == 200
    idle = {"state": "idle", "reason": None, "order": None, "again_s": None}
    assert fixed(checkpoints, fix("clean")) == [idle]
    assert fixed(checkpoints, fix("clean", tag=other)) == [idle]
    assert [entry["tag"] for entry in watched(checkpoints)["items"]] == [TAG, other]
    published.clear()
    status, body = recheck(checkpoints, other)
    assert status == 200, body
    contracts_registry().validate("api/workgroup-pr-link-recheck-post.response.json", body)
    assert [entry["tag"] for entry in watched(checkpoints)["items"]] == [other, TAG]
    assert [row[3] for row in audit_rows(checkpoints.outbox.desk, autofix.AUDIT_RECHECK)] == [{"epoch": 1}]
    # a report reads it: it goes back to its place by `polled_at`
    fixed(checkpoints, fix("clean", tag=other))
    assert [entry["tag"] for entry in watched(checkpoints)["items"]] == [TAG, other]
    hints = [entry for entry in published.items() if entry.frame == autofix.HINT]
    assert [str(entry.audience.id) for entry in hints] == [checkpoints.outbox.device.id]
    assert orders(checkpoints) == []  # nothing ordered on a client's read
    assert recheck(checkpoints, "A" * 42 + "Q")[0] == 404
    assert recheck(checkpoints, client=checkpoints.scene.reader.browser)[0] == 403
    malformed = f"/v1/workgroups/{checkpoints.outbox.desk.wg}/pr-links/0/{TAG}/recheck"
    assert error(checkpoints.scene.writer.browser.post(malformed, json={}))[0] == 404
    # a watching task whose newest main session is on no device: nothing to hint
    checkpoints.outbox.desk.execute("UPDATE hub.session SET device_id = NULL WHERE id = %s", session)
    published.clear()
    assert recheck(checkpoints)[0] == 200
    assert [entry for entry in published.items() if entry.frame == autofix.HINT] == []


def test_a_push_to_a_base_hints_the_watching_devices_at_most_every_30_seconds(checkpoints: Checkpoints) -> None:
    """Point 1 (section 2 point 3): after a stored push delivery the hub hints every online device that watches a link
    with auto-fix in effect, at most once per device every `HINT_GAP_S`; an offline device and a link switched off are
    not hinted."""
    scene(checkpoints)
    hub = checkpoints.outbox.hub

    def pushed() -> list[str]:
        with hub.pool.connection() as connection, connection.transaction():
            found = autofix.push_devices(connection, now=hub.clock(), online_seconds=hub.config.device_online_seconds)
        return [str(device) for device in found]

    online(checkpoints, connected=False)
    assert pushed() == []  # the device is not online
    online(checkpoints)
    assert pushed() == [checkpoints.outbox.device.id]
    hub.clock.advance(autofix.HINT_GAP_S - 1)
    online(checkpoints)
    assert pushed() == []
    hub.clock.advance(1)
    online(checkpoints)
    assert pushed() == [checkpoints.outbox.device.id]
    hub.clock.advance(autofix.HINT_GAP_S)
    online(checkpoints)
    assert setting(checkpoints, "off")[0] == 200
    assert pushed() == []


# ------------------------------------------------------------------------------------------- the responsible task


def test_the_responsible_task_is_the_links_task_else_the_last_pusher_else_none(checkpoints: Checkpoints) -> None:
    """Point 2 (decision 1): the link's own task while open; else the open task of the newest `pushed`/`rebased` row -
    the watching task under the switch, also when another open task took part later; else none, also when an older
    pusher is open: the conflict is the one `no_task` report to the link's own task's assignee, else its owner."""
    desk = checkpoints.outbox.desk
    first, first_session = scene(checkpoints)
    close(checkpoints, first)
    pusher, pusher_session = checkpoints.outbox.session()
    older, older_session = checkpoints.outbox.session()
    asker, asker_session = checkpoints.outbox.session()
    involve(checkpoints, older, older_session, "pushed")
    checkpoints.outbox.hub.clock.advance(1)
    involve(checkpoints, pusher, pusher_session, "rebased")
    checkpoints.outbox.hub.clock.advance(1)
    involve(checkpoints, asker, asker_session, "adopted")  # ADR-608 alone would watch for this task
    [entry] = watched(checkpoints)["items"]
    assert (entry["task_id"], entry["auto_fix"]["responsible"]) == (pusher, "last_pusher")
    assert fixed(checkpoints, fix())[0]["state"] == "ordered"
    assert orders(checkpoints) == [("ordered", None, KEY, HEAD, pusher)]
    # the last pusher closed: an older open pusher does not count - no responsible task
    close(checkpoints, pusher)
    [entry] = watched(checkpoints)["items"]
    assert (entry["task_id"], entry["auto_fix"]["responsible"]) == (asker, "none")
    [answer] = fixed(checkpoints, fix(key=NEWER, head=HEAD2))
    assert (answer["state"], answer["reason"], answer["order"]) == ("blocked", "no_task", None)
    assert orders(checkpoints)[-1] == ("blocked", "no_task", NEWER, HEAD2, first)
    told = (owner(checkpoints, first), f"no_task:{_order_id(checkpoints, 'no_task')}:", first)
    assert notified(checkpoints) == [told]
    # reported once per link, head and reason
    assert fixed(checkpoints, fix(key=THIRD, head=HEAD2))[0]["state"] == "blocked"
    assert len(notified(checkpoints)) == 1
    assert [event for event in events(checkpoints) if event[0] in ("blocked", "notified")] == [
        ("blocked", "no_task"),
        ("notified", "no_task"),
    ]
    del first_session, desk


def _order_id(checkpoints: Checkpoints, reason: str) -> str:
    [(found,)] = checkpoints.outbox.desk.rows(
        "SELECT id::text FROM hub.pr_link_fix WHERE reason = %s ORDER BY ordered_at LIMIT 1", reason
    )
    return cast(str, found)


def test_a_closed_tasks_link_without_a_responsible_task_is_read_for_reading_only(checkpoints: Checkpoints) -> None:
    """Decision 2: a closed task's link with no open task on it is assigned for reading only to the device of the
    closed task's newest main session while its owner writes in the workgroup; it tells, hands and starts nothing, and
    a confirmed conflict there is the one `no_task` report; the read stores no merge state of a closed task."""
    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    close(checkpoints, task)
    [entry] = watched(checkpoints)["items"]
    assert (entry["task_id"], entry["session_id"], entry["tell"]) == (task, session, False)
    assert entry["auto_fix"] == {"in_effect": False, "read_only": True, "responsible": "none", "order": None}
    failed(checkpoints, session, "guest_unreachable")
    # the device reports the conflict without a reason: the hub takes `no_task` from its own rows
    [answer] = fixed(checkpoints, fix(notice="D" * 400, reason=None))
    assert (answer["state"], answer["reason"], answer["order"]) == ("blocked", "no_task", None)
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]
    assert desk.rows("SELECT count(*) FROM hub.pr_link_notice") == [(0,)]
    assert desk.rows("SELECT count(*) FROM hub.pr_link_watch") == [(0,)]
    assert [row[0] for row in notified(checkpoints)] == [owner(checkpoints, task)]
    # switched off for the link: no longer read
    assert setting(checkpoints, "off")[0] == 200
    assert watched(checkpoints)["items"] == []


# ----------------------------------------------------------------------------------------------------- no repeats


def test_never_twice_for_the_same_pull_request_head_and_base(checkpoints: Checkpoints) -> None:
    """Point 4 and decision 4: the same key never twice until a clean read; a new base of the same head waits while an
    order is open, and after it was taken until its turn ended, it is an hour old and the task waits for no person; a
    new head supersedes an order not handed yet."""
    task, session = scene(checkpoints)
    first = fixed(checkpoints, fix())[0]["order"]
    assert fixed(checkpoints, fix())[0]["order"] == first
    assert len(orders(checkpoints)) == 1
    # handed: a new base of the same head waits
    assert fixed(checkpoints, fix(outcome=outcome(first["id"], "handed", session)))[0]["state"] == "handed"
    assert fixed(checkpoints, fix(key=NEWER))[0]["order"]["id"] == first["id"]
    # taken: counts as told (ADR-608); a new base waits for the turn's end, an hour and no person's question
    [answer] = fixed(checkpoints, fix(outcome=outcome(first["id"], "taken", session)))
    assert (answer["state"], answer["order"]) == ("taken", None)
    assert watched(checkpoints)["items"][0]["told_key"] == KEY
    assert fixed(checkpoints, fix(key=NEWER))[0]["order"] is None
    turn_ended(checkpoints, session)
    assert fixed(checkpoints, fix(key=NEWER))[0]["order"] is None  # within the hour
    checkpoints.outbox.hub.clock.advance(autofix.SAME_HEAD_S)
    waits_for_person(checkpoints, task, True)
    assert fixed(checkpoints, fix(key=NEWER))[0]["order"] is None
    waits_for_person(checkpoints, task, False)
    # the first key once more: never twice for the same pull request, head and base until a clean read
    assert fixed(checkpoints, fix())[0]["order"] is None
    second = fixed(checkpoints, fix(key=NEWER))[0]["order"]
    assert (second["conflict_key"], second["head_key"]) == (NEWER, HEAD)
    # a clean read clears every order and outdates an open one; the same key may be ordered again
    assert fixed(checkpoints, fix("clean"))[0]["state"] == "idle"
    assert [row[0] for row in orders(checkpoints)] == ["taken", "outdated"]
    third = fixed(checkpoints, fix())[0]["order"]
    assert (third["conflict_key"], third["head_key"]) == (KEY, HEAD)
    # a new head while that order was not handed: it is superseded by the new head's order
    fourth = fixed(checkpoints, fix(key=THIRD, head=HEAD2))[0]["order"]
    assert fourth["head_key"] == HEAD2
    assert [row[0] for row in orders(checkpoints)] == ["taken", "outdated", "superseded", "ordered"]
    assert [event for event, _reason in events(checkpoints)] == [
        "ordered",
        "handed",
        "taken",
        "ordered",
        "outdated",
        "ordered",
        "superseded",
        "ordered",
    ]


def test_the_outcomes_of_an_order(checkpoints: Checkpoints) -> None:
    """Section 5: `outdated` ends an order; `lost` orders it again for the next session; `refused` ends it `lost` with
    the guest's code; an outcome of an order that is not open, or unknown, changes nothing; `merged` outdates an open
    order."""
    _task, session = scene(checkpoints)
    first = fixed(checkpoints, fix())[0]["order"]
    assert fixed(checkpoints, fix(outcome=outcome(first["id"], "outdated")))[0]["state"] == "idle"
    assert orders(checkpoints)[0][0] == "outdated"
    assert fixed(checkpoints, fix(outcome=outcome(first["id"], "taken", session)))[0]["state"] == "idle"
    assert fixed(checkpoints, fix(outcome=outcome(uuid7(), "taken", session)))[0]["state"] == "idle"
    assert fixed(checkpoints, fix("clean"))[0]["state"] == "idle"
    second = fixed(checkpoints, fix())[0]["order"]
    assert fixed(checkpoints, fix(outcome=outcome(second["id"], "handed", session)))[0]["state"] == "handed"
    assert fixed(checkpoints, fix(outcome=outcome(second["id"], "handed", session)))[0]["state"] == "handed"  # again
    [answer] = fixed(checkpoints, fix(outcome=outcome(second["id"], "lost")))
    assert (answer["state"], answer["order"]["id"], answer["order"]["state"]) == ("ordered", second["id"], "ordered")
    [answer] = fixed(checkpoints, fix(outcome=outcome(second["id"], "refused", code="client_outdated")))
    assert (answer["state"], answer["order"]) == ("idle", None)
    rows = audit_rows(checkpoints.outbox.desk, autofix.AUDIT)
    assert [(row[3]["event"], row[3]["code"]) for row in rows][-2:] == [("lost", None), ("lost", "client_outdated")]
    assert fixed(checkpoints, fix("clean"))[0]["state"] == "idle"
    third = fixed(checkpoints, fix(key=NEWER))[0]["order"]
    assert fixed(checkpoints, fix("merged"))[0] is None  # merged: no longer in effect, the open order outdated
    assert orders(checkpoints)[-1][0] == "outdated"
    del third


# ------------------------------------------------------------------------------------------------------- the wake


def test_a_task_that_is_not_running_is_woken_once_per_head(checkpoints: Checkpoints) -> None:
    """Point 5 (decision 5): an order of a task whose newest main session failed - also by a failure HOT-51 would not
    retry - starts a session like a person's prompt (reason `platform_conflict_fix`), at most once per link and head;
    a started session that ended without taking it makes the order `blocked/wake_failed`, reported once."""
    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    failed(checkpoints, session, "budget_exceeded")  # a stop HOT-51 never retries
    fixed(checkpoints, fix())
    started = desk.rows(
        "SELECT s.id::text, t.reason FROM hub.session s JOIN hub.session_transition t ON t.session_id = s.id"
        " AND t.seq = 1 WHERE s.task_id = %s AND s.id <> %s",
        task,
        session,
    )
    assert [reason for _id, reason in started] == [prompts.CONFLICT_FIX_REASON]
    assert [event for event, _ in events(checkpoints)] == ["ordered", "started"]
    assert desk.rows("SELECT started_session_id::text FROM hub.pr_link_fix") == [(started[0][0],)]
    # the started session ended without taking the order: blocked, told once
    failed(checkpoints, started[0][0], "guest_unreachable")
    [answer] = fixed(checkpoints, fix(key=NEWER))
    assert (answer["state"], answer["reason"]) == ("blocked", "wake_failed")
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(2,)]
    assert len(notified(checkpoints)) == 1
    fixed(checkpoints, fix(key=NEWER))
    assert len(notified(checkpoints)) == 1
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(2,)]


def test_a_session_a_person_stopped_is_woken_for_the_order(checkpoints: Checkpoints) -> None:
    """Decision 5: unlike ADR-608's notice, the order starts the session after a person's stop as a prompt would."""
    desk, scene_ = checkpoints.outbox.desk, checkpoints.scene
    task, session = scene(checkpoints)
    response = scene_.writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "stop"})
    assert response.status_code == 200, response.text
    state(checkpoints, session, "stopping")
    fixed(checkpoints, fix())
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]  # still stopping
    state(checkpoints, session, "stopped")
    fixed(checkpoints, fix())
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(2,)]


def test_the_sweep_wakes_a_task_no_report_reaches_and_tells_what_a_report_left(checkpoints: Checkpoints) -> None:
    """Section 11: the job wakes the task whose session ended while its order waits (its device does not report) and
    tells a person of a blocked row no one was told of; a pass with the feature off does nothing."""
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    task, session = scene(checkpoints)
    fixed(checkpoints, fix())
    fixed(checkpoints, fix(key=NEWER, head=HEAD2, found=facts(HEAD2, writable=False, unwritable="branch_protected")))
    desk.execute("UPDATE hub.pr_link_fix SET notified_at = NULL WHERE state = 'blocked'")
    desk.execute("DELETE FROM hub.notification WHERE kind = %s", autofix.NOTIFICATION)
    failed(checkpoints, session, "guest_unreachable")
    context = type("Job", (), {"config": hub.config, "pool": hub.pool, "clock": hub.clock})()
    off = type("Job", (), {"config": type("C", (), {"features": SWITCHED_OFF})(), "pool": hub.pool})()
    assert jobs.sweep(off) == 0
    assert jobs.sweep(context) == 2  # told; started
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(2,)]
    assert [row[1].split(":")[0] for row in notified(checkpoints)] == ["branch_protected"]
    assert jobs.sweep(context) == 0  # nothing twice


def job(checkpoints: Checkpoints) -> Any:
    hub = checkpoints.outbox.hub
    return type("Job", (), {"config": hub.config, "pool": hub.pool, "clock": hub.clock})()


def test_the_wake_waits_where_it_must(checkpoints: Checkpoints, monkeypatch: Any) -> None:
    """Section 6a: nothing is started without an order waiting, while another writer holds the task row (the next
    report starts it), for a closed task, or for an order whose link is no longer in effect."""
    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    failed(checkpoints, session, "guest_unreachable")
    protected = facts(writable=False, unwritable="branch_protected")
    assert fixed(checkpoints, fix(found=protected))[0]["state"] == "blocked"  # no order: nothing to start
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]
    monkeypatch.setattr(hub_watch, "_task_free", lambda *_args: False)
    assert fixed(checkpoints, fix(key=NEWER, head=HEAD2))[0]["state"] == "ordered"
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]
    monkeypatch.undo()
    # the link is no longer in effect (its only task closed): the sweep leaves the order
    close(checkpoints, task)
    assert jobs.sweep(job(checkpoints)) == 0
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]


def test_the_sweep_never_starts_a_closed_task(checkpoints: Checkpoints) -> None:
    """ADR-608 section 4: a closed task is never woken, also when another open task keeps the link in effect."""
    desk = checkpoints.outbox.desk
    first, _first_session = scene(checkpoints)
    close(checkpoints, first)
    pusher, pusher_session = checkpoints.outbox.session()
    involve(checkpoints, pusher, pusher_session, "pushed")
    fixed(checkpoints, fix())
    adopter, adopter_session = checkpoints.outbox.session()
    checkpoints.outbox.hub.clock.advance(1)
    involve(checkpoints, adopter, adopter_session, "created")
    close(checkpoints, pusher)
    failed(checkpoints, pusher_session, "guest_unreachable")
    assert jobs.sweep(job(checkpoints)) == 0
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", pusher) == [(1,)]
    assert orders(checkpoints) == [("ordered", None, KEY, HEAD, pusher)]


# ---------------------------------------------------------------------------------------- what cannot be done


def test_a_branch_the_task_cannot_write_is_reported_once_per_head(checkpoints: Checkpoints) -> None:
    """Point 6: a fork without the platform's App (and every other unwritable branch) makes no order but one blocked
    row with the sealed step, told once per link, head and reason to the assignee, else the owner; a new head is a new
    occasion; it is never told in a loop, and the link read shows the step."""
    desk = checkpoints.outbox.desk
    task, _session = scene(checkpoints)
    fork = facts(writable=False, unwritable="fork_unwritable", step=STEP)
    for key in (KEY, NEWER, KEY):
        [answer] = fixed(checkpoints, fix(key=key, found=fork))
        assert (answer["state"], answer["reason"], answer["order"]) == ("blocked", "fork_unwritable", None)
    assert orders(checkpoints) == [("blocked", "fork_unwritable", KEY, HEAD, task)]
    assert [row[0] for row in notified(checkpoints)] == [owner(checkpoints, task)]
    [link] = links(checkpoints)
    assert link["auto_fix"]["step"] == {"task_id": task, "sealed": STEP}
    assert (link["auto_fix"]["state"], link["auto_fix"]["reason"]) == ("blocked", "fork_unwritable")
    # a new head: a new occasion, told again; an assignee is told instead of the owner
    assignee = checkpoints.scene.reader.id
    desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", assignee, task)
    fixed(checkpoints, fix(key=THIRD, found=facts(HEAD2, writable=False, unwritable="fork_unwritable", step=STEP)))
    assert [row[0] for row in notified(checkpoints)] == [owner(checkpoints, task), assignee]
    # an unknown word of an older device counts as its failing value
    fixed(checkpoints, fix(key=KEY, found=facts(THIRD, writable=False, unwritable=None)))
    assert orders(checkpoints)[-1][:2] == ("blocked", "identity")
    [(ref,), _identity] = desk.rows(
        "SELECT ref FROM hub.notification WHERE recipient_id = %s AND kind = %s ORDER BY created_at",
        assignee,
        autofix.NOTIFICATION,
    )
    assert notification_kinds._detail(ref) == {"order_id": ref.split(":")[1], "reason": "fork_unwritable"}
    # an assignee who reads the workgroup no more gets no row; the occasion counts as told all the same
    desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", checkpoints.scene.stranger.id, task)
    fixed(checkpoints, fix(key=NEWER, found=facts(HEAD, writable=False, unwritable="not_connected")))
    assert desk.rows("SELECT count(*) FROM hub.pr_link_fix WHERE reason = 'not_connected' AND notified_at IS NOT NULL")
    assert desk.rows(
        "SELECT count(*) FROM hub.notification WHERE recipient_id = %s", checkpoints.scene.stranger.id
    ) == [(0,)]


def test_the_notification_kind_reads_only_its_own_reference() -> None:
    order = uuid7()
    assert notification_kinds._detail(f"no_task:{order}:") == {"order_id": order, "reason": "no_task"}
    for ref in (None, "", f"other:{order}:", "no_task:x:", f"no_task:{order}:x", f"no_task:{order}"):
        assert notification_kinds._detail(ref) is None
    assert notification_kinds.KINDS["pr.conflict_unfixable"].feature == AUTO_FIX_CONFLICTS


# ------------------------------------------------------------------------------------------------------ opt-out


def test_a_person_switches_auto_fix_of_a_pull_request_off_and_on(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """Point 7: a person's `off` outdates an order not handed yet, a handed one runs to its end, no new order is made
    and ADR-608 tells as before; a session's request is refused; every change is audited once; `on` again restores."""
    desk = checkpoints.outbox.desk
    _task, session = scene(checkpoints)
    first = fixed(checkpoints, fix())[0]["order"]
    published.clear()
    status, body = setting(checkpoints, "off")
    assert status == 200, body
    contracts_registry().validate("api/workgroup-pr-link-auto-fix-put.response.json", body)
    assert (body["setting"], body["effective"], body["state"]) == ("off", False, "idle")
    assert orders(checkpoints)[0][0] == "outdated"
    assert setting(checkpoints, "off") == (200, body)  # the same setting changes nothing
    assert [row[3] for row in audit_rows(desk, autofix.AUDIT_SETTING)] == [{"epoch": 1, "setting": "off"}]
    assert "auto_fix" not in watched(checkpoints)["items"][0]
    assert fixed(checkpoints, fix(key=NEWER)) == [None]
    assert len(orders(checkpoints)) == 1
    # a session's agent is refused, in either direction
    agent = session_agent(checkpoints, session)
    assert setting(checkpoints, "on", agent)[0] == 403
    assert setting(checkpoints, "on", checkpoints.scene.reader.browser)[0] == 403
    assert setting(checkpoints, "on")[1]["effective"] is True
    second = fixed(checkpoints, fix(key=NEWER))[0]["order"]
    fixed(checkpoints, fix(key=NEWER, outcome=outcome(second["id"], "handed", session)))
    assert setting(checkpoints, "off")[1]["state"] == "handed"  # a handed order runs to its end
    assert len(audit_rows(desk, autofix.AUDIT_SETTING)) == 3
    path = f"/v1/workgroups/{desk.wg}/pr-links/1/{'A' * 42 + 'Q'}/auto-fix"
    assert error(checkpoints.scene.writer.browser.put(path, json={"setting": "on"}))[0] == 404
    del first


# ----------------------------------------------------------------------------------------------------- visible


def test_the_link_reads_and_the_frame_carry_auto_fix(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """Section 10: the list, one link, the involvement's link and the frame `pr_watch` carry `auto_fix`; a report that
    changes only it sends the frame."""
    desk = checkpoints.outbox.desk
    scene(checkpoints)
    fixed(checkpoints, fix("clean"))
    published.clear()
    fixed(checkpoints, fix("clean"))
    assert [entry for entry in published.items() if entry.frame == hub_watch.FRAME] == []
    order = fixed(checkpoints, fix())[0]["order"]
    frames = [entry.data for entry in published.items() if entry.frame == hub_watch.FRAME]
    assert frames[-1]["auto_fix"]["order"]["id"] == order["id"]
    for data in frames:
        contracts_registry().validate("ws/sse/pr_watch.json", data)
    published.clear()
    fixed(checkpoints, fix(outcome=outcome(order["id"], "handed")))
    [frame] = [entry.data for entry in published.items() if entry.frame == hub_watch.FRAME]
    assert frame["auto_fix"]["state"] == "handed"
    one = error(checkpoints.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}/pr-links/1/{TAG}"))
    involvement = error(checkpoints.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}/pr-involvement/1/{TAG}"))
    assert one[1]["auto_fix"] == involvement[1]["link"]["auto_fix"] == links(checkpoints)[0]["auto_fix"]
    assert one[1]["auto_fix"]["state"] == "handed"


def my_involvement(checkpoints: Checkpoints) -> dict[str, Any]:
    """The link of `GET /v1/me/pr-involvement` for the scene's pull request (the read of `pr show`, ADR-930)."""
    place = f"{checkpoints.outbox.desk.wg}.1.{TAG}"
    status, body = error(checkpoints.scene.reader.browser.get("/v1/me/pr-involvement", params=[("at", place)]))
    assert status == 200, body
    contracts_registry().validate("api/me-pr-involvement.response.json", body)
    [found] = body["places"]
    return cast(dict[str, Any], found["answer"]["link"])


def test_the_persons_involvement_read_carries_auto_fix(checkpoints: Checkpoints) -> None:
    """Section 10: `pr show` reads a link through `GET /v1/me/pr-involvement`; its link carries `auto_fix` as the
    workgroup's reads do (defect found by part C: the route left it out)."""
    scene(checkpoints)
    order = fixed(checkpoints, fix())[0]["order"]
    link = my_involvement(checkpoints)
    assert link["auto_fix"] == links(checkpoints)[0]["auto_fix"]
    assert (link["auto_fix"]["state"], link["auto_fix"]["order"]["id"]) == ("ordered", order["id"])


# ------------------------------------------------------------------------------------------------- switched off


@switched_off
def test_while_the_feature_is_off_nothing_of_it_exists(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """Section 1: no route, no field in an assignment, a report answer or a link read, the field refused in a report,
    no order, and the watch of ADR-608 (its watcher, its closed tasks) as before."""
    desk = checkpoints.outbox.desk
    task, _session = scene(checkpoints)
    [entry] = watched(checkpoints)["items"]
    assert "auto_fix" not in entry
    assert report(checkpoints, fix()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/items/0/auto_fix"]}},
    )
    status, body = report(checkpoints, item())
    assert (status, "auto_fix" in body["items"][0]) == (200, False)
    assert orders(checkpoints) == []
    assert "auto_fix" not in links(checkpoints)[0]
    assert "auto_fix" not in my_involvement(checkpoints)
    assert setting(checkpoints, "off")[0] == 404
    assert recheck(checkpoints)[0] == 404
    # a closed task's link is not read (no read-only assignment)
    close(checkpoints, task)
    assert watched(checkpoints)["items"] == []
    assert [frame for frame in published.items() if "auto_fix" in getattr(frame, "data", {})] == []
    assert hub_watch._fixed(None, ("", 1, TAG), WITHOUT_AUTO_FIX) is hub_watch._ABSENT  # type: ignore[arg-type]
    del desk


def test_constants_of_the_decision() -> None:
    """Section 2 and decision 4: the early reads, the hint gap and the hour of the same head; no switch, no feature."""
    assert (autofix.AGAIN_S, autofix.HINT_GAP_S, autofix.SAME_HEAD_S) == ((15, 30, 60), 30, 3600)
    assert autofix.enabled(None) is False
    assert autofix.enabled(WITHOUT_AUTO_FIX) is False
