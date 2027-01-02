"""U-HUB-models (ADR-1191 section 4, hub call inventory F-PR5736): the looks of a pass read what they read by the
session's ID alone in sets (`access.Piece`, `assigned.Placed`, `occasions.Looks`), and judge exactly as a look that
reads by itself.

- For the same database and time a look with the rows of a piece answers what a look without one answers, for every
  kind of session built here: placed, a child, not adopted, on a runner that carries out no order, on a token file,
  without an access, waiting (ended and not), on a platform device, with production logs read, on a subscription a
  limit blocks, held by urgency, and - through the fixture `keys` - pinned to the second agent program.
- The count of KONZEPT E-73 a piece answers (`assigned.Placed`) is the one `assigned.sessions` answers, for every
  session and every key, probation included.
- A decision never sees a piece: it reads everything itself under its locks.
- A pass sends the set statements once per piece and none of the statements they replace; a single session reads by
  itself."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.http import timing
from agent_hub.models import access, assigned, limits, occasions, pending
from agent_hub.scheduler import settings
from agent_hub.sessions.effects import Effects
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import OPUS, _child, _decide, _further, _limit, _session, _settings
from tests.platform.hub.models.test_access_urgency import _low, _obeying, _used
from tests.platform.hub.models.test_access_urgency import _placed as _placed_after_answer
from tests.platform.hub.models.test_occasions import _on_file
from tests.platform.hub.orgs.support import new_id

SET_STATEMENTS = (access.SESSIONS, access.CURRENTS, access.RUNS_OF, assigned.OWN)
"""One of each per piece."""
SINGLE_STATEMENTS = (access.SESSION, access.CURRENT, access.RUNS, assigned.COUNT)
"""What a look that reads by itself sends for its session; none of them in a pass over a piece."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _now(keys: Keys) -> datetime:
    found: datetime = keys.hub.clock()
    return found


def _looked(keys: Keys, sessions: list[str]) -> list[bool]:
    """The look of every session by itself, which the looks over pieces of them must repeat exactly - whole pieces,
    small ones and pieces read again after a decision."""
    asked = sorted(UUID(session) for session in sessions)
    now, root = _now(keys), keys.hub.config.platform_root_key
    with keys.hub.pool.connection() as connection:
        alone = access.platform_once(root)
        alone.holds.expect(asked)
        plain = [access.changes(connection, session, now, alone) for session in asked]
        for decided in (False, True):
            verified = access.platform_once(root)
            verified.holds.expect(asked)
            looks = occasions.Looks(verified, now, asked)
            found = []
            for session in asked:
                found.append(looks.change(connection, session))
                assert verified.piece is None  # only while a look runs
                assert verified.shared is None
                if decided:
                    looks.decided()
            assert found == plain, (decided, asked, plain, found)
    return [plain[asked.index(UUID(session))] for session in sessions]


def _order(keys: Keys, session: str, **columns: Any) -> None:
    """Change columns of the session's current order, as an earlier decision would have left them."""
    changes = ", ".join(f"{name} = %s" for name in columns)
    keys.execute(f"UPDATE hub.session_access SET {changes} WHERE session_id = %s", *columns.values(), session)


def _logs_read(keys: Keys, session: str) -> None:
    """The session's task read production logs (`access.LOGS_READ`)."""
    at = _now(keys)
    keys.execute(
        "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id,"
        " logql, range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)"
        " SELECT %s, 1, s.org_id, s.wg_id, s.task_id, s.id, s.owner_id, s.device_id, '{app=\"api\"}', %s, %s, 10,"
        " 'backward', 'ok', 0, %s, %s FROM hub.session s WHERE s.id = %s",
        new_id(), at - timedelta(hours=1), at, at, at, session,
    )  # fmt: skip


def _estate(keys: Keys) -> dict[str, str]:
    """Sessions of every kind (module docstring) on two subscriptions of the organization, by a name."""
    writer = keys.bill.scene.writer.id
    _settings(keys, "subscription")
    first, second = _further(keys, writer, 20.0), _further(keys, writer, 40.0)
    found = {"first": first, "second": second}
    for name in ("placed", "other", "blocked", "logs", "ended", "waits", "without"):
        found[name] = _session(keys, model_id=OPUS)
        assert _decide(keys, found[name], _now(keys), applied=True) is not None
    found["child"] = _child(keys, found["placed"], model_id=OPUS, model_access="subscription")
    assert _decide(keys, found["child"], _now(keys), applied=True) is not None
    found["new"] = _session(keys, model_id=OPUS)  # no order yet: not adopted
    found["file"] = _on_file(keys, keys.device)
    _logs_read(keys, found["logs"])
    for name, until in (("ended", _now(keys) - timedelta(minutes=1)), ("waits", _now(keys) + timedelta(hours=1))):
        _order(keys, found[name], wait=json.dumps({"until": format_time(until), "dfx_choice": False}))
    _order(keys, found["without"], kind=None, source=None, key=None)
    [(key,)] = keys.rows("SELECT key FROM hub.session_access WHERE session_id = %s", found["blocked"])
    _limit(keys, key, limits.BLOCKED, found["blocked"], at=_now(keys))
    return found


def test_a_look_with_the_rows_of_a_piece_answers_as_a_look_that_reads_by_itself(keys: Keys) -> None:
    found = _estate(keys)
    names = [name for name in found if name not in ("first", "second")]
    sessions = [found[name] for name in names]
    answers = dict(zip(names, _looked(keys, sessions), strict=True))
    # the comparison is no empty one: sessions whose order stays, and sessions whose order would change
    assert not answers["logs"], answers
    assert answers["file"], answers
    assert answers["without"], answers
    # a runner that carries out no order, on a platform device, and later in time: the same answers again
    _order(keys, found["other"], applied=False)
    keys.bill.platform(keys.device)
    _looked(keys, sessions)
    keys.hub.clock.advance(2 * 3600)
    _looked(keys, sessions)
    # and a single session, which reads by itself also within the looks
    for session in sessions:
        _looked(keys, [session])


def test_a_look_at_a_session_held_by_urgency_answers_as_one_that_reads_by_itself(keys: Keys) -> None:
    record = _low(keys)
    held, other = _obeying(keys), _obeying(keys)
    _placed_after_answer(keys, held)
    _placed_after_answer(keys, other)
    _looked(keys, [held, other])
    _used(keys, record, 10.0)  # the figure is above the threshold again
    _looked(keys, [held, other])


def test_the_count_of_a_piece_is_the_count_of_each_session(keys: Keys) -> None:
    """Every key of the estate - both records, the owner's own key, a key nobody holds - for every session, with and
    without a probation of each record: `Placed.sent` against `assigned.sessions`."""
    found = _estate(keys)
    writer = keys.bill.scene.writer.id
    sessions = [UUID(found[name]) for name in found if name not in ("first", "second")]
    asked = [found["first"], found["second"], limits.own_key(writer), new_id()]
    now = _now(keys)
    counted = 0
    with keys.hub.pool.connection() as connection:
        since: list[dict[str, datetime | None]] = [
            {},
            {found["first"]: now - timedelta(hours=1)},
            dict.fromkeys(asked, now - timedelta(days=1)),
        ]
        for probation in since:
            placed = assigned.Placed(connection, sessions, now)
            for session in sessions:
                for keys_asked in (asked, asked[:1], asked[::-1]):
                    expected = assigned.sessions(connection, session, keys_asked, probation, now)
                    assert placed.sent(connection, session, keys_asked, probation)() == expected
                    counted += sum(used.count for used in expected.values())
    assert counted > 0  # the estate is no empty one


def _shapes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The shape of every statement of the hub from here on, in order: its digest, which tells `assigned.COUNT` from
    `assigned.TOTAL` (the shown text of a shape is only its start, and theirs is the same)."""
    texts: list[str] = []
    original = timing.statement_done

    def recorded(query: Any, seconds: float, **kwargs: Any) -> None:
        if not kwargs.get("command"):
            texts.append(timing.shape_of(query).digest)
        original(query, seconds, **kwargs)

    monkeypatch.setattr(timing, "statement_done", recorded)
    return texts


def _sent(texts: list[str], statement: str) -> int:
    return texts.count(timing.shape_of(statement).digest)


def test_a_pass_sends_the_set_statements_once_per_piece_and_none_per_session(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = keys.bill.scene.writer.id
    _settings(keys, "subscription")
    _further(keys, writer, 20.0)
    sessions = [_session(keys, model_id=OPUS) for _ in range(4)]
    for session in sessions:
        assert _decide(keys, session, _now(keys), applied=True) is not None
    asked = sorted(UUID(session) for session in sessions)
    now, root = _now(keys), keys.hub.config.platform_root_key
    texts = _shapes(monkeypatch)
    totals = []
    with keys.hub.pool.connection() as connection:
        # the looks of a pass, as `occasions.review` makes them, without the decisions that follow a look
        for size in (4, 2):
            del texts[:]
            monkeypatch.setattr(access, "PIECE", size)
            looks = occasions.Looks(access.platform_once(root), now, asked)
            for one in asked:
                looks.change(connection, one)
            pieces = len(asked) // size
            assert [_sent(texts, statement) for statement in SET_STATEMENTS] == [pieces] * 4, texts
            assert [_sent(texts, statement) for statement in SINGLE_STATEMENTS] == [0] * 4, texts
            totals.append(_sent(texts, assigned.TOTAL))
        # the count of all sessions is asked once per piece for the same keys, however many sessions it holds
        assert totals[0] >= 1, totals
        assert totals[1] == 2 * totals[0], totals
        # a single session reads by itself
        del texts[:]
        occasions.Looks(access.platform_once(root), now, asked[:1]).change(connection, asked[0])
        assert [_sent(texts, statement) for statement in (*SET_STATEMENTS, assigned.TOTAL)] == [0] * 5, texts
        assert [_sent(texts, statement) for statement in (access.SESSION, access.CURRENT)] == [1, 1], texts
        assert _sent(texts, assigned.COUNT) >= 1, texts


def test_a_decision_never_sees_a_piece(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pass and the drain of `hub.access_pending` decide for the sessions whose look says so, and every decision
    reads by itself: no piece is in its pass."""
    found = _estate(keys)
    seen: list[tuple[Any, Any]] = []
    original = access.decide

    def decide(connection: Any, session: Any, now: Any, **options: Any) -> Any:
        verified = options["verified"]
        seen.append((verified.piece, verified.shared))
        return original(connection, session, now, **options)

    monkeypatch.setattr(access, "decide", decide)
    texts = _shapes(monkeypatch)
    assert occasions.review(keys.hub) >= 3
    assert seen
    assert all(piece is None for piece, _shared in seen), seen
    assert _sent(texts, access.SESSIONS) >= 1, texts  # the pass looked over pieces
    # the drain: the owner's sessions of one row, looked at over a piece of them
    del seen[:]
    _order(keys, found["placed"], kind=None, source=None, key=None)
    del texts[:]
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.owner(connection, Effects(), UUID(keys.bill.scene.writer.id), _now(keys))
    assert pending.drain(keys.hub) == 1
    assert seen
    assert all(piece is None for piece, _shared in seen), seen
    assert _sent(texts, access.SESSIONS) >= 1, texts
