"""U-HUB-subscriptions (SUB-LIMITS, 03-api.md section 4.8): `GET /v1/subscriptions/{id}/limits` names every limit the
hub made of an own subscription record (ADR-818 section 6), newest first, with the status of the observation that made
it, the session and its task, the record version it was made for and what ended it - read from the database at request
time. The limits are made by the hub's own writers (`agent_hub.models.limits`: `observe`, `refuse`, `read`, `renewed`)
on the real PostgreSQL of the test; only the owner of the record reads them."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.credentials.records import Identity, Owner
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.models import limits
from agent_hub.models.access import SHARED, Order
from agent_hub.models.limits import Observed, Refused
from agent_hub.scheduler import settings
from agent_hub.subscriptions import refusals
from tests.platform.hub.events.support import Json
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current, _further, _session
from tests.platform.hub.models.test_limits import _now, _placed, _wait
from tests.platform.hub.orders import both_orders
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.hub.walking import refused, walk
from tests.platform.kind_cases import each_kind

NOON = datetime.fromisoformat("2026-12-01T12:00:00+00:00")


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration the decisions read, bound: a session of a further program needs its switch."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _id() -> UUID:
    return UUID(uuid7())


def _identity(version: int, written: datetime) -> Identity:
    """A further subscription record of version `version`, last written at `written` (for `refusals.end_of`)."""
    return Identity(
        id=_id(),
        owner=Owner(_id(), "user"),
        kind="claude_subscription",
        version=version,
        epoch=1,
        header_text="{}",
        ct=b"",
        sig=b"",
        primary=False,
        created_at=written,
        updated_at=written,
    )


def _cause(record: Identity, key: str, row: tuple[Any, ...]) -> str:
    end = refusals.end_of(record, key, row, NOON)
    assert end is not None
    return str(end["cause"])


def _path(record: str) -> str:
    return f"/v1/subscriptions/{record}/limits"


def _history(keys: Keys, record: str, cursor: str | None = None) -> Json:
    """The writer's answer of the route for `record` (the page after `cursor`)."""
    params = {} if cursor is None else {"cursor": cursor}
    response = keys.bill.scene.writer.browser.get(_path(record), params=params)
    assert response.status_code == 200, response.text
    found: Json = response.json()
    return found


def _observe(keys: Keys, session: str, key: str, status: str, **fields: Any) -> list[str]:
    """One observation of a session's gateway on the access `key`, observed now under an order made two minutes ago and
    kept now by the hub's writer (`limits.observe`); the kinds of the limits it made."""
    now = _now(keys)
    seen = Observed(
        session=UUID(session),
        seq=1,
        org=UUID(keys.org),
        device=UUID(keys.device.id),
        key=key,
        status=status,
        model=fields.pop("model", None),
        at=now,
        provisioned=now - timedelta(seconds=120),
        **fields,
    )
    with keys.hub.pool.connection() as connection, connection.transaction():
        return limits.observe(connection, seen, now)


def _version(keys: Keys, record: str, version: int) -> datetime:
    """A new version of the record, written now (as `records.put_identity` writes it); its time."""
    now = _now(keys)
    keys.execute("UPDATE hub.credential SET version = %s, updated_at = %s WHERE id = %s", version, now, record)
    return now


def _items(answer: Json) -> dict[tuple[str, datetime], Json]:
    """The limits of an answer by kind and time (no two of the tests share both)."""
    found = {(item["kind"], datetime.fromisoformat(item["at"])): item for item in answer["limits"]}
    assert len(found) == len(answer["limits"])
    return found


def _ends(answer: Json) -> dict[tuple[str, datetime], tuple[Any, Any]]:
    """`(status, end)` of every limit of an answer by kind and time."""
    return {key: (item["status"], item["end"]) for key, item in _items(answer).items()}


@dataclass(frozen=True)
class Made:
    """The limits `_every_kind` made of a further record: their times and the sessions of two of them."""

    record: str
    refused_at: datetime
    deferred_at: datetime
    streak_at: datetime
    read_at: datetime
    model_at: datetime
    wait_at: datetime
    blocked_at: datetime
    forbidden_at: datetime
    stranger: str
    blocking: str


def _refused(keys: Keys, record: str) -> datetime:
    """The runner of the session's device refuses an order that names the record (ADR-818 section 5); its time."""
    placed, order = _placed(keys)
    assert order == Order("subscription", SHARED, record)
    refusal = Refused(UUID(placed), _current(keys, placed)[0], UUID(keys.org), UUID(keys.device.id), "unreadable")
    refused_at = _wait(keys, 120)
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert limits.refuse(connection, refusal, refused_at) is True
    return refused_at


def _every_kind(keys: Keys) -> Made:
    """Every kind of limit of a further record of `writer` at version 1, made by the hub's writers one after another."""
    record = _further(keys, keys.bill.scene.writer.id, 20, fetched=_now(keys))
    refused_at = _refused(keys, record)
    # a `429` defers the record, two more of the same session use it up (a streak)
    deferring = _session(keys)
    _wait(keys, 1)
    assert _observe(keys, deferring, record, "429") == ["deferred"]
    deferred_at = _now(keys)
    _wait(keys, 1)
    assert _observe(keys, deferring, record, "429") == []
    _wait(keys, 1)
    assert _observe(keys, deferring, record, "429") == ["exhausted"]
    streak_at = _now(keys)
    # a reading that shows the record used up ends the streak mark (`limits.read`)
    read_at = _wait(keys, 10)
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert limits.read(connection, record, read_at, full=True) == 1
    # a model the plan does not hold, refused for six hours, of a session the hub does not know
    stranger = str(uuid7())
    _wait(keys, 1)
    assert _observe(keys, stranger, record, "model_not_in_plan", model="model-x") == ["refused_model"]
    model_at = _now(keys)
    # a `429` with a provider's wait longer than the streak window uses the record up at once
    waiting = _session(keys)
    _wait(keys, 1)
    assert _observe(keys, waiting, record, "429", retry_after=7200) == ["deferred", "exhausted"]
    wait_at = _now(keys)
    # a `401` and a `403` block the record's version 1
    blocking, other = _session(keys), _session(keys)
    _wait(keys, 1)
    assert _observe(keys, blocking, record, "401") == ["blocked"]
    blocked_at = _now(keys)
    _wait(keys, 1)
    assert _observe(keys, other, record, "403") == ["blocked"]
    forbidden_at = _now(keys)
    return Made(
        record,
        refused_at,
        deferred_at,
        streak_at,
        read_at,
        model_at,
        wait_at,
        blocked_at,
        forbidden_at,
        stranger,
        blocking,
    )


@each_kind()
def test_every_kind_with_its_status_newest_first(keys: Keys, subscription_kind: str) -> None:
    """Every kind of limit of a further record with the status that made it, newest first; a reading ended the streak
    mark, everything else holds. A refusal of the runner's own check has no status. The session's workgroup,
    organization and device are named while the owner reads that workgroup; a session the hub does not know has no
    task and is not readable."""
    keys.kind = subscription_kind
    made = _every_kind(keys)
    record, blocking, stranger = made.record, made.blocking, made.stranger
    refused_at, deferred_at, streak_at, read_at = made.refused_at, made.deferred_at, made.streak_at, made.read_at
    model_at, wait_at, blocked_at, forbidden_at = made.model_at, made.wait_at, made.blocked_at, made.forbidden_at
    answer = _history(keys, record)
    now = _now(keys)
    assert (answer["subscription_id"], answer["primary"], answer["version"], answer["at"]) == (
        record,
        False,
        1,
        format_time(now),
    )
    assert answer["next_cursor"] is None
    # newest first; the two limits of one observation have the same time
    assert [item["at"] for item in answer["limits"]] == [
        format_time(at)
        for at in (forbidden_at, blocked_at, wait_at, wait_at, model_at, streak_at, deferred_at, refused_at)
    ]
    held = _ends(answer)
    assert held == {
        ("blocked", forbidden_at): ("403", None),
        ("blocked", blocked_at): ("401", None),
        ("exhausted", wait_at): ("429", None),
        ("deferred", wait_at): ("429", None),
        ("refused_model", model_at): ("model_not_in_plan", None),
        ("exhausted", streak_at): ("429", {"cause": "reading", "at": format_time(read_at)}),
        ("deferred", deferred_at): ("429", None),
        ("runner_refused", refused_at): (None, None),
    }
    items = _items(answer)
    model = items[("refused_model", model_at)]
    assert (model["model"], model["until"], model["identity"], model["reason"]) == (
        "model-x",
        format_time(model_at + limits.REFUSED_MODEL_TIME),
        "1",
        None,
    )
    assert (model["session_id"], model["task_id"], model["readable"]) == (stranger, None, False)
    assert (model["wg_id"], model["org_id"], model["device_id"]) == (None, None, None)
    assert items[("exhausted", wait_at)]["reason"] == limits.RETRY_AFTER
    assert items[("runner_refused", refused_at)]["reason"] == "unreadable"
    blocked = items[("blocked", blocked_at)]
    [(task, wg, org)] = keys.rows("SELECT task_id, wg_id, org_id FROM hub.session WHERE id = %s", blocking)
    assert (blocked["session_id"], blocked["task_id"], blocked["readable"]) == (blocking, str(task), True)
    assert (blocked["wg_id"], blocked["org_id"], blocked["device_id"]) == (str(wg), str(org), keys.device.id)
    assert (blocked["until"], blocked["model"], blocked["identity"], blocked["reason"]) == (None, None, "1", None)


@each_kind()
def test_what_ended_each_limit(keys: Keys, subscription_kind: str) -> None:
    """Every end: its time passed, a reading, a new version with its time while the record's version is the next one,
    without a time after a further version."""
    keys.kind = subscription_kind
    made = _every_kind(keys)
    record, refused_at, deferred_at, streak_at = made.record, made.refused_at, made.deferred_at, made.streak_at
    read_at, model_at, wait_at = made.read_at, made.model_at, made.wait_at
    blocked_at, forbidden_at = made.blocked_at, made.forbidden_at
    # 300 s later the deferrals and the runner's refusal have ended by their time
    _wait(keys, 300)
    ends = _ends(_history(keys, record))
    assert ends[("deferred", wait_at)][1] == {"cause": "until", "at": format_time(wait_at + limits.DEFER)}
    assert ends[("deferred", deferred_at)][1] == {"cause": "until", "at": format_time(deferred_at + limits.DEFER)}
    assert ends[("runner_refused", refused_at)][1] == {
        "cause": "until",
        "at": format_time(refused_at + limits.RUNNER_REFUSED_TIME),
    }
    # a new login writes version 2: every limit of version 1 that still held ends at that write
    written = _version(keys, record, 2)
    answer = _history(keys, record)
    assert answer["version"] == 2
    by_version = {"cause": "version", "at": format_time(written)}
    ends = _ends(answer)
    held = (("blocked", forbidden_at), ("blocked", blocked_at), ("exhausted", wait_at), ("refused_model", model_at))
    for limit in held:
        assert ends[limit][1] == by_version, limit
    assert ends[("deferred", wait_at)][1]["cause"] == "until"  # it had ended before
    # after a further version the time of the step from version 1 is not kept where a reader reads it: the new version
    # ended what held after the current version's write; an end before that write may have come first
    _wait(keys, 1)
    third = _version(keys, record, 3)
    ends = _ends(_history(keys, record))
    for limit in (("blocked", forbidden_at), ("exhausted", wait_at), ("refused_model", model_at)):
        assert ends[limit][1] == {"cause": "version", "at": None}, limit
    assert ends[("deferred", wait_at)][1] == {"cause": "until", "at": format_time(wait_at + limits.DEFER)}
    assert ends[("exhausted", streak_at)][1] == {"cause": "reading", "at": format_time(read_at)}
    assert wait_at + limits.DEFER < third


@each_kind()
def test_a_block_of_the_primary_record_ends_with_its_new_version(keys: Keys, subscription_kind: str) -> None:
    """The limits of the primary record are kept under its owner's key (`limits.own_key`) and name no record version;
    the block ends when the owner stores the record again (`limits.renewed`)."""
    keys.kind = subscription_kind
    meter, writer = keys.bill.meter, keys.bill.scene.writer
    meter.subscribe(writer)
    [(primary,)] = keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s AND is_primary", writer.id)
    session = _session(keys)
    _wait(keys, 120)
    assert _observe(keys, session, keys.own_key(writer.id), "401") == ["blocked"]
    blocked_at = _now(keys)
    answer = _history(keys, primary)
    assert answer["primary"] is True
    [item] = answer["limits"]
    assert (item["kind"], item["status"], item["identity"], item["at"], item["end"]) == (
        "blocked",
        "401",
        None,
        format_time(blocked_at),
        None,
    )
    # the status is that of the observation kept with the limit: another one of the same session, access and time that
    # reached the hub at another moment (a repeated push) is not the one that made it
    keys.execute(
        "INSERT INTO hub.access_observation (id, session_id, seq, org_id, device_id, access_key, status, effect, at,"
        " received_at) VALUES (%s, %s, 1, %s, %s, %s, '403', 'blocked', %s, %s)",
        uuid7(0),
        session,
        keys.org,
        keys.device.id,
        keys.own_key(writer.id),
        blocked_at,
        blocked_at + timedelta(seconds=5),
    )
    assert _history(keys, primary)["limits"][0]["status"] == "401"
    renewed = _wait(keys, 30)
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert limits.renewed(connection, writer.id, renewed, meter.family) == [UUID(session)]
    # `limits.renewed` keeps no cause: the stored column is NULL and the hub derives `version`
    assert keys.rows("SELECT ended_by FROM hub.access_limit WHERE access_key = %s", keys.own_key(writer.id)) == [
        (None,)
    ]
    assert _history(keys, primary)["limits"][0]["end"] == {"cause": "version", "at": format_time(renewed)}
    # once the owner no longer reads the session's workgroup, the limit keeps its session and task and names neither
    # the workgroup, the organization nor the device
    keys.execute("UPDATE hub.wg_access SET revoked_seq = granted_seq + 1 WHERE user_id = %s", writer.id)
    [item] = _history(keys, primary)["limits"]
    assert (item["session_id"], item["readable"], item["wg_id"], item["org_id"], item["device_id"]) == (
        session,
        False,
        None,
        None,
        None,
    )
    assert item["task_id"] is not None


def _seen(keys: Keys, session: str, key: str, status: str, *, effect: str, at: datetime) -> None:
    """An observation of `session` on `key` at `at`, received at `at`, with an ID older than every one the hub's
    writers make (so it comes first wherever only the ID orders)."""
    keys.execute(
        "INSERT INTO hub.access_observation (id, session_id, seq, org_id, device_id, access_key, status, effect, at,"
        " received_at) VALUES (%s, %s, 1, %s, %s, %s, %s, %s, %s, %s)",
        uuid7(0),
        session,
        keys.org,
        keys.device.id,
        key,
        status,
        effect,
        at,
        at,
    )


@each_kind()
def test_a_success_of_the_same_push_is_no_status(keys: Keys, subscription_kind: str) -> None:
    """One push has one hub time: an answered request (`limits.success`) and a refusal of the runner's own check
    (`limits.refuse`) of the same session in one push keep a `success` row and a `runner_refused` limit with the same
    times. The limit has no status, and a `success` row is never the status of a limit."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    record = _further(keys, writer, 20, fetched=_now(keys))
    placed, order = _placed(keys)
    assert order == Order("subscription", SHARED, record)
    _wait(keys, 120)
    assert _observe(keys, placed, record, "429") == ["deferred"]  # an open streak the answered request ends
    now = _wait(keys, 1)
    refusal = Refused(UUID(placed), _current(keys, placed)[0], UUID(keys.org), UUID(keys.device.id), "unreadable")
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert limits.success(connection, UUID(placed), now) is True
        assert limits.refuse(connection, refusal, now) is True
    assert {item["kind"]: item["status"] for item in _history(keys, record)["limits"]} == {
        "runner_refused": None,
        "deferred": "429",
    }
    # the runner's own check has no observation at all: not even a refusal of the same session and times is its status
    _seen(keys, placed, record, "401", effect="ignored", at=now)
    assert [item["status"] for item in _history(keys, record)["limits"] if item["kind"] == "runner_refused"] == [None]
    # a provider's long wait makes a mark of the kind `exhausted` that no observation has as its effect: a `success`
    # row of the same session and times is not its status, though it comes first by its ID
    waiting = _session(keys)
    _wait(keys, 1)
    assert _observe(keys, waiting, record, "429", retry_after=7200) == ["deferred", "exhausted"]
    _seen(keys, waiting, record, "success", effect="success", at=_now(keys))
    statuses = [(item["kind"], item["status"]) for item in _history(keys, record)["limits"][:2]]
    assert sorted(statuses) == [("deferred", "429"), ("exhausted", "429")]


@each_kind()
def test_the_status_is_the_refusal_that_made_the_limit(keys: Keys, subscription_kind: str) -> None:
    """Of the observations of the limit's session and time, the one of the limit's access whose effect is the limit's
    kind is the status: another observation of the same times without that effect, and one of another access, come
    first by their IDs and are not taken."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    record, other = _further(keys, writer, 20, fetched=_now(keys)), _further(keys, writer, 25, fetched=_now(keys))
    session = _session(keys)
    _wait(keys, 300)
    assert _observe(keys, session, record, "401") == ["blocked"]
    blocked_at = _now(keys)
    _seen(keys, session, record, "429", effect="ignored", at=blocked_at)
    _seen(keys, session, other, "403", effect="blocked", at=blocked_at)
    [item] = _history(keys, record)["limits"]
    assert (item["kind"], item["status"]) == ("blocked", "401")


def _holds(keys: Keys, record: str) -> list[str]:
    """The kinds of the record's limits that hold now as the hub decides with them (`limits.active`)."""
    with keys.hub.pool.connection() as connection:
        return [limit.kind for limit in limits.active(connection, [record], _now(keys)).get(record, [])]


@each_kind()
def test_a_limit_made_for_a_version_the_record_does_not_hold(keys: Keys, subscription_kind: str) -> None:
    """A `model_not_in_plan` makes its limit before any version check and stamps the version the observation names
    (`limits._LIMITED`), which may be newer or older than the record's. A limit made for a version the record has not
    reached does not hold - `other_version`, no time - until the record reaches that version; one made for an older
    version when the record's current version was written before the limit was made never held, whatever the gap; an
    identity that is no version number does not hold and does not break the answer."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    record = _further(keys, writer, 20, fetched=_now(keys))
    session = _session(keys)
    _wait(keys, 300)
    ahead = ("refused_model", "model_not_in_plan")
    assert _observe(keys, session, record, ahead[1], model="model-x", record_version=5) == [ahead[0]]
    [item] = _history(keys, record)["limits"]
    assert (item["identity"], item["end"]) == ("5", {"cause": "other_version", "at": None})
    assert _holds(keys, record) == []
    # the record reaches version 5: the limit holds, as the hub decides with it
    _wait(keys, 1)
    _version(keys, record, 5)
    assert _holds(keys, record) == ["refused_model"]
    assert _history(keys, record)["limits"][0]["end"] is None
    # a refusal naming version 4, the one before the record's version 5 that was written before it: it never held
    _wait(keys, 1)
    assert _observe(keys, _session(keys), record, ahead[1], model="model-y", record_version=4) == [ahead[0]]
    older = _history(keys, record)["limits"][0]
    assert (older["model"], older["end"]) == ("model-y", {"cause": "other_version", "at": None})
    assert _holds(keys, record) == ["refused_model"]
    # naming version 3, two versions behind the record's version 5, which was written before it: never held either
    _wait(keys, 1)
    assert _observe(keys, _session(keys), record, ahead[1], model="model-z", record_version=3) == [ahead[0]]
    gap = _history(keys, record)["limits"][0]
    assert (gap["model"], gap["end"]) == ("model-z", {"cause": "other_version", "at": None})
    # an identity that is no plain version number
    # "²" is a digit to Python, but no number int() reads; "None" is the text of no number
    for identity in ("v5", "05", "²", "None"):
        keys.execute(
            "UPDATE hub.access_limit SET identity = %s WHERE access_key = %s AND model = 'model-x'", identity, record
        )
        found = [found for found in _history(keys, record)["limits"] if found["model"] == "model-x"]
        assert [(found[0]["identity"], found[0]["end"])] == [(identity, {"cause": "other_version", "at": None})]
        assert _holds(keys, record) == []


@each_kind()
def test_a_limit_made_two_versions_ahead_holds_only_at_its_version(keys: Keys, subscription_kind: str) -> None:
    """A limit made for version 3 while the record holds version 1: the record's next version 2, written after the
    limit, is still not the limit's version - `other_version`, it does not hold; version 3 makes it hold."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    record = _further(keys, writer, 20, fetched=_now(keys))
    session = _session(keys)
    _wait(keys, 300)
    assert _observe(keys, session, record, "model_not_in_plan", model="model-x", record_version=3) == ["refused_model"]
    _wait(keys, 1)
    _version(keys, record, 2)
    assert _history(keys, record)["limits"][0]["end"] == {"cause": "other_version", "at": None}
    assert _holds(keys, record) == []
    _wait(keys, 1)
    _version(keys, record, 3)
    assert _history(keys, record)["limits"][0]["end"] is None
    assert _holds(keys, record) == ["refused_model"]


@each_kind()
def test_a_new_version_ends_a_limit_at_its_write(keys: Keys, subscription_kind: str) -> None:
    """A limit of version 1 ends at the write of version 2, never before the limit. A current version written at the
    very time the limit was made counts as written after it (the hub keeps no order within one instant): the next
    version ends the limit at that time, a later one ends it without a time - never `other_version`. Written a moment
    before the limit, the limit never held."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    record = _further(keys, writer, 20, fetched=_now(keys))
    session = _session(keys)
    _wait(keys, 300)
    assert _observe(keys, session, record, "model_not_in_plan", model="model-x") == ["refused_model"]
    made = _now(keys)
    write = "UPDATE hub.credential SET version = %s, updated_at = %s WHERE id = %s"
    keys.execute(write, 2, made, record)
    assert _history(keys, record)["limits"][0]["end"] == {"cause": "version", "at": format_time(made)}
    keys.execute(write, 3, made, record)
    assert _history(keys, record)["limits"][0]["end"] == {"cause": "version", "at": None}
    keys.execute(write, 2, made - timedelta(microseconds=1), record)
    assert _history(keys, record)["limits"][0]["end"] == {"cause": "other_version", "at": None}


def _stored(keys: Keys, record: str) -> list[str | None]:
    """The column `hub.access_limit.ended_by` of every limit of a record, oldest first."""
    rows = keys.rows("SELECT ended_by FROM hub.access_limit WHERE access_key = %s ORDER BY at, id", record)
    return [row[0] for row in rows]


@each_kind()
def test_the_cause_of_an_end_is_read_from_its_column(keys: Keys, subscription_kind: str) -> None:
    """The writers of `limits` name the cause of an end in `hub.access_limit.ended_by`: a block of a record ended by
    an answered request of a session on it shows `success` - without the column the hub would derive `reading` for
    it - and a block ended by a readable reading shows `reading`."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    answered_record = _further(keys, writer, 20, fetched=_now(keys))
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, answered_record)
    read_record = _further(keys, writer, 25, fetched=_now(keys))
    _wait(keys, 300)
    assert _observe(keys, session, answered_record, "401") == ["blocked"]
    answered_block = _now(keys)
    _wait(keys, 1)
    assert _observe(keys, _session(keys), read_record, "401") == ["blocked"]
    read_block = _now(keys)
    # an answered request of the session on the record, made after the block, ends it (`limits.worked`)
    answered = _wait(keys, 5)
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert limits.worked(connection, UUID(session), answered, answered_record, now=answered) == answered_record
    assert _stored(keys, answered_record) == ["success"]
    [item] = _history(keys, answered_record)["limits"]
    assert (item["at"], item["end"]) == (
        format_time(answered_block),
        {"cause": "success", "at": format_time(answered)},
    )
    # a readable reading of the other record taken after its block ends it (`limits.read`)
    fetched = _wait(keys, 5)
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert limits.read(connection, read_record, fetched, full=False) == 1
    assert _stored(keys, read_record) == ["reading"]
    [item] = _history(keys, read_record)["limits"]
    assert (item["at"], item["end"]) == (format_time(read_block), {"cause": "reading", "at": format_time(fetched)})


def _deferrals(keys: Keys, count: int) -> tuple[str, datetime]:
    """A further record with `count` deferrals, two at each time, the newest made now; the record and now."""
    writer = keys.bill.scene.writer.id
    record = _further(keys, writer, 20, fetched=_now(keys))
    _wait(keys, 120)
    at = _now(keys)
    for index in range(count):
        keys.execute(
            "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
            " VALUES (%s, %s, 'deferred', %s, %s, %s, %s, %s, %s)",
            uuid7(),
            record,
            at - timedelta(seconds=index // 2),
            at + limits.DEFER,
            keys.org,
            str(uuid7()),
            keys.device.id,
            at,
        )
    return record, at


@each_kind()
def test_exactly_fifty_limits_are_one_page(keys: Keys, subscription_kind: str) -> None:
    """Exactly 50 limits fill one page and there is no further one: no cursor."""
    keys.kind = subscription_kind
    record, _at = _deferrals(keys, refusals.PAGE)
    answer = _history(keys, record)
    assert (len(answer["limits"]), answer["next_cursor"]) == (refusals.PAGE, None)


@each_kind()
def test_a_limit_ends_at_the_moment_its_time_is_reached(keys: Keys, subscription_kind: str) -> None:
    """A limit whose `until` is the hub's now does not hold any more (`limits.active`: `until > now`)."""
    keys.kind = subscription_kind
    record, at = _deferrals(keys, 1)
    keys.execute("UPDATE hub.access_limit SET until = %s WHERE access_key = %s", at, record)
    assert _history(keys, record)["limits"][0]["end"] == {"cause": "until", "at": format_time(at)}
    assert _holds(keys, record) == []


@each_kind()
def test_pages_of_fifty_newest_first(keys: Keys, subscription_kind: str) -> None:
    """At most 50 limits a page; `next_cursor` asks for the older ones, also among limits of the same time, until the
    last page, whose cursor is null. A cursor the hub did not make is refused."""
    keys.kind = subscription_kind
    record, at = _deferrals(keys, refusals.PAGE + 5)
    first = _history(keys, record)
    assert len(first["limits"]) == refusals.PAGE
    assert first["next_cursor"] is not None
    second = _history(keys, record, first["next_cursor"])
    assert len(second["limits"]) == 5
    assert second["next_cursor"] is None
    listed = [(item["at"], item["id"]) for item in [*first["limits"], *second["limits"]]]
    assert listed == sorted(listed, reverse=True)
    assert len({item[1] for item in listed}) == refusals.PAGE + 5
    assert {item["status"] for item in first["limits"]} == {None}  # no observation made them
    # the longest cursor the request contract lets the test client send: refused as one the hub did not make (a longer
    # one the client refuses to send; `test_a_cursor_longer_than_the_contract_or_nested_too_deep_is_refused`)
    longest = b64u_encode(b"[" * 192)
    assert len(longest) == refusals.CURSOR_MAX
    for cursor in ("not-a-cursor", "e30", refusals.cursor_text(at, _id()) + "A", longest):
        response = keys.bill.scene.writer.browser.get(_path(record), params={"cursor": cursor})
        assert response.status_code == 400, cursor
        assert response.json()["detail"]["pointers"] == ["/cursor"], response.text


@each_kind()
def test_the_history_comes_in_both_orders(keys: Keys, subscription_kind: str) -> None:
    """LISTS-VIEWS-TIMES: the first limit first with `sort=oldest`, also among limits of the same time; without a
    `limit` a page of `PAGE` in either order."""
    keys.kind = subscription_kind
    record, _at = _deferrals(keys, 5)
    reader, named = keys.bill.scene.writer.browser, {"cursor": "cursor", "following": "next_cursor"}
    listed = both_orders(reader, _path(record), "limits", **named)
    assert listed == _history(keys, record)["limits"]
    whole = reader.get(_path(record), params={"sort": "oldest"}).json()
    assert (whole["limits"], whole["next_cursor"], "total" in whole) == (listed[::-1], None, False)


@each_kind()
def test_only_the_owner_reads_the_history(keys: Keys, subscription_kind: str) -> None:
    """Another user - also a member of the organization the record is released to - and an unknown or malformed ID
    get `404 not_found`, as for `GET /v1/subscriptions/{id}`."""
    keys.kind = subscription_kind
    scene = keys.bill.scene
    record = _further(keys, scene.writer.id, 20, fetched=_now(keys))
    session = _session(keys)
    _wait(keys, 120)
    assert _observe(keys, session, record, "401") == ["blocked"]
    assert len(_history(keys, record)["limits"]) == 1
    # the owner's read is logged as `read.subscription.limits` (its detail checked against the contract)
    logged = audit_rows(keys.bill.meter.desk, "read.subscription.limits")
    assert [(kind, str(actor)) for kind, actor, _target, _detail in logged] == [("user", scene.writer.id)]
    for actor in (scene.reader, scene.admin):
        assert actor.browser.get(_path(record)).status_code == 404
    assert scene.writer.browser.get(_path(str(uuid7()))).status_code == 404
    assert scene.writer.browser.get(_path("not-a-uuid")).status_code == 404


@pytest.mark.parametrize(
    ("row", "cause"),
    [
        # a hub that keeps the cause of an end (`hub.access_limit.ended_by`) names it
        (("blocked", None, "success", "1"), "success"),
        # without it: a reading of a further record, the new version of the primary record's block
        (("blocked", None, None, "1"), "reading"),
    ],
)
def test_the_stored_cause_of_an_end_wins(row: tuple[Any, ...], cause: str) -> None:
    """`end_of` takes the cause `ended_by` names; without one it derives it from what could set `ended_at` before the
    column existed."""
    record = _identity(1, NOON)
    kind, until, ended_by, made_for = row
    ended = NOON - timedelta(minutes=5)
    full = (_id(), kind, NOON - timedelta(hours=1), until, ended, ended_by, None, None, made_for)
    assert refusals.end_of(record, str(record.id), full, NOON) == {"cause": cause, "at": format_time(ended)}
    own = limits.own_key(record.owner.id)
    assert _cause(record, own, (*full[:5], None, *full[6:])) == "version"
    # an exhausted mark of the primary record was ended by a reading
    exhausted = (full[0], limits.EXHAUSTED, *full[2:5], None, *full[6:])
    assert _cause(record, own, exhausted) == "reading"


def test_a_new_version_without_a_time_wins_only_over_ends_after_the_current_write() -> None:
    """The record is at version 3, written an hour ago; a limit of version 1 ended by a new version at an unknown time
    before that write. Its own time passed after the write: the new version came first (`at` null). Its time passed
    before the write: that end may have come first and is named."""
    written = NOON - timedelta(hours=1)
    record = _identity(3, written)
    made = NOON - timedelta(hours=3)

    def row(until: datetime | None) -> tuple[Any, ...]:
        return (_id(), limits.REFUSED_MODEL, made, until, None, None, "model-x", None, "1")

    key = str(record.id)
    assert refusals.end_of(record, key, row(NOON - timedelta(minutes=5)), NOON) == {"cause": "version", "at": None}
    before = NOON - timedelta(hours=2)
    assert refusals.end_of(record, key, row(before), NOON) == {"cause": "until", "at": format_time(before)}
    assert refusals.end_of(record, key, row(None), NOON) == {"cause": "version", "at": None}
    # its time passed exactly at the write: that end may have come first and is named
    assert refusals.end_of(record, key, row(written), NOON) == {"cause": "until", "at": format_time(written)}
    # the next version: its write is the end
    nxt = replace(record, version=2)
    assert refusals.end_of(nxt, key, row(None), NOON) == {"cause": "version", "at": format_time(written)}
    # the same version, its time not passed: it holds
    same = replace(record, version=1)
    assert refusals.end_of(same, key, row(NOON + timedelta(hours=1)), NOON) is None


def test_a_malformed_cursor_is_refused_before_any_read() -> None:
    assert refusals.checked(None) is None
    found = refusals.checked(refusals.cursor_text(NOON, _id()))
    assert found is not None
    with pytest.raises(HubError):
        refusals.checked("!")
    # a cursor that reads but is not the hub's own form (spaces in its JSON) is refused as well
    loose = b64u_encode(json.dumps({"at": 1, "id": str(uuid7())}).encode())
    with pytest.raises(HubError):
        refusals.checked(loose)


@pytest.mark.parametrize(
    "data",
    [
        b"not json",  # ValueError
        b'{"at": "soon", "id": "0190f000-0000-7000-8000-000000000701"}',  # TypeError
        b'{"at": 100000000000000000000000000000, "id": "0190f000-0000-7000-8000-000000000701"}',  # OverflowError
        b'{"at": 1, "id": "not-a-uuid"}',  # ValueError of the ID
        b'{"at": 1, "id": 701}',  # AttributeError
        b'{"id": "0190f000-0000-7000-8000-000000000701"}',  # KeyError
    ],
)
def test_every_malformed_cursor_is_refused_as_invalid(data: bytes) -> None:
    """Each way a cursor can fail to read is `400 request_invalid` at `/cursor`, never a failure of the hub."""
    with pytest.raises(HubError) as refused:
        refusals.checked(b64u_encode(data))
    assert refused.value.detail == {"pointers": ["/cursor"]}


def test_a_cursor_longer_than_the_contract_or_nested_too_deep_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cursor longer than the contract's 256 characters is refused before it is decoded; JSON nested deeper than
    the parser reads (a `RecursionError`, reached here only without the length bound) is refused as well, never a
    failure of the hub."""
    deep = b64u_encode(b"[" * 12000)
    assert len(deep) > refusals.CURSOR_MAX
    for cursor in (deep, "A" * (refusals.CURSOR_MAX + 1)):
        with pytest.raises(HubError) as refused:
            refusals.checked(cursor)
        assert refused.value.detail == {"pointers": ["/cursor"]}

    # a cursor over the bound is never decoded
    def undecodable(_text: str) -> bytes:
        raise AssertionError("decoded")

    with monkeypatch.context() as patched:
        patched.setattr(refusals, "b64u_decode", undecodable)
        with pytest.raises(HubError):
            refusals.checked("A" * (refusals.CURSOR_MAX + 1))
        # a cursor of exactly the bound is decoded
        with pytest.raises(AssertionError, match="decoded"):
            refusals.checked("A" * refusals.CURSOR_MAX)
    monkeypatch.setattr(refusals, "CURSOR_MAX", len(deep))
    with pytest.raises(HubError):
        refusals.checked(deep)


@each_kind()
def test_a_page_of_the_size_asked_for_names_the_number_of_the_limits(
    keys: Keys, subscription_kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`limit` sets the size of the page and adds `total`; without it the answer stays as before."""
    keys.kind = subscription_kind
    record, _at = _deferrals(keys, 5)
    whole = _history(keys, record)
    assert "total" not in whole
    reader = keys.bill.scene.writer.browser
    for limit in (1, 2, 5):
        found = walk(reader, _path(record), "limits", limit=limit, cursor="cursor", following="next_cursor")
        assert found == (whole["limits"], {5})
    monkeypatch.setattr(refusals, "TOTAL_MAX", 3)
    assert reader.get(_path(record), params={"limit": "1"}).json()["total"] == 4  # more than 3
    assert refused(reader, _path(record), limit="0") == ["/limit"]
