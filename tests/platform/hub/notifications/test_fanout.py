"""U-HUB-notifications (whiteboard fan-out): `notify:true` on a new entry gives every reader of its level except the
author a content-free `notification` row and frame, every active session in its scope a durable `session_ping` row
and its device one `ping` hint, and the audit row `whiteboard.notify` (03-api.md sections 4.9, 6.1, 6.2; ADR-020)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.db import kept
from agent_hub.notifications import pings, rules, signals
from agent_hub.push import store
from agent_hub.stream import publish
from agent_runner.reconcile import engine
from tests.platform.hub.conftest import HubHarness, contracts_registry
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.whiteboards.support import Board, id_of, ref_of


def _recipients(board: Board, ref: str) -> set[str]:
    return {str(row[0]) for row in board.rows("SELECT recipient_id FROM hub.notification WHERE ref = %s", ref)}


def _pinged(board: Board, ref: str) -> set[str]:
    return {str(row[0]) for row in board.rows("SELECT session_id FROM hub.session_ping WHERE ref = %s", ref)}


def _frames(recorder: publish.MemoryPublisher, frame: str) -> list[publish.Published]:
    """The published items of one type, each validated against its contract (SSE frame or device hint)."""
    found = [item for item in recorder.items() if item.frame == frame]
    for item in found:
        if item.audience.kind == "device":
            contracts_registry().validate("ws/device/hint.json", {"type": item.frame, **item.data})
        else:
            contracts_registry().validate("ws/sse/frame.json", {"event": item.frame, "data": dict(item.data)})
    return found


def _session(
    scene: Scene, *, wg: str | None = None, device: Actor | None = None, state: str = "working", **kw: Any
) -> tuple[str, str]:
    task, session = scene.start_session(device, wg=wg, **kw)
    if state != "working":
        with scene.world.hub.pool.connection() as connection, connection.transaction():
            connection.execute("UPDATE hub.session SET state = %s WHERE id = %s", (state, session))
    return task, session


def test_each_frame_carries_the_recipients_unread_count(
    board: Board, bound: None, published: publish.MemoryPublisher
) -> None:
    """The count of a frame is the hub's count when its row was read for the frame: it grows with every unread row
    and starts again after the recipient read them (rule E-58: the bell does not count itself)."""
    scene = board.scene
    for expected in (1, 2):
        board.posted(scene.writer, board.entry(scene.writer), notify=[True])
        signals.wait()
        assert [item.data["unread"] for item in _frames(published, "notification")[-2:]] == [expected, expected]
    assert scene.reader.browser.post("/v1/notifications/read", json={"all": True}).json() == {"unread": 0}
    board.posted(scene.writer, board.entry(scene.writer), notify=[True])
    signals.wait()
    frames = {str(item.audience.id): item.data["unread"] for item in _frames(published, "notification")[-2:]}
    assert frames == {scene.reader.id: 1, scene.admin.id: 3}


def test_the_count_of_a_frame_is_read_after_the_commit(
    board: Board, published: publish.MemoryPublisher, hub: HubHarness
) -> None:
    """One connection writes a row while another marks every row read: the frame's count is read after the commit,
    so the last frame carries what `GET /v1/me` says, not the count the writing transaction saw."""
    reader = board.scene.reader
    insert = (
        "INSERT INTO hub.notification (id, recipient_id, kind, org_id, created_at)"
        f" VALUES (%s, %s, 'task.idle', %s, %s) RETURNING {rules.COLUMNS}"
    )
    with hub.pool.connection() as connection:
        connection.execute(insert, (new_id(), reader.id, board.scene.org, hub.clock()))
    with hub.pool.connection() as writing, writing.transaction():
        found = writing.execute(insert, (new_id(), reader.id, board.scene.org, hub.clock())).fetchone()
        assert found is not None
        written = rules.row(found)
        assert store.unread(writing, UUID(reader.id)) == 2  # what the writing transaction sees
        # meanwhile the reader marks every row read (the row being written is not committed yet)
        assert reader.browser.post("/v1/notifications/read", json={"all": True}).json() == {"unread": 0}
    rules.publish_rows([written], hub.pool)
    (frame,) = _frames(published, "notification")
    assert frame.data["unread"] == 1 == reader.browser.get("/v1/me").json()["unread_notifications"]


def test_a_workgroup_entry_notifies_its_readers_and_pings_its_sessions(
    board: Board, bound: None, published: publish.MemoryPublisher, hub: HubHarness
) -> None:
    scene = board.scene
    _task, working = _session(scene)
    _session(scene, state="stopped")
    _session(scene, state="stopping")
    _session(scene, state="failed")
    _task, waiting = _session(scene, placed=False)
    _task, idle_other = _session(scene, device=scene.other_device, state="idle")
    _session(scene, wg=board.other_wg)
    entry = board.posted(scene.writer, board.entry(scene.writer), notify=[True])[0]
    ref = ref_of(entry)
    signals.wait()
    assert _recipients(board, ref) == {scene.admin.id, scene.reader.id}  # not the author, outsider or stranger
    assert _pinged(board, ref) == {working, waiting, idle_other}
    rows = board.rows(
        "SELECT kind, org_id, wg_id, task_id, created_at, read_at FROM hub.notification WHERE ref = %s", ref
    )
    assert {(row[0], str(row[1]), str(row[2]), row[3], row[4], row[5]) for row in rows} == {
        ("whiteboard.entry", scene.org, scene.wg, None, hub.clock(), None)
    }
    frames = _frames(published, "notification")
    assert sorted(str(item.audience.id) for item in frames) == sorted([scene.admin.id, scene.reader.id])
    assert all(item.audience.kind == "user" and item.data["ref"] == ref for item in frames)
    # each frame carries its recipient's unread count (the bell shows it as it is): one unread row each
    assert [item.data["unread"] for item in frames] == [1, 1]
    hints = _frames(published, "ping")
    assert sorted(str(item.audience.id) for item in hints) == sorted([scene.device.id, scene.other_device.id])
    assert all(
        item.data == {"org_id": scene.org, "wg_id": scene.wg, "level": "workgroup", "entry_id": ref} for item in hints
    )
    audit = board.rows(
        "SELECT actor_id, org_id, wg_id, task_id, target_kind, target_id, detail, event_id FROM hub.audit"
        " WHERE action = 'whiteboard.notify'"
    )
    assert [(str(a), str(o), str(w), t, k, i, d, str(e)) for a, o, w, t, k, i, d, e in audit] == [
        (
            scene.writer.id,
            scene.org,
            scene.wg,
            None,
            "whiteboard_entry",
            ref,
            {"level": "workgroup", "recipients": 2},
            id_of(entry),
        )
    ]
    assert board.rows("SELECT notify FROM hub.whiteboard_entry WHERE id = %s", ref) == [(True,)]


def test_an_org_entry_notifies_every_member_and_pings_every_session(
    board: Board, bound: None, published: publish.MemoryPublisher
) -> None:
    scene = board.scene
    _task, in_wg = _session(scene)
    _task, in_other = _session(scene, wg=board.other_wg)
    entry = board.posted(scene.admin, board.entry(scene.admin, level="org"), notify=[True])[0]
    signals.wait()
    ref = ref_of(entry)
    assert _recipients(board, ref) == {scene.writer.id, scene.reader.id, board.outsider.id}
    assert _pinged(board, ref) == {in_wg, in_other}
    assert [item.data for item in _frames(published, "ping")] == [
        {"org_id": scene.org, "level": "org", "entry_id": ref}
    ]
    rows = board.rows("SELECT DISTINCT wg_id, task_id FROM hub.notification WHERE ref = %s", ref)
    assert rows == [(None, None)]


def test_a_task_entry_pings_only_the_sessions_of_the_task(
    board: Board, bound: None, published: publish.MemoryPublisher
) -> None:
    scene = board.scene
    task, session = _session(scene)
    _session(scene, device=scene.other_device)
    entry = board.posted(scene.writer, board.entry(scene.writer, level="task", task=task), notify=[True])[0]
    signals.wait()
    ref = ref_of(entry)
    assert _recipients(board, ref) == {scene.admin.id, scene.reader.id}
    assert _pinged(board, ref) == {session}
    assert [(str(item.audience.id), item.data) for item in _frames(published, "ping")] == [
        (scene.device.id, {"org_id": scene.org, "wg_id": scene.wg, "task_id": task, "level": "task", "entry_id": ref})
    ]
    assert board.rows("SELECT DISTINCT level FROM hub.session_ping WHERE ref = %s", ref) == [("task",)]


def test_without_notify_or_for_a_known_entry_nobody_is_notified(
    board: Board, bound: None, published: publish.MemoryPublisher
) -> None:
    scene = board.scene
    _session(scene)
    quiet = board.posted(scene.writer, board.entry(scene.writer), notify=[False])[0]
    again = board.event(scene.writer, "whiteboard.entry", ref_of(quiet), wg=board.other_wg)
    board.posted(scene.writer, again, notify=[True])
    signals.wait()
    assert board.rows("SELECT count(*) FROM hub.notification") == [(0,)]
    assert board.rows("SELECT count(*) FROM hub.session_ping") == [(0,)]
    assert board.rows("SELECT count(*) FROM hub.audit WHERE action = 'whiteboard.notify'") == [(0,)]
    assert _frames(published, "notification") == []
    assert _frames(published, "ping") == []


def test_an_entry_without_readers_is_still_audited(board: Board, bound: None) -> None:
    lonely = board.scene.world.public_org()
    event = lonely.event(lonely.founder, "whiteboard.entry", ref=new_id())
    response = lonely.founder.browser.post("/v1/events", json={"events": [{"event": event, "notify": True}]})
    assert response.status_code == 200, response.text
    assert board.rows("SELECT detail FROM hub.audit WHERE action = 'whiteboard.notify'") == [
        ({"level": "org", "recipients": 0},)
    ]


def test_durable_pings_reach_the_device_state(board: Board, hub: HubHarness) -> None:
    scene = board.scene
    _task, session = _session(scene)
    _task, ended = _session(scene)
    entry = board.posted(scene.writer, board.entry(scene.writer), notify=[True])[0]  # no worker bound: no hint
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", (ended,))
    fleet = Fleet(scene.world)
    client = fleet.client(scene.device)
    state = client.get("/v1/device/state").json()
    [ping] = state["pings"]
    assert ping == {
        "ping_id": ping["ping_id"],
        "session_id": session,
        "kind": "whiteboard.entry",
        "level": "workgroup",
        "ref": ref_of(entry),
        "created_at": ping["created_at"],
    }
    other = fleet.client(scene.other_device).get("/v1/device/state").json()
    assert other["pings"] == []
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.session_ping SET delivered_at = %s", (hub.clock(),))
    assert client.get("/v1/device/state").json()["pings"] == []


def test_notifications_and_pings_hold_no_content(board: Board) -> None:
    """Spaltenprüfung: the two tables have exactly their content-free columns, and the stored values are IDs,
    closed kinds and times only."""
    scene = board.scene
    _session(scene)
    board.posted(scene.writer, board.entry(scene.writer), notify=[True])
    columns = {
        table: [
            row[0]
            for row in board.rows(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = %s"
                " ORDER BY ordinal_position",
                table,
            )
        ]
        for table in ("notification", "session_ping")
    }
    # of the end of a step (ADR-4685)
    delivery = ["attempts", "next_at", "gave_up_at", "gave_up_reason", "step_ended_at"]
    assert columns == {
        "notification": ["id", "recipient_id", "kind", "org_id", "wg_id", "task_id", "ref", "created_at", "read_at"],
        "session_ping": ["id", "session_id", "kind", "level", "ref", "created_at", "delivered_at", *delivery],
    }
    texts = board.rows("SELECT kind, ref FROM hub.notification UNION ALL SELECT kind, ref FROM hub.session_ping")
    assert texts
    assert all(kind == "whiteboard.entry" and uuid.UUID(ref) for kind, ref in texts)


def test_a_task_of_another_workgroup_gets_no_entry_and_no_ping(
    board: Board, bound: None, published: publish.MemoryPublisher
) -> None:
    scene = board.scene
    task, _id = _session(scene)  # a task of `wg`; the writer also writes `other_wg`
    foreign = board.entry(scene.writer, level="task", task=task, wg=board.other_wg)
    board.posted(scene.writer, foreign, notify=[True])
    signals.wait()
    ref = ref_of(foreign)
    assert board.rows("SELECT count(*) FROM hub.whiteboard_entry WHERE id = %s", ref) == [(0,)]
    assert _pinged(board, ref) == set()
    assert _recipients(board, ref) == set()
    assert _frames(published, "ping") == []


def test_a_repeated_entry_id_does_not_resend_the_original(
    board: Board, bound: None, published: publish.MemoryPublisher
) -> None:
    scene = board.scene
    _session(scene)
    original = board.posted(scene.admin, board.entry(scene.admin, level="org"), notify=[True])[0]
    signals.wait()
    before = len(published.items())
    again = board.event(scene.writer, "whiteboard.entry", ref_of(original), wg=board.other_wg)
    board.posted(scene.writer, again, notify=[True])
    signals.wait()
    assert len(published.items()) == before + 1  # only the event frame of the new event
    assert [item.frame for item in published.items()[before:]] == ["event"]


def test_pings_of_a_stopping_session_stay_listed(board: Board, hub: HubHarness) -> None:
    scene = board.scene
    _task, session = _session(scene)
    board.posted(scene.writer, board.entry(scene.writer), notify=[True])
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.session SET state = 'stopping' WHERE id = %s", (session,))
    listed = Fleet(scene.world).client(scene.device).get("/v1/device/state").json()["pings"]
    assert [ping["session_id"] for ping in listed] == [session]


def test_given_up_wakes_leave_room_for_newer_pings(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full page holds the newest open wake and the newest whiteboard ping although older ones and wakes the hub gave
    up wait too; the given-up ones come last (to-do of ADR-4685)."""
    scene = board.scene
    _task, session = _session(scene)
    names = ("gave-up-1", "gave-up-2", "entry-1", "entry-2", "wake-1", "wake-2")  # from the oldest to the newest
    with hub.pool.connection() as connection, connection.transaction():
        for age, name in enumerate(names):
            step, gave_up = not name.startswith("entry"), name.startswith("gave-up")
            at = hub.clock() - timedelta(minutes=len(names) - age)
            connection.execute(
                "INSERT INTO hub.session_ping"
                " (id, session_id, kind, level, ref, created_at, attempts, gave_up_at, gave_up_reason)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    new_id(),
                    session,
                    "operation.finished" if step else "whiteboard.entry",
                    None if step else "workgroup",
                    name,
                    at,
                    1 if step and name != "wake-2" else None,  # that one was not asked for yet
                    at if gave_up else None,
                    "undelivered" if gave_up else None,
                ),
            )

    assert _page(board, hub) == ["wake-1", "wake-2", "entry-1", "entry-2", "gave-up-1", "gave-up-2"]
    monkeypatch.setattr(pings, "STATE_LIMIT", 3)
    assert _page(board, hub) == ["wake-1", "wake-2", "entry-2"]
    monkeypatch.setattr(pings, "STATE_LIMIT", 5)  # the last place goes through the given-up ones
    pages = _rounds(board, hub, 2)
    assert all(page[:4] == ["wake-1", "wake-2", "entry-1", "entry-2"] and len(page) == 5 for page in pages)
    assert {page[4] for page in pages} == {"gave-up-1", "gave-up-2"}


def test_more_given_up_wakes_than_a_page_holds_hide_no_newer_ping(board: Board, hub: HubHarness) -> None:
    """More than `STATE_LIMIT` older wakes the hub gave up stay undelivered for good: the newest wake and the newest
    whiteboard ping are listed on every page all the same, the newest given-up ones fill the front of the page, and the
    older ones have their turn in its last part."""
    scene = board.scene
    _task, session = _session(scene)
    given_up = pings.STATE_LIMIT + 100
    insert = (
        "INSERT INTO hub.session_ping"
        " (id, session_id, kind, level, ref, created_at, attempts, gave_up_at, gave_up_reason)"
    )
    now = hub.clock()
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            f"{insert} SELECT md5('given-up-' || n)::uuid, %s, 'operation.finished', NULL, 'given-up-' || n,"
            " %s - make_interval(secs => 10000 - n), 3, %s, 'undelivered' FROM generate_series(1, %s) n",
            (session, now, now, given_up),
        )
        for kind, level, ref in (("operation.finished", None, "wake"), ("whiteboard.entry", "workgroup", "entry")):
            connection.execute(
                f"{insert} VALUES (%s, %s, %s, %s, %s, %s, %s, NULL, NULL)",
                (new_id(), session, kind, level, ref, now, None if level else 1),
            )
    front = pings.STATE_LIMIT - pings.STATE_LIMIT // pings.TURNING_SHARE
    newest = [f"given-up-{n}" for n in range(given_up - front + 3, given_up + 1)]
    pages = _rounds(board, hub, given_up + 2 - front)
    assert len(pages[0]) == pings.STATE_LIMIT  # the last turn of a round shows the rest, here fewer than it could
    for page in pages:
        assert (page[:2], page[-len(newest) :]) == (["wake", "entry"], newest)
    assert {ref for page in pages for ref in page} == {"wake", "entry", *(f"given-up-{n + 1}" for n in range(given_up))}


def _waiting(hub: HubHarness, session: str, name: str, count: int, *, entry: bool = False, age: int = 0) -> None:
    """`count` undelivered pings `<name>-<n>` of the session, a second apart, the newest (`n` = `count`) `age` seconds
    old: open wakes, or whiteboard pings (`entry`)."""
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at)"
            " SELECT md5(%(name)s::text || '-' || n)::uuid, %(session)s::uuid, %(kind)s, %(level)s,"
            " %(name)s::text || '-' || n,"
            " %(now)s::timestamptz - make_interval(secs => %(age)s + %(count)s - n)"
            " FROM generate_series(1, %(count)s::int) n",
            {
                "name": name,
                "session": session,
                "kind": "whiteboard.entry" if entry else "operation.finished",
                "level": "workgroup" if entry else None,
                "now": hub.clock(),
                "age": age,
                "count": count,
            },
        )


def _page(board: Board, hub: HubHarness, *, after: float = 0) -> list[str]:
    """The refs of the page the scene's device gets `after` seconds: what `GET /v1/device/state` reads and stores for
    it. The read alone changes nothing, so a second one gives the same page."""
    now, device = hub.clock() + timedelta(seconds=after), UUID(board.scene.device.id)
    with hub.pool.connection() as connection:
        rows = kept.rows(connection, pings.undelivered_read(device, now))
        page = pings.listed(rows)
        assert page == pings.undelivered(connection, device, now)
        turn = pings.next_turn(rows, now)
        if turn is not None:
            pings.keep_turn(connection, device, turn)
    assert len({item["ping_id"] for item in page}) == len(page) <= pings.STATE_LIMIT
    return [item["ref"] for item in page]


def _two_rounds(left_out: int, distance: int = pings.TURN_SECONDS) -> int:
    """The seconds of two rounds through `left_out` pings for a device that reads every `distance` seconds: a turn goes
    on until the first read after its end, the first one of a round lasts up to twice as long, and the next round
    begins with the read after that."""
    turns = -(-left_out // (pings.STATE_LIMIT // pings.TURNING_SHARE))
    turn, first = (-(-seconds // distance) * distance for seconds in (pings.TURN_SECONDS, 2 * pings.TURN_SECONDS))
    return 2 * (first + (turns - 1) * turn + distance)


def _rounds(board: Board, hub: HubHarness, left_out: int, *, begin: int = 0) -> list[list[str]]:
    """The pages of two rounds through the `left_out` pings from `begin` on, one read per turn; nobody acknowledges any
    of them."""
    end = begin + _two_rounds(left_out)
    return [_page(board, hub, after=after) for after in range(begin, end, pings.TURN_SECONDS)]


@pytest.mark.parametrize("hold", ["credit_exhausted", "budget_exceeded", "refused turn"])
def test_the_wakes_of_a_session_that_holds_its_prompts_hide_no_other_ping(
    board: Board, hub: HubHarness, hold: str
) -> None:
    """A session that holds its prompts keeps its wakes open without an attempt and without an end: more than a page of
    them, all newer, hides neither an older whiteboard ping nor an older wake of other sessions, and they still fill
    the room that is left. When the hold ends, its newest wake is listed and the others still are."""
    _task, held = _session(board.scene, state="idle")
    _task, other = _session(board.scene)
    hold_sql = "UPDATE hub.session SET state_reason = %s, retry_wait_until = %s WHERE id = %s"
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            hold_sql, (None, hub.clock() + timedelta(hours=1), held) if hold == "refused turn" else (hold, None, held)
        )
    newest = pings.STATE_LIMIT + 100
    _waiting(hub, held, "held", newest)
    _waiting(hub, other, "entry", 1, entry=True, age=86_400)
    _waiting(hub, other, "wake", 1, age=86_400)
    listed = _page(board, hub)
    assert len(listed) == pings.STATE_LIMIT
    assert {"entry-1", "wake-1", f"held-{newest}"} <= set(listed)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(hold_sql, (None, None, held))
    listed = _page(board, hub)
    assert len(listed) == pings.STATE_LIMIT
    assert {"entry-1", "wake-1", f"held-{newest}"} <= set(listed)


def test_a_session_suspended_without_a_reason_holds_nothing_while_its_access_order_waits(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a reason the session is not paused for model quota, so its wake goes before the newer ones of a session
    that holds its prompts."""
    _task, held = _session(board.scene, state="idle")
    _task, plain = _session(board.scene, state="suspended")
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.session SET state_reason = 'credit_exhausted' WHERE id = %s", (held,))
        connection.execute("UPDATE hub.session SET state_reason = NULL WHERE id = %s", (plain,))
        connection.execute(
            "INSERT INTO hub.session_access (session_id, seq, kind, source, key, wait, cause, applied, decided_at)"
            " VALUES (%s, 1, NULL, NULL, NULL, jsonb_build_object('until', NULL, 'dfx_choice', false), '{}', true, %s)"
            " ON CONFLICT (session_id) DO UPDATE SET seq = hub.session_access.seq + 1, kind = NULL, source = NULL,"
            " key = NULL, wait = EXCLUDED.wait",
            (plain, hub.clock()),
        )
    _waiting(hub, held, "held", 3)
    _waiting(hub, plain, "plain", 1, age=3600)
    monkeypatch.setattr(pings, "STATE_LIMIT", 1)
    assert _page(board, hub) == ["plain-1"]


def test_every_kind_and_every_session_has_its_turn_on_a_full_page(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One session with many newer pings of both kinds hides no older one of another session, and a resting session,
    which reads a whiteboard ping only with its next prompt, gives way in the same turn."""
    _task, busy = _session(board.scene)
    _task, quiet = _session(board.scene, state="idle")
    _waiting(hub, busy, "busy-wake", 10)
    _waiting(hub, busy, "busy-entry", 10, entry=True)
    _waiting(hub, quiet, "quiet-wake", 1, age=3600)
    _waiting(hub, quiet, "quiet-entry", 1, entry=True, age=3600)
    monkeypatch.setattr(pings, "STATE_LIMIT", 8)  # two of them go through the pings left out
    front = ["quiet-wake-1", "busy-wake-9", "busy-wake-10", "quiet-entry-1", "busy-entry-9", "busy-entry-10"]
    for page in _rounds(board, hub, 16):
        assert ([ref for ref in page if ref in front], len(page)) == (front, 8)
    monkeypatch.setattr(pings, "STATE_LIMIT", 2)
    _waiting(hub, quiet, "new-entry", 1, entry=True)
    assert _page(board, hub) == ["busy-wake-10", "busy-entry-10"]


def test_the_close_of_an_open_step_is_listed_as_a_wake(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ping that a person closed a step a resting session recorded has the end of the step and wakes the session:
    newer whiteboard entries of other sessions hide it on no page, while a ping of an entry of a task stays one."""
    step, _session_of_it = _session(board.scene)
    _task, resting = _session(board.scene, state="idle")
    _task, busy = _session(board.scene)
    entry = new_id()
    with hub.pool.connection() as connection, connection.transaction():
        at = hub.clock() - timedelta(hours=1)
        for ref, ended in ((step, at), (entry, None)):
            connection.execute(
                "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, step_ended_at)"
                " VALUES (%s, %s, 'whiteboard.entry', 'task', %s, %s, %s)",
                (new_id(), resting, str(ref), at, ended),
            )
    _waiting(hub, busy, "entry", 10, entry=True)
    monkeypatch.setattr(pings, "STATE_LIMIT", 2)
    assert _page(board, hub) == [str(step), "entry-10"]


def test_a_kind_alone_takes_the_whole_page(board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The share of a kind is no fixed part: what the other kind does not need is not left empty."""
    _task, session = _session(board.scene)
    _waiting(hub, session, "entry", 10, entry=True)
    monkeypatch.setattr(pings, "STATE_LIMIT", 6)
    pages = _rounds(board, hub, 5)
    assert all(page[1:] == [f"entry-{n}" for n in range(6, 11)] for page in pages)
    assert {page[0] for page in pages} == {f"entry-{n}" for n in range(1, 6)}


def _stalled(board: Board, hub: HubHarness) -> tuple[str, str]:
    """A page of eight pings nobody acknowledges: the newer closes of an open step for four suspended sessions whose VM
    finds no room, and newer whiteboard pings of four resting ones. Behind it waits an older close of a step for a
    resting session that can run. The refs of the newer closes' step and of the older one."""
    newer, older = (_session(board.scene)[0] for _ in range(2))
    suspended = [_session(board.scene, state="suspended")[1] for _ in range(4)]
    resting = [_session(board.scene, state="idle")[1] for _ in range(4)]
    _task, runnable = _session(board.scene, state="idle")
    with hub.pool.connection() as connection, connection.transaction():
        for session, ref, age in (*((session, newer, 60) for session in suspended), (runnable, older, 7200)):
            at = hub.clock() - timedelta(seconds=age)
            connection.execute(
                "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, step_ended_at)"
                " VALUES (%s, %s, 'whiteboard.entry', 'task', %s, %s, %s)",
                (new_id(), session, ref, at, at),
            )
    for number, session in enumerate(resting):
        _waiting(hub, session, f"entry-{number}", 1, entry=True, age=60)
    return newer, older


@pytest.mark.parametrize("distance", [30, 31, 45, 60, 75, 90])
def test_an_older_close_behind_a_stalled_page_is_listed_without_an_acknowledgement(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch, distance: int
) -> None:
    """The page is read again and again and nobody acknowledges anything: the older close of the session that can run is
    listed within two rounds, whatever the distance between two reads is, and comes again later."""
    _newer, older = _stalled(board, hub)
    monkeypatch.setattr(pings, "STATE_LIMIT", 8)
    bound = _two_rounds(3, distance)
    pages = {after: _page(board, hub, after=after) for after in range(0, 2 * bound, distance)}
    assert {len(page) for page in pages.values()} == {7, 8}  # two of the three left out, then the third
    assert any(older in page for after, page in pages.items() if after < bound)
    assert any(older in page for after, page in pages.items() if after >= bound)
    assert board.rows("SELECT count(*) FROM hub.session_ping WHERE delivered_at IS NOT NULL") == [(0,)]


def test_a_fresh_wake_is_on_every_page_while_a_stalled_one_turns(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turning part takes no place of a fresh ping: a wake and a whiteboard ping written now are on the next page
    and on every later one of the round."""
    _stalled(board, hub)
    _task, session = _session(board.scene, state="idle")
    monkeypatch.setattr(pings, "STATE_LIMIT", 8)
    assert len(_page(board, hub)) == 8
    _waiting(hub, session, "fresh-wake", 1)
    _waiting(hub, session, "fresh-entry", 1, entry=True)
    assert all({"fresh-wake-1", "fresh-entry-1"} <= set(page) for page in _rounds(board, hub, 5))


def test_a_given_up_wake_behind_unread_entries_of_resting_sessions_is_listed(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A device that comes back gets the wake the hub gave up although more unread whiteboard entries than a page holds
    wait for sessions that rest."""
    _task, resting = _session(board.scene, state="idle")
    _task, missed = _session(board.scene, state="idle")
    _waiting(hub, resting, "entry", 20, entry=True)
    _waiting(hub, missed, "given-up", 1, age=7200)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.session_ping SET gave_up_at = %s, gave_up_reason = 'device_offline' WHERE session_id = %s",
            (hub.clock(), missed),
        )
    monkeypatch.setattr(pings, "STATE_LIMIT", 8)
    assert any("given-up-1" in page for page in _rounds(board, hub, 15))


def test_a_round_grows_with_the_pings_left_out(board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A round has a turn for each of the pings left out, also after one more was written."""
    _task, session = _session(board.scene, state="idle")
    _waiting(hub, session, "entry", 40, entry=True)
    monkeypatch.setattr(pings, "STATE_LIMIT", 8)
    expected = {f"entry-{n}" for n in range(1, 41)}
    pages = _rounds(board, hub, 34)
    assert {ref for page in pages for ref in page} == expected
    assert all(len(page) == 8 for page in pages)
    _waiting(hub, session, "newer", 1, entry=True)
    assert {ref for page in _rounds(board, hub, 35, begin=_two_rounds(34)) for ref in page} == {*expected, "newer-1"}


@pytest.mark.parametrize("distance", [30, 31, 33, 45, 55, 66, 89, 90])
def test_reads_at_any_distance_up_to_a_turn_list_every_ping_within_two_rounds(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch, distance: int
) -> None:
    """Many more pings are left out than two turns hold (34 with two at each turn): with every steady rhythm of the
    reads each of them is listed within the bound."""
    _task, session = _session(board.scene, state="idle")
    _waiting(hub, session, "entry", 40, entry=True)
    monkeypatch.setattr(pings, "STATE_LIMIT", 8)
    pages = [_page(board, hub, after=after) for after in range(0, _two_rounds(34, distance), distance)]
    assert {ref for page in pages for ref in page} == {f"entry-{n}" for n in range(1, 41)}


@pytest.mark.parametrize("distance", [180, 270, 300, 540])
def test_a_slow_device_gets_another_turn_with_every_read(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch, distance: int
) -> None:
    """Six pings left out need three turns. A device that reads less often than once per turn skips none: the turn goes
    on from the last ping it was shown, so after two rounds of reads it got each of them."""
    _task, session = _session(board.scene, state="idle")
    _waiting(hub, session, "entry", 12, entry=True)
    monkeypatch.setattr(pings, "STATE_LIMIT", 8)
    pages = [_page(board, hub, after=read * distance) for read in range(8)]
    assert {ref for page in pages for ref in page} == {f"entry-{n}" for n in range(1, 13)}


def test_a_turn_lasts_as_long_as_a_runner_with_a_run_of_a_minute_needs_between_two_reads() -> None:
    """A runner stores the pings of a state at the end of a run, so it applies a page of every turn while its runs take
    up to a minute."""
    assert engine.PERIOD_S + 60 == pings.TURN_SECONDS


def test_every_ping_gets_its_page_while_the_held_ones_stay(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Page after page is delivered, the first acknowledgement of each page twice: every ping of a session that can take
    it was listed in the end, although the held ones are never delivered."""
    _task, held = _session(board.scene, state="idle")
    sessions = [_session(board.scene)[1] for _ in range(3)]
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.session SET state_reason = 'credit_exhausted' WHERE id = %s", (held,))
    _waiting(hub, held, "held", 20)
    expected: set[str] = set()
    for number, session in enumerate(sessions):
        for name, entry in ((f"wake-{number}", False), (f"entry-{number}", True)):
            _waiting(hub, session, name, 3, entry=entry, age=3600 * number)
            expected |= {f"{name}-{n}" for n in range(1, 4)}
    monkeypatch.setattr(pings, "STATE_LIMIT", 4)
    seen: set[str] = set()
    for _ in range(6):  # 18 pings, three at the front of a page
        page = [ref for ref in _page(board, hub) if not ref.startswith("held")]
        assert not seen & set(page)
        seen |= set(page)
        with hub.pool.connection() as connection, connection.transaction():
            for refs in (page[:1], page):
                connection.execute(
                    "UPDATE hub.session_ping SET delivered_at = %s WHERE ref = ANY(%s) AND delivered_at IS NULL",
                    (hub.clock(), refs),
                )
    assert seen == expected
    assert all(ref.startswith("held") for ref in _page(board, hub))
