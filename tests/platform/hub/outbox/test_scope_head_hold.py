"""U-HUB-outbox-scope-head (rule E-87, ADR-1191 sections 3 and 6): what a push does while it holds the scope head of
its workgroup.

The scope head of a workgroup (`hub.scope_head`) is the one row every event of the workgroup takes its `scope_seq`
from: a push holds it from the call that creates and locks it (`agent_hub.events.store._lock_heads`, or the first
statement of its last pipeline, `send_events`: `test_heads_last.py`) to its commit, and every other push, registration
and event of the workgroup waits for it meanwhile. Measured on the push's thread: the statements the push runs from that
call to its commit, its commit included. Held: their number does not grow with the events of the push (the heads with
the rows and their notifications are one statement, the bookkeeping another), every event of the push gets its
`scope_seq` without a gap and in the order of the push, and every body of the push is checked before the lock.

The whole push, measured as the statements of its request: a push of forty session events runs the same statements
as one of a single event (the checks read once per push what they read per event before), and a push of only resends
is answered without a lock and without a write.
"""

from __future__ import annotations

import threading
import time
from threading import local
from typing import Any

import pytest

from agent_hub.errors import HubError
from agent_hub.events import store
from agent_hub.http import timing
from agent_hub.outbox import bodies, process
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox

ROUTE = "/v1/device/outbox"
LOCKED_STATEMENTS = 4
"""The most statements a push of only events runs from the lock of its scope heads to its commit: the heads with the
events and their notifications, the receipts with the stream position, the one wait for both and the commit."""
PUSH_STATEMENTS = 18
"""The most statements a whole push of only session events runs, whatever their number: the device's sign-in (3) and
the push's transaction (15). Develop before this change ran 29 for one event and 419 for forty (10 per event)."""
RESEND_STATEMENTS = 11
"""The most statements a push of only resends runs: the device's sign-in (3), the push's transaction with its one read
(3) and the pipeline's own `request.write` row, which the windowed log writes at most once per window (5)."""


class Holds:
    """The statements of the push between the lock of its scope heads and its commit (module docstring), and the
    bodies checked while the lock was held."""

    def __init__(self) -> None:
        self.found: list[int] = []
        self.parsed_under_lock = 0
        self.pushes: dict[int, list[str]] = {}
        """The statements of every push, in their order, by the push (its whole request: the device's sign-in too)."""
        self._local = local()

    def last(self) -> list[str]:
        """The statements of the newest push."""
        return list(self.pushes.values())[-1]

    def locked(self) -> None:
        owner = timing.CURRENT.get()
        self._local.begun = 0 if owner is None else owner.statements

    def holding(self) -> bool:
        return getattr(self._local, "begun", None) is not None

    def ended(self) -> None:
        begun = getattr(self._local, "begun", None)
        if begun is None:
            return
        self._local.begun = None
        owner = timing.CURRENT.get()
        self.found.append((0 if owner is None else owner.statements) - begun)


@pytest.fixture
def holds(monkeypatch: pytest.MonkeyPatch) -> Holds:
    found = Holds()
    lock_heads, done, parse = store._lock_heads, timing.statement_done, bodies.parse
    send_events = process.send_events

    def measured_lock(*args: Any, **kwargs: Any) -> Any:
        found.locked()
        return lock_heads(*args, **kwargs)

    def measured_send(*args: Any, **kwargs: Any) -> Any:
        found.locked()
        return send_events(*args, **kwargs)

    def measured_done(query: Any, seconds: float, **kwargs: Any) -> None:
        done(query, seconds, **kwargs)
        owner = timing.CURRENT.get()
        if owner is not None and owner.route == ROUTE and not owner.answered:
            fixed = kwargs.get("fixed")
            shape = fixed if fixed is not None else timing.command_shape(query) if kwargs.get("command") else None
            found.pushes.setdefault(id(owner), []).append((shape or timing.shape_of(query)).text)
        # the route's transaction commits when its block ends, on the thread of the push: the hold ends with it
        if kwargs.get("command") and timing.command_shape(query).text == "COMMIT":
            found.ended()

    def measured_parse(*args: Any, **kwargs: Any) -> Any:
        if found.holding():
            found.parsed_under_lock += 1
        return parse(*args, **kwargs)

    monkeypatch.setattr(store, "_lock_heads", measured_lock)
    monkeypatch.setattr(process, "send_events", measured_send)
    monkeypatch.setattr(timing, "statement_done", measured_done)
    monkeypatch.setattr("agent_hub.outbox.process.parse", measured_parse)
    return found


@pytest.mark.parametrize("events", [1, 40])
def test_a_push_runs_a_fixed_number_of_statements_under_the_scope_head(
    outbox: Outbox, holds: Holds, events: int
) -> None:
    sessions = [outbox.session()[1] for _ in range(3)]
    ids: list[str] = []
    items = []
    for seq in range(1, events + 1):
        event = outbox.scene.session_event(outbox.device, sessions[seq % 3])
        ids.append(event["header"]["id"])
        items.append(outbox.event(seq, event))
    assert {status for _seq, status, _error in outbox.statuses(*items)} == {"ok"}
    assert len(holds.found) == 1
    assert holds.found[0] <= LOCKED_STATEMENTS, f"statements under the scope head: {holds.found}"
    assert holds.parsed_under_lock == 0
    rows = outbox.desk.rows(
        "SELECT id::text, scope_seq FROM hub.event WHERE scope_id = %s ORDER BY scope_seq", outbox.desk.wg
    )
    assert [row[0] for row in rows] == ids
    assert [row[1] for row in rows] == list(range(1, events + 1))


def test_the_events_of_two_pushes_follow_each_other_without_a_gap(outbox: Outbox, holds: Holds) -> None:
    session = outbox.session()[1]
    first = [outbox.scene.session_event(outbox.device, session) for _ in range(3)]
    second = [outbox.scene.session_event(outbox.device, session) for _ in range(4)]
    assert {status for _seq, status, _error in outbox.statuses(*map(outbox.event, (1, 2, 3), first))} == {"ok"}
    # the second push repeats the last item of the first (a resend) and brings four new events
    fresh = (outbox.event(seq, event) for seq, event in zip((4, 5, 6, 7), second, strict=True))
    pushed = [outbox.event(3, first[2]), *fresh]
    statuses = outbox.statuses(*pushed)
    assert statuses == [(3, "replayed", None), *((seq, "ok", None) for seq in (4, 5, 6, 7))]
    rows = outbox.desk.rows(
        "SELECT id::text, scope_seq FROM hub.event WHERE scope_id = %s ORDER BY scope_seq", outbox.desk.wg
    )
    assert [row[0] for row in rows] == [event["header"]["id"] for event in [*first, *second]]
    assert [row[1] for row in rows] == list(range(1, 8))
    assert max(holds.found) <= LOCKED_STATEMENTS


def test_a_push_of_one_event_and_one_of_forty_run_the_same_statements(outbox: Outbox, holds: Holds) -> None:
    sessions = [outbox.session()[1] for _ in range(3)]
    events = [outbox.scene.session_event(outbox.device, sessions[seq % 3]) for seq in range(42)]
    # the first push of the device creates its stream row and warms the hub's caches
    assert outbox.statuses(outbox.event(1, events[0])) == [(1, "ok", None)]
    assert outbox.statuses(outbox.event(2, events[1])) == [(2, "ok", None)]
    one = holds.last()
    pushed = [outbox.event(seq, event) for seq, event in enumerate(events[2:], start=3)]
    assert {status for _seq, status, _error in outbox.statuses(*pushed)} == {"ok"}
    forty = holds.last()
    # the checks read the replays, the sessions, the epochs and the platform log once per push, not once per event
    assert sorted(forty) == sorted(one), (one, forty)
    assert len(forty) <= PUSH_STATEMENTS, forty


def test_a_push_of_only_resends_is_answered_without_a_lock_or_a_write(outbox: Outbox, holds: Holds) -> None:
    session = outbox.session()[1]
    items = [outbox.event(seq, outbox.scene.session_event(outbox.device, session)) for seq in (1, 2, 3)]
    assert {status for _seq, status, _error in outbox.statuses(*items)} == {"ok"}
    answer = outbox.ok(*items[1:])
    replayed = [{"origin_seq": seq, "status": "replayed"} for seq in (2, 3)]
    assert answer == {"acked_through": 3, "results": replayed}
    resend = holds.last()
    assert len(resend) <= RESEND_STATEMENTS, resend
    assert not [text for text in resend if "FOR UPDATE" in text or ("UPDATE hub.device_stream" in text)]
    assert not [text for text in resend if any(table in text for table in ("hub.event", "hub.scope_head"))]
    # another text under a known origin_seq is still refused, also on this way
    response = outbox.push(outbox.event(2, outbox.scene.session_event(outbox.device, session)))
    assert (response.status_code, response.json()) == (409, {"error": "origin_seq_conflict"})
    assert outbox.position() == 3


def test_a_run_named_with_two_tasks_in_one_push_keeps_its_first_task(outbox: Outbox) -> None:
    """ADR-691: the events of a push are written together after their checks; the second `ci.check` of a run with
    another task is refused all the same (`author_not_writer`, the one-by-one pass of the push), and the run stays
    bound to the task of its first event."""
    task, session = outbox.session()
    other_task, other_session = outbox.session()
    run = new_id()
    first = outbox.scene.wg_event(outbox.device, store.CI_CHECK, task=task, session=session, ref=run)
    second = outbox.scene.wg_event(outbox.device, store.CI_CHECK, task=other_task, session=other_session, ref=run)
    assert outbox.statuses(outbox.event(1, first), outbox.event(2, second)) == [
        (1, "ok", None),
        (2, "rejected", "author_not_writer"),
    ]
    stored = outbox.desk.rows("SELECT task_id::text FROM hub.event WHERE kind = %s AND ref = %s", store.CI_CHECK, run)
    assert stored == [(task,)]


def test_a_session_event_with_an_empty_session_or_task_is_read_one_by_one_and_refused_alone(
    outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`check_header` takes an empty `session` and `task` (`uuid_or_empty`), so a session event may name none: the
    call's one read of the sessions (`_Facts`) leaves such a header out (`_as_uuid`), and its session is read one by
    one with the statement of before (`store.session_device`). That statement refuses the empty text as no UUID, a
    refusal of the item's content (`DATA_REFUSALS`): the item alone is rejected, the others of the push are stored."""
    task, session = outbox.session()
    asked: list[tuple[object, object]] = []
    one_by_one = store.session_device

    def counted(connection: Any, header: Any) -> str | None:
        asked.append((header["session"], header["task"]))
        return one_by_one(connection, header)

    monkeypatch.setattr(store, "session_device", counted)
    kind = "session.output"
    good = [outbox.scene.session_event(outbox.device, session) for _ in range(2)]
    no_session = outbox.scene.wg_event(outbox.device, kind, task=task, session="")
    no_task = outbox.scene.wg_event(outbox.device, kind, task="", session=session)
    items = [outbox.event(seq, event) for seq, event in enumerate((good[0], no_session, no_task, good[1]), start=1)]
    assert outbox.statuses(*items) == [
        (1, "ok", None),
        (2, "rejected", "request_invalid"),
        (3, "rejected", "request_invalid"),
        (4, "ok", None),
    ]
    # the call's one read took the two good events; the two others were read one by one, in the batch and again in
    # the one-by-one pass of the push after the batch was refused
    assert set(asked) == {("", task), (session, "")}
    rows = outbox.desk.rows("SELECT id::text FROM hub.event WHERE scope_id = %s ORDER BY scope_seq", outbox.desk.wg)
    assert rows == [(event["header"]["id"],) for event in good]


def test_a_concurrent_identical_event_gives_its_seq_back_and_the_new_ones_follow_without_a_gap(
    outbox: Outbox,
) -> None:
    """The give-back path of `_store`: the second call takes the head for two events, finds one of them stored by the
    first call (which committed while the second waited for the head) and gives that one seq back while it keeps the
    other; every event of the scope keeps a gapless `scope_seq` in the order it was stored."""
    session = outbox.session()[1]
    hub, scene = outbox.hub, outbox.scene
    shared, own, new = (scene.session_event(outbox.device, session) for _ in range(3))
    later = scene.session_event(outbox.device, session)
    root = hub.config.platform_root_key
    entered = threading.Event()
    pid: list[int] = []
    outcome: dict[str, Any] = {}

    def second() -> None:
        try:
            with hub.pool.connection() as connection, connection.transaction():
                pid.append(connection.info.backend_pid)
                entered.set()
                stored = store.append_events(
                    connection, [shared, new], outbox.device.id, now=hub.clock(), root_key=root
                )
                outcome["replayed"] = [event.replayed for event in stored]
        except HubError as error:  # reported by the assertion below
            outcome["error"] = error.code

    with hub.pool.connection() as connection, connection.transaction():
        store.append_events(connection, [shared, own], outbox.device.id, now=hub.clock(), root_key=root)
        thread = threading.Thread(target=second)
        thread.start()
        assert entered.wait(10)
        deadline = time.monotonic() + 10
        with hub.pool.connection() as probe:  # the second call passed its checks and waits for the scope head
            while probe.execute("SELECT 1 FROM pg_locks WHERE pid = %s AND NOT granted", pid).fetchone() is None:
                assert time.monotonic() < deadline, "the second call never waited for the first one's head"
                time.sleep(0.002)
    thread.join(10)
    assert outcome == {"replayed": [True, False]}
    scene.append(outbox.device, later)
    rows = outbox.desk.rows(
        "SELECT id::text, scope_seq FROM hub.event WHERE scope_id = %s ORDER BY scope_seq", outbox.desk.wg
    )
    assert rows == [(event["header"]["id"], seq) for seq, event in enumerate((shared, own, new, later), start=1)]
    assert outbox.desk.rows("SELECT seq FROM hub.scope_head WHERE scope_id = %s", outbox.desk.wg) == [(4,)]
