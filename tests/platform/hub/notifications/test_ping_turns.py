"""U-HUB-notifications (the turning part of a device's full page of pings, ADR-4685 section 4): every ping the front
leaves out is listed within a bounded number of turns whatever arrives, is delivered, held, given up or moved, and the
statement behind it reads a bounded number of rows (ADR-1191). The front itself is tested in `test_fanout.py`."""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.db import kept
from agent_hub.device import state
from agent_hub.device.routes import STATE_SNAPSHOT
from agent_hub.http import timing
from agent_hub.notifications import device_state, pings
from tests.platform.hub.conftest import HubDatabase, HubHarness
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.device.test_state_plans import _executed
from tests.platform.hub.models.test_program_limits_timing import clone
from tests.platform.hub.notifications.test_fanout import _page, _rounds, _session, _two_rounds, _waiting
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.whiteboards.support import Board

ROUTE = "/v1/device/state"
PAGE = 8
"""The page of these tests: six pings at its front and two in its turning part."""
STORED = "SELECT round_at, turn_ends_at, from_ping, to_ping FROM hub.device_ping_turn WHERE device_id = %s"
INDEXES = {"session_ping_open", "session_ping_open_kind", "session_ping_pkey"}
GENERIC, CUSTOM = "force_generic_plan", "force_custom_plan"
"""One plan for all values, as the route has it (`STATE_SNAPSHOT`), and one for the values of the read."""


def _stored(board: Board) -> tuple[Any, ...] | None:
    """The turn the hub keeps of the scene's device."""
    rows = board.rows(STORED, board.scene.device.id)
    return rows[0] if rows else None


def _write(hub: HubHarness, statement: str, *values: Any) -> None:
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(statement, values)


def _v7(text: str) -> str:
    """The SQL of a UUID of version 7 made from an SQL text."""
    return f"overlay(overlay(md5({text}) placing '7' from 13) placing '8' from 17)::uuid"


_WRITTEN_ID, _WRITTEN_REF = _v7("'ping-' || named.ref"), _v7("named.ref")


def _as_written(hub: HubHarness) -> dict[str, str]:
    """Give the pings of `_waiting` IDs as the hub writes them, for a test that reads the route: a ping and its ref are
    UUIDs of version 7 there (`contracts/api/device-state.response.json`), while `_waiting` names each ping by its ref.
    The new ref of each name."""
    with hub.pool.connection() as connection, connection.transaction():
        rows = connection.execute(
            f"UPDATE hub.session_ping p SET id = {_WRITTEN_ID}, ref = {_WRITTEN_REF}::text"
            " FROM hub.session_ping named WHERE named.id = p.id RETURNING named.ref, p.ref"
        ).fetchall()
    return {str(name): str(ref) for name, ref in rows}


def _ref_of(board: Board, ping: UUID) -> str:
    return str(board.rows("SELECT ref FROM hub.session_ping WHERE id = %s", ping)[0][0])


def test_no_change_of_the_other_pings_hides_one_for_ever(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ping that comes and goes in step with the reads: before every request of a device that asks every 30 seconds,
    the older ping beside the awaited one is there or away, whichever leaves the awaited one off the page where that is
    possible. By its rank among the pings left out the awaited one changed its turn with it and was never listed."""
    _task, session = _session(board.scene, state="idle")
    for name, age in (("first", 9000), ("other", 8000), ("awaited", 7000), ("last", 6000)):
        _waiting(hub, session, name, 1, age=age)
    _waiting(hub, session, "newer", 6)
    refs = _as_written(hub)
    other, awaited = refs["other-1"], refs["awaited-1"]
    monkeypatch.setattr(pings, "STATE_LIMIT", PAGE)
    client = Fleet(board.scene.world).client(board.scene.device)
    device, distance = UUID(board.scene.device.id), 30
    found: list[int] = []
    for read in range(2 * _two_rounds(4, 30) // distance):
        for away in (None, hub.clock()):
            _write(hub, "UPDATE hub.session_ping SET delivered_at = %s WHERE ref = %s", away, other)
            with hub.pool.connection() as connection:
                shown = {item["ref"] for item in pings.undelivered(connection, device, hub.clock())}
            if awaited not in shown:
                break
        answer = client.get(ROUTE)
        assert answer.status_code == 200, answer.text
        if awaited in {item["ref"] for item in answer.json()["pings"]}:
            found.append(read * distance)
        hub.clock.advance(distance)
    bound = _two_rounds(4, distance)
    assert found, "the ping is never listed"
    assert found[0] < bound
    assert found[-1] >= bound  # and comes again


class _Walk:
    """A random walk of arrivals, deliveries, holds and given-up wakes, with the time each waiting ping was last listed
    (or arrived)."""

    MOST = 40
    """No further ping arrives while this many wait."""

    def __init__(self, board: Board, hub: HubHarness, seed: int) -> None:
        self.board, self.hub, self.chance = board, hub, random.Random(seed)
        self.sessions = [_session(board.scene, state="idle")[1] for _ in range(5)]
        self.after = 0
        self.seen: dict[str, int] = {}
        self.longest = 0

    def change(self) -> None:
        """What happens between two reads."""
        for _ in range(self.chance.choice((0, 1, 1, 2, 4)) if len(self.seen) < self.MOST else 0):
            ref = new_id()
            age = self.chance.choice((0, 0, 5000))  # an older one, as one of a session that moved here
            _write(
                self.hub,
                "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at)"
                " VALUES (%s, %s, %s, NULL, %s, %s)",
                ref,
                self.chance.choice(self.sessions),
                self.chance.choice(("operation.finished", "whiteboard.entry")),
                ref,
                self.now() - timedelta(seconds=age),
            )
            self.seen[ref] = self.after
        if self.chance.random() < 0.2:
            reason = self.chance.choice((None, "credit_exhausted"))
            _write(
                self.hub,
                "UPDATE hub.session SET state_reason = %s WHERE id = %s",
                reason,
                self.chance.choice(self.sessions),
            )
        if self.seen and self.chance.random() < 0.2:
            _write(
                self.hub,
                "UPDATE hub.session_ping SET gave_up_at = %s, gave_up_reason = 'undelivered' WHERE ref = %s",
                self.now(),
                self.chance.choice(sorted(self.seen)),
            )

    def read(self) -> None:
        """One read, after which the device acknowledges some of the page or nothing."""
        page = _page(self.board, self.hub, after=self.after)
        self.longest = max([self.longest, *(self.after - at for at in self.seen.values())])
        self.seen.update(dict.fromkeys(page, self.after))
        for ref in self.chance.sample(page, min(len(page), self.chance.choice((0, 0, 1, 2)))):
            _write(self.hub, "UPDATE hub.session_ping SET delivered_at = %s WHERE ref = %s", self.now(), ref)
            del self.seen[ref]

    def now(self) -> datetime:
        return self.hub.clock() + timedelta(seconds=self.after)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_a_random_walk_lists_every_waiting_ping_within_two_rounds(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    """Whatever comes and goes and however far apart the reads are, no ping waits longer for its next page than two
    rounds through the most pings that waited at once."""
    monkeypatch.setattr(pings, "STATE_LIMIT", PAGE)
    walk, most = _Walk(board, hub, seed), 0
    for _ in range(300):
        walk.change()
        most = max(most, len(walk.seen))
        walk.read()
        walk.after += walk.chance.choice((30, 31, 45, 60, 90))
    turns = -(-most // (PAGE // pings.TURNING_SHARE))
    # a turn ends with the first read after its time, here up to 90 seconds later
    bound = 2 * ((turns + 1) * pings.TURN_SECONDS + (turns + 1) * 90)
    assert most > 3 * PAGE
    assert walk.longest <= bound


def test_pings_of_one_time_have_their_turns_by_their_id(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pings of two sessions that all came at one time: two turns of a round share none, and the round shows each."""
    monkeypatch.setattr(pings, "STATE_LIMIT", PAGE)
    monkeypatch.setattr(pings, "randbelow", lambda _most: 0)
    for name in ("a", "b"):
        _waiting(hub, _session(board.scene, state="idle")[1], name, 13)
    _write(hub, "UPDATE hub.session_ping SET created_at = %s", hub.clock())
    pages = [_page(board, hub, after=after) for after in range(0, 10 * pings.TURN_SECONDS, pings.TURN_SECONDS)]
    front = set.intersection(*(set(page) for page in pages))
    assert len(front) == 6
    turned = [ref for page in pages for ref in page if ref not in front]
    assert len(turned) == len(set(turned)) == 20
    assert _page(board, hub, after=10 * pings.TURN_SECONDS) == pages[0]  # the next round


def test_a_page_that_holds_every_ping_stores_nothing(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A backlog that fits is listed whole with the next read, each kind from the oldest to the newest; the first ping
    more starts a round."""
    _task, session = _session(board.scene)
    _waiting(hub, session, "entry", 4, entry=True, age=60)
    _waiting(hub, session, "wake", 4)
    monkeypatch.setattr(pings, "STATE_LIMIT", PAGE)
    whole = [f"{name}-{n}" for name in ("wake", "entry") for n in range(1, 5)]
    assert [_page(board, hub, after=after) for after in (0, 90, 1000)] == [whole] * 3
    assert _stored(board) is None
    _waiting(hub, session, "one-more", 1)
    assert "one-more-1" in _page(board, hub)
    assert _stored(board) is not None


def test_two_reads_at_once_move_on_one_turn(board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two hub processes answer the same device at once, in the first read and at the end of a turn: the turn the first
    one stored stays, and no turn is passed over."""
    _task, session = _session(board.scene, state="idle")
    _waiting(hub, session, "wake", 12)
    monkeypatch.setattr(pings, "STATE_LIMIT", PAGE)
    device = UUID(board.scene.device.id)
    for after, shown in ((0, "wake-2"), (180, "wake-4"), (270, "wake-6")):
        now = hub.clock() + timedelta(seconds=after)
        with hub.pool.connection() as connection:
            rows = kept.rows(connection, pings.undelivered_read(device, now))
            first, second = (pings.next_turn(rows, now + timedelta(seconds=late)) for late in (0, 1))
            assert first is not None
            assert second is not None
            pings.keep_turn(connection, device, first)
            pings.keep_turn(connection, device, second)
        stored = _stored(board)
        assert stored is not None
        assert stored[:3] == (first.round_at, first.turn_ends_at, first.from_ping)
        end = stored[3]
        # the third turn is the last one of the round
        assert (None if end is None else _ref_of(board, end)) == (None if shown == "wake-6" else shown)


@pytest.mark.parametrize("first", [True, False])
def test_a_read_never_waits_for_a_hub_that_stores_the_turn(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch, *, first: bool
) -> None:
    """Another hub stores a turn of the same device and has not committed yet, its first one or the next: the request
    answers while that transaction is open, and the turn is stored by the next read. Red before: the request waited for
    the other transaction, however long it took. Here it would wait for ever; the bound of its statements ends it."""
    _waiting(hub, _session(board.scene, state="idle")[1], "wake", 20)
    _as_written(hub)
    monkeypatch.setattr(pings, "STATE_LIMIT", PAGE)
    client, device = Fleet(board.scene.world).client(board.scene.device), board.scene.device.id
    if not first:
        assert client.get(ROUTE).status_code == 200
        hub.clock.advance(2 * pings.TURN_SECONDS)
    before = _stored(board)
    assert (before is None) == first
    kept_by, refused = pings.keep_turn, list[BaseException]()

    def bounded(connection: psycopg.Connection[Any], device_id: UUID, turn: pings.Turn) -> None:
        connection.execute("SET LOCAL statement_timeout = '400ms'")
        try:
            kept_by(connection, device_id, turn)
        except psycopg.Error as error:
            refused.append(error)
            raise

    monkeypatch.setattr(device_state, "keep_turn", bounded)
    with hub.pool.connection() as other, other.transaction(force_rollback=True):
        other.execute(
            "INSERT INTO hub.device_ping_turn (device_id, round_at, turn_ends_at) VALUES (%s, %s, %s)"
            " ON CONFLICT (device_id) DO UPDATE SET turn_ends_at = EXCLUDED.turn_ends_at",
            (device, hub.clock(), hub.clock() + timedelta(days=1)),
        )
        answer = client.get(ROUTE)
    assert answer.status_code == 200, answer.text
    assert len(answer.json()["pings"]) == PAGE
    assert refused == []
    assert _stored(board) == before
    again = client.get(ROUTE)
    assert again.json()["pings"] == answer.json()["pings"]
    assert _stored(board) not in (None, before)


@pytest.mark.parametrize("longer", [0, 1])
def test_the_first_turn_of_a_round_lasts_twice_as_long_by_chance(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch, longer: int
) -> None:
    _waiting(hub, _session(board.scene, state="idle")[1], "wake", 12)
    monkeypatch.setattr(pings, "STATE_LIMIT", PAGE)
    monkeypatch.setattr(pings, "randbelow", lambda _most: longer)
    lengths: list[int] = []
    for _ in range(4):  # a round has three turns
        _page(board, hub, after=sum(lengths))
        stored = _stored(board)
        assert stored is not None
        lengths.append(int((stored[1] - hub.clock()).total_seconds()) - sum(lengths))
    first = pings.TURN_SECONDS * (1 + longer)
    assert lengths == [first, pings.TURN_SECONDS, pings.TURN_SECONDS, first]


def test_the_pings_of_a_session_that_moves_here_are_not_passed_over(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session with waiting pings moves to the device while a turn shows pings of a later session: the turn ends where
    its page now ends, at the same time as before, so the next one goes on with the ones it pushed out."""
    moved, here = sorted(_session(board.scene, state="idle")[1] for _ in range(2))  # in the order of the turns
    move = "UPDATE hub.session SET device_id = %s WHERE id = %s"
    _write(hub, move, board.scene.other_device.id, moved)
    _waiting(hub, here, "here", 12)
    _waiting(hub, moved, "moved", 6)
    monkeypatch.setattr(pings, "STATE_LIMIT", PAGE)
    assert {"here-1", "here-2"} <= set(_page(board, hub))
    before = _stored(board)
    assert before is not None
    assert _ref_of(board, before[3]) == "here-2"
    _write(hub, move, board.scene.device.id, moved)
    assert {"moved-1", "moved-2"} <= set(_page(board, hub, after=30))
    shortened = _stored(board)
    assert shortened is not None
    assert (shortened[:3], _ref_of(board, shortened[3])) == (before[:3], "moved-2")
    assert _page(board, hub, after=60) == _page(board, hub, after=30)
    assert _stored(board) == shortened  # the same page stores nothing
    pages = [_page(board, hub, after=after) for after in range(180, 180 + 6 * 90, 90)]
    listed = {ref for page in pages for ref in page}
    assert listed == {*(f"here-{n}" for n in range(1, 13)), *(f"moved-{n}" for n in range(1, 7))}


def test_a_turn_without_a_ping_ends_at_once(board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Everything behind the turn was delivered and older pings came before it: the next read begins a round."""
    _task, session = _session(board.scene, state="idle")
    _waiting(hub, session, "wake", 10)
    monkeypatch.setattr(pings, "STATE_LIMIT", PAGE)
    assert {"wake-1", "wake-2"} <= set(_page(board, hub))
    _write(hub, "UPDATE hub.session_ping SET delivered_at = %s WHERE ref IN ('wake-3', 'wake-4')", hub.clock())
    _waiting(hub, session, "older", 2, age=7200)
    assert len(_page(board, hub, after=180)) == PAGE - 2
    stored = _stored(board)
    assert stored is not None
    assert stored[1:] == (hub.clock() + timedelta(seconds=180), stored[2], None)
    assert {"older-1", "older-2"} <= set(_page(board, hub, after=210))


def test_a_turn_whose_last_ping_is_gone_is_replaced(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub deletes no ping; if a row is missing all the same, the turn gets another end and the round goes on."""
    _waiting(hub, _session(board.scene, state="idle")[1], "wake", 20)
    monkeypatch.setattr(pings, "STATE_LIMIT", PAGE)
    _page(board, hub)
    _write(hub, "DELETE FROM hub.session_ping WHERE ref = 'wake-2'")
    assert "wake-3" in _page(board, hub, after=30)
    stored = _stored(board)
    assert stored is not None
    assert _ref_of(board, stored[3]) == "wake-3"
    listed = {ref for page in _rounds(board, hub, 13, begin=180) for ref in page}
    assert listed == {f"wake-{n}" for n in range(1, 21) if n != 2}


def test_the_route_stores_the_turn_and_runs_the_selection_once(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each request runs the statement once, also none that only counts its rows; the turn is stored when it changes."""
    _waiting(hub, _session(board.scene, state="idle")[1], "wake", 20)
    _as_written(hub)
    monkeypatch.setattr(pings, "STATE_LIMIT", PAGE)
    client = Fleet(board.scene.world).client(board.scene.device)

    def runs() -> int:
        found = timing.TIMINGS.snapshot().statements
        return sum(item.count for item in found if "WITH RECURSIVE waiting AS MATERIALIZED" in item.shape.text)

    turns = []
    for seconds in (0, 30, 180):
        hub.clock.advance(seconds)
        before = runs()
        answer = client.get(ROUTE)
        assert answer.status_code == 200, answer.text
        assert len(answer.json()["pings"]) == PAGE
        assert runs() == before + 1
        turns.append(_stored(board))
    assert turns[0] == turns[1]
    assert turns[0] is not None
    assert turns[2] is not None
    assert turns[2][2] == turns[0][3]  # it goes on where the first turn ended


def test_a_read_that_may_not_write_stores_no_turn(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A caller that takes no writes, such as the preparation of the connections, only reads; the other one gets the
    write and runs it itself."""
    _waiting(hub, _session(board.scene, state="idle")[1], "wake", 20)
    monkeypatch.setattr(pings, "STATE_LIMIT", PAGE)
    device, after = UUID(board.scene.device.id), list[state.After]()
    for writes in (None, after):
        with hub.pool.connection() as connection, connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            state.active_state(connection, device, hub.config, hub.clock(), device_kind="org", after=writes)
    assert _stored(board) is None
    assert len(after) == 1
    with hub.pool.connection() as connection:
        after[0](connection)
    assert _stored(board) is not None


def _nodes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    return [plan, *(node for child in plan.get("Plans", ()) for node in _nodes(child))]


def _read_rows(connection: psycopg.Connection[Any], device: UUID, now: datetime, name: str, plan: str = GENERIC) -> int:
    """At most how many rows of `hub.session_ping` the page reads as the route runs it, or with another `plan`; only by
    the indexes for it, one ping at a time and none of them sorted."""
    with connection.transaction():
        connection.execute(STATE_SNAPSHOT)
        connection.execute(f"SET LOCAL plan_cache_mode = {plan}")
        read = pings.undelivered_read(device, now)
        nodes = _nodes(_executed(connection, name, read.query, read.params)["Plan"])
    found = [node for node in nodes if node.get("Relation Name") == "session_ping"]
    assert {node.get("Index Name") for node in found} == INDEXES, found
    assert all(node["Actual Rows"] + node.get("Rows Removed by Filter", 0) <= 1 for node in found), found
    sorts = [node for node in nodes if node["Node Type"] in ("Sort", "Incremental Sort")]
    assert not [node for node in sorts if node["Plans"][0].get("Relation Name") == "session_ping"], sorts
    # `Actual Rows` is the rounded mean of the loops
    return sum(
        node["Actual Loops"] * (max(node["Actual Rows"], 1) + node.get("Rows Removed by Filter", 0)) for node in found
    )


def test_a_larger_backlog_reads_no_more_rows(
    board: Board, hub: HubHarness, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worst case of the order: one session whose pings all have the same time, and a turn in the middle of them.
    Twenty times the backlog reads the same rows, at most a few per ping a page may hold."""
    _task, session = _session(board.scene, state="idle")
    device, now = UUID(board.scene.device.id), hub.clock()
    monkeypatch.setattr(pings, "STATE_LIMIT", 200)
    rows = []
    for number, count in enumerate((3_000, 57_000)):
        owner.execute(
            "INSERT INTO hub.session_ping (id, session_id, kind, ref, created_at)"
            " SELECT gen_random_uuid(), %s, 'operation.finished', 'wake-' || n, %s FROM generate_series(1, %s) n",
            (session, now, count),
        )
        owner.execute(
            "INSERT INTO hub.device_ping_turn (device_id, round_at, turn_ends_at, from_ping)"
            " SELECT %s, %s, %s, percentile_disc(0.5) WITHIN GROUP (ORDER BY id) FROM hub.session_ping"
            " ON CONFLICT (device_id) DO UPDATE SET from_ping = EXCLUDED.from_ping",
            (device, now, now + timedelta(days=1)),
        )
        owner.execute("VACUUM ANALYZE hub.session_ping")
        with hub.pool.connection() as connection:
            rows.append(_read_rows(connection, device, now, f"page_{number}"))
    assert max(rows) <= 6 * pings.STATE_LIMIT, rows
    assert abs(rows[1] - rows[0]) <= pings.STATE_LIMIT // 10, rows


OTHERS, BACKLOG = 500, 10_000
_OTHERS_ID = "('00000000-0000-7000-8000-' || lpad(to_hex(i), 12, '0'))::uuid"
"""The ID of another session: before every real one, so the turning part comes to the long backlog last."""
_BACKLOG = """
INSERT INTO hub.session_ping (id, session_id, kind, ref, created_at)
SELECT gen_random_uuid(), s.id, CASE WHEN n %% 2 = 0 THEN 'operation.finished' ELSE 'whiteboard.entry' END,
  'ping-' || n, %(now)s::timestamptz - make_interval(secs => n)
FROM hub.session s, generate_series(1, CASE WHEN s.id = %(session)s THEN %(backlog)s ELSE 2 END) n
WHERE s.device_id = %(device)s
"""
"""`BACKLOG` waiting pings of one session, and two of every other one of the device."""
_TURN_AFTER = """
INSERT INTO hub.device_ping_turn (device_id, round_at, turn_ends_at, from_ping)
SELECT %(device)s, %(now)s, %(now)s::timestamptz + interval '1 day', id FROM hub.session_ping
WHERE session_id = %(session)s ORDER BY created_at DESC, id DESC OFFSET %(behind)s LIMIT 1
ON CONFLICT (device_id) DO UPDATE SET from_ping = EXCLUDED.from_ping
"""
"""A turn that goes on after the ping of the session that has `behind` newer ones."""


def test_a_long_backlog_beside_many_sessions_reads_one_ping_at_a_time(
    board: Board, hub: HubHarness, migrated_db: HubDatabase
) -> None:
    """Beside many sessions with a few pings each, fresh statistics expect a few of every session. With the plain
    session in both indexes the planner then took the one of the front for the turning part, and read and sorted the
    whole backlog of the session for each single ping of a turn. Near the beginning of that session and in the last turn
    of the round, with one plan for all values and with one for these, each read gives one ping, and the page runs as a
    statement of the hub, whose time the suite watches (`tests/platform/hub/statement_budget.py`)."""
    _task, session = _session(board.scene, state="idle")
    device, now = UUID(board.scene.device.id), hub.clock()
    values = {"device": device, "now": now, "session": session, "backlog": BACKLOG}
    turning = pings.STATE_LIMIT // pings.TURNING_SHARE
    with migrated_db.admin() as admin:
        admin.execute("SET session_replication_role = replica")  # volume: copies without the rows the triggers want
        clone(admin, "session", session, OTHERS, {"id": _OTHERS_ID, "task_id": "gen_random_uuid()"})
        written = admin.execute(_BACKLOG, values).rowcount
        assert written == BACKLOG + 2 * OTHERS
        admin.execute("VACUUM ANALYZE hub.session_ping")
        admin.execute("ANALYZE hub.session")
        for behind, last in ((BACKLOG - 2, False), (turning, True)):
            admin.execute(_TURN_AFTER, {**values, "behind": behind})
            for plan in (GENERIC, CUSTOM):
                with hub.pool.connection() as connection:
                    read = _read_rows(connection, device, now, f"page_{behind}_{plan}", plan)
                    with connection.transaction():
                        connection.execute(STATE_SNAPSHOT)
                        connection.execute(f"SET LOCAL plan_cache_mode = {plan}")
                        rows = kept.rows(connection, pings.undelivered_read(device, now))
                assert read <= 8 * pings.STATE_LIMIT, (behind, plan, read)
                turned = [row for row in rows if row[6] is not None]  # its place in the turning part
                assert {str(row[1]) for row in turned} == {session}
                assert (len(turned) <= turning) == last, (behind, plan, len(turned))


def test_a_turn_that_cannot_be_stored_keeps_no_state_from_the_device(
    board: Board,
    hub: HubHarness,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The database refuses the row of the turn: the fault is logged and the device gets its state with the page. The
    next read that can store it does so."""
    _waiting(hub, _session(board.scene, state="idle")[1], "wake", 20)
    _as_written(hub)
    monkeypatch.setattr(pings, "STATE_LIMIT", PAGE)
    client = Fleet(board.scene.world).client(board.scene.device)
    fault = f"what the state of device {board.scene.device.id} has to store was not stored"
    owner.execute("ALTER TABLE hub.device_ping_turn ADD CONSTRAINT refused CHECK (false)")
    refused = client.get(ROUTE)
    assert refused.status_code == 200, refused.text
    assert len(refused.json()["pings"]) == PAGE
    assert _stored(board) is None
    [record] = [record for record in caplog.records if record.getMessage() == fault]
    assert record.name == "agent_hub.device"
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], psycopg.errors.CheckViolation)
    owner.execute("ALTER TABLE hub.device_ping_turn DROP CONSTRAINT refused")
    caplog.clear()
    answer = client.get(ROUTE)
    assert answer.json()["pings"] == refused.json()["pings"]
    assert _stored(board) is not None
    assert fault not in caplog.text
