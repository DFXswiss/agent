"""U-HUB-models (KONZEPT E-101, ADR-5092): the model list of an organization for each of its members is kept in
`hub.org_model_list` by the jobs `models.lists` and `models.lists_named` before anybody asks, and `GET
/v1/orgs/{org}/models` answers the stored row as it is. What the list says is the subject of `test_choice.py`; here the
jobs, the events after which a row is computed again at once (KONZEPT E-105), the safety net beside them and the
request that computes nothing, with a real PostgreSQL; every answer of the route is checked against its contract by the
test client."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.device.wraps import WRAPS_SIGNAL
from agent_hub.jobs import Job, JobRunner
from agent_hub.jobs.runner import no_offsets
from agent_hub.models import choice, jobs, limits, listnames, lists, outbox
from agent_hub.models.listnames import Names
from agent_hub.stream import bus
from agent_hub.stream.publish import ALL, LISTS_NAMED, LIVE, TAKERS, Audience, MemoryPublisher, Published
from agent_hub.subscriptions import overview, store
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_choice import _quota, _record
from tests.platform.hub.orgs.support import new_id

Json = dict[str, Any]
Pair = tuple[UUID, UUID]
ACTIVE = (
    "SELECT org_id, principal_id FROM hub.org_member WHERE kind = 'user' AND removed_seq IS NULL"
    " ORDER BY org_id, principal_id"
)
STORED = "SELECT org_id, user_id FROM hub.org_model_list WHERE computed_at IS NOT NULL ORDER BY org_id, user_id"
"""The pairs with a stored list; a row that carries a failure alone holds none."""
AT = "SELECT org_id, user_id FROM hub.org_model_list WHERE computed_at = %s ORDER BY org_id, user_id"
SIGNAL = "access.candidate_rows"
SUBSCRIPTION_USED_UP = ("subscription", "quota_used_up")


@pytest.fixture(autouse=True)
def nothing_asked() -> Iterator[None]:
    """What the signals named, and the earliest time the jobs know, live in the process: no test leaves them to the
    next one."""
    listnames.ASKED.take(), listnames.ASKED.take_everyone(), listnames.ASKED.take_personal()
    lists.NEAREST.forget()
    lists.OWED.forget()
    yield
    listnames.ASKED.take(), listnames.ASKED.take_everyone(), listnames.ASKED.take_personal()
    lists.NEAREST.forget()
    lists.OWED.forget()


@pytest.fixture(autouse=True)
def no_kept_change(request: pytest.FixtureRequest) -> None:
    """What the scene itself kept in `hub.access_pending` is long ago: only a change of the test makes a row due."""
    if "keys" in request.fixturenames:
        found: Keys = request.getfixturevalue("keys")
        found.execute("UPDATE hub.access_pending SET requested_at = requested_at - interval '1 hour'")


def _pass(keys: Keys, job: lists.Pass | lists.Named | None = None) -> int:
    """One pass of the sweep `models.lists`, or of the job given (`lists.Named`: `models.lists_named`)."""
    return (job or lists.Pass())(keys.hub, sleep=lambda _seconds: None)


def _pairs(keys: Keys) -> list[Pair]:
    return [(org, user) for org, user in keys.rows(ACTIVE)]


CONCERNED = (
    "SELECT m.org_id, m.principal_id FROM hub.org_member m WHERE m.kind = 'user' AND m.removed_seq IS NULL"
    " AND (m.org_id = ANY(%s::uuid[]) OR (m.principal_id IN (SELECT a.principal_id FROM hub.org_member a"
    " WHERE a.kind = 'user' AND a.org_id = ANY(%s::uuid[]))"
    " AND EXISTS (SELECT 1 FROM hub.org o WHERE o.id = m.org_id AND o.private)))"
    " ORDER BY m.org_id, m.principal_id"
)


SHOWING = (
    "SELECT a.org_id FROM hub.access_candidate a WHERE a.owner_id = ANY(%s::uuid[]) OR a.owner_id IN"
    " (SELECT w.principal_id FROM hub.org_member w WHERE w.org_id = ANY(%s::uuid[]))"
)


MEMBERS = "SELECT principal_id FROM hub.org_member WHERE kind = 'user' AND org_id = ANY(%s::uuid[])"


def _concerned(keys: Keys, *orgs: Any, by_device: bool = False) -> list[Pair]:
    """The pairs a named organization stands for: its own, those of the organizations that show a record of it or of
    its members, and those the members of all of them have in a private organization; unless a device named it
    (`by_device`), also every pair of its own members, present and former."""
    direct = [str(org) for org in orgs]
    named = sorted({*direct, *(str(org) for (org,) in keys.rows(SHOWING, direct, direct))})
    found = {(org, user) for org, user in keys.rows(CONCERNED, named, named)}
    if not by_device:
        members = {user for (user,) in keys.rows(MEMBERS, direct)}
        found |= {pair for pair in _pairs(keys) if pair[1] in members}
    return sorted(found)


def _computed_now(keys: Keys) -> list[Pair]:
    """The pairs whose row was computed at the hub clock of now."""
    return [(org, user) for org, user in keys.rows(AT, keys.hub.clock())]


def _answer(keys: Keys, actor: Any = None) -> Json:
    response = (actor or keys.bill.scene.writer).browser.get(f"/v1/orgs/{keys.org}/models")
    assert response.status_code == 200, response.text
    found: Json = response.json()
    return found


def _settled(keys: Keys) -> lists.Pass:
    """A job whose first pass stored every row, a moment ago."""
    job = lists.Pass()
    assert _pass(keys, job) == len(_pairs(keys))
    assert _pass(keys, job) == 0
    keys.hub.clock.advance(lists.MARGIN.total_seconds() + 1)
    return job


def test_the_jobs_are_registered() -> None:
    [job] = [job for job in jobs.JOBS if job.name == "models.lists"]
    assert isinstance(job.run, lists.Pass)
    assert (job.wakeable, job.spacing_seconds) == (True, 2.0)
    # the sweep has one clock, the 60 s after which a row is old: its timed pass is the safety net of the events
    assert (job.interval_seconds, lists.EVERY, lists.STALE) == (60.0, timedelta(seconds=60), timedelta(minutes=5))
    # the clock of the figures a small view shows, named in one place
    assert (lists.EVERY, lists.STALE, lists.PAUSE_SECONDS) == (overview.EVERY, overview.STALE, overview.PAUSE_SECONDS)
    # what a write named is computed at once: a burst of wakes is one pass every 0.2 s
    [named] = [job for job in jobs.JOBS if job.name == "models.lists_named"]
    assert isinstance(named.run, lists.Named)
    assert (named.wakeable, named.spacing_seconds, named.interval_seconds) == (True, 0.2, 60.0)
    assert (lists.NAME, lists.NAMED_NAME) == (listnames.SWEEP, listnames.NAMED) == (job.name, named.name)


def test_before_the_first_pass_the_answer_holds_the_stored_default_and_no_model(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is computed for an answer without a row: it says so with `computed_at` null."""
    writer = keys.bill.scene.writer
    keys.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at)"
        " VALUES (%s, 'api_key', NULL, 'en', now())",
        writer.id,
    )

    def never(*_arguments: Any, **_named: Any) -> Json:
        raise AssertionError("the request computed the list")

    monkeypatch.setattr(choice, "org_models", never)
    assert _answer(keys) == {
        "default": {"model_access": "api_key", "model_id": None},
        "models": [],
        "withheld": [],
        "computed_at": None,
    }
    assert keys.rows(STORED) == []


def test_the_answer_is_the_stored_row_and_the_request_computes_nothing(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a pass the answer is the row with the time of its computation, also when the row says something else than
    the data does now."""
    writer = keys.bill.scene.writer
    assert _pass(keys) == len(_pairs(keys))
    computed = format_time(keys.hub.clock())
    shared = lists.shared_at(keys.hub, keys.hub.clock())
    with keys.hub.pool.connection() as connection, connection.transaction():
        expected = lists.compute(connection, UUID(keys.org), UUID(writer.id), shared)
    assert expected["models"]

    def never(*_arguments: Any, **_named: Any) -> Json:
        raise AssertionError("the request computed the list")

    monkeypatch.setattr(choice, "org_models", never)
    assert _answer(keys) == {**expected, "computed_at": computed}
    # the data changes: the request still answers what is stored
    _record(keys, writer.id, "claude_subscription")
    assert _answer(keys) == {**expected, "computed_at": computed}
    other = {**expected, "models": expected["models"][:1]}
    change = "UPDATE hub.org_model_list SET listed = %s WHERE org_id = %s AND user_id = %s"
    keys.execute(change, Jsonb(other), keys.org, writer.id)
    assert _answer(keys) == {**other, "computed_at": computed}


def test_every_active_member_of_every_organization_has_one_row(keys: Keys) -> None:
    pairs = _pairs(keys)
    assert len({user for _org, user in pairs}) > 1
    job = lists.Pass()
    assert _pass(keys, job) == len(pairs)
    assert [(org, user) for org, user in keys.rows(STORED)] == pairs
    # every row is younger than a minute: nothing is due, and then all of them are
    assert _pass(keys, job) == 0
    keys.hub.clock.advance(lists.EVERY.total_seconds() - 1)
    assert _pass(keys, job) == 0
    keys.hub.clock.advance(1)
    assert _pass(keys, job) == len(pairs)
    assert _computed_now(keys) == pairs


def test_a_row_of_a_person_who_is_no_member_is_never_answered(keys: Keys) -> None:
    """The right is checked before the row is read."""
    stranger = keys.bill.scene.stranger
    keys.execute(
        "INSERT INTO hub.org_model_list (org_id, user_id, listed, computed_at) VALUES (%s, %s, %s, %s)",
        keys.org,
        stranger.id,
        Jsonb({"default": {"model_access": "auto", "model_id": None}, "models": [], "withheld": []}),
        keys.hub.clock(),
    )
    assert stranger.browser.get(f"/v1/orgs/{keys.org}/models").status_code == 404


def test_a_row_older_than_five_minutes_is_not_answered(keys: Keys) -> None:
    _pass(keys)
    computed = format_time(keys.hub.clock())
    keys.hub.clock.advance(lists.STALE.total_seconds() - 1)
    assert _answer(keys)["computed_at"] == computed
    keys.hub.clock.advance(1)
    found = _answer(keys)
    assert (found["computed_at"], found["models"]) == (None, [])


def test_changed_settings_of_a_person_make_the_persons_rows_due(keys: Keys) -> None:
    """`PUT /v1/me/settings` keeps its change in `hub.access_pending`; the pass of the named job finds it there and
    computes the rows of that person alone, and the answer shows the new default only then."""
    writer = keys.bill.scene.writer
    _settled(keys)
    job = lists.Named()
    assert _pass(keys, job) == 0
    body = {"model_access": "api_key", "model_id": None, "locale": "en"}
    assert writer.browser.put("/v1/me/settings", json=body).status_code == 200
    assert _answer(keys)["default"]["model_access"] == "auto"
    mine = [pair for pair in _pairs(keys) if pair[1] == UUID(writer.id)]
    assert _pass(keys, job) == len(mine) > 0
    assert _computed_now(keys) == mine
    assert _answer(keys)["default"]["model_access"] == "api_key"
    # a change committed while the row was computed still counts: the row is due until a pass after the margin
    assert _pass(keys, job) == len(mine)
    keys.hub.clock.advance(lists.MARGIN.total_seconds() + 1)
    assert _pass(keys, job) == len(mine)
    keys.hub.clock.advance(1)
    assert _pass(keys, job) == 0


def test_the_signal_of_a_committed_write_makes_the_rows_it_concerns_due(keys: Keys) -> None:
    """`access.candidate_rows`: an organization's rows for an entry of its log and a person's for a new epoch of the
    person, by the named job; every row for a record, its use or the platform log, by the sweep - and for a new epoch
    of an owner as well, whose records may be released to any organization."""
    writer = UUID(keys.bill.scene.writer.id)
    pairs = _pairs(keys)
    sweep = _settled(keys)
    job = lists.Named()
    lists.on_moved(SIGNAL, {"org": new_id()})
    assert _pass(keys, job) == 0
    keys.hub.clock.advance(1)
    lists.on_moved(SIGNAL, {"owner": str(writer)})
    assert _pass(keys, job) == len([pair for pair in pairs if pair[1] == writer])
    assert _computed_now(keys) == [pair for pair in pairs if pair[1] == writer]
    assert _pass(keys, job) == 0  # taken and done
    keys.hub.clock.advance(1)
    assert _pass(keys, sweep) == len(pairs)  # the owner's records may serve any organization
    assert _pass(keys, sweep) == 0
    keys.hub.clock.advance(1)
    lists.on_moved(SIGNAL, {"org": keys.org})
    theirs = _concerned(keys, keys.org)
    assert {pair for pair in pairs if pair[0] == UUID(keys.org)} <= set(theirs)
    assert _pass(keys, job) == len(theirs) > 0
    assert _computed_now(keys) == theirs
    assert _pass(keys, sweep) == 0  # an entry of one organization's log asks for no other row
    for ids in ({"record": new_id()}, {"platform": 7}):
        keys.hub.clock.advance(1)
        lists.on_moved(SIGNAL, ids)
        assert _pass(keys, job) == 0  # nothing is named: every row is the sweep's
        assert _pass(keys, sweep) == len(pairs)
        assert _pass(keys, sweep) == 0


def test_the_first_passes_after_a_start_compute_every_row_again(keys: Keys) -> None:
    """The catalog of a release and its switches are read at the start of the hub."""
    pairs = _pairs(keys)
    _settled(keys)
    started = lists.Pass()
    assert _pass(keys, started) == len(pairs)
    assert _pass(keys, started) == 0


def test_the_earliest_time_a_list_names() -> None:
    now = parse_time("2027-01-01T12:00:00.000Z")

    def at(minutes: int) -> str:
        return format_time(now + timedelta(minutes=minutes))

    def model(until: str | None, *accesses: str | None, unpinned: str | None = None) -> Json:
        found: Json = {"until": until, "access": [{"until": entry} for entry in accesses]}
        return found if unpinned is None else {**found, "unpinned": {"until": unpinned}}

    assert lists.due_at({"models": [model(None, None, None)]}, now) is None
    assert lists.due_at({"models": [model(at(30), at(40), None), model(None, at(20))]}, now) == now + timedelta(
        minutes=20
    )
    assert lists.due_at({"models": [model(at(30), unpinned=at(10))]}, now) == now + timedelta(minutes=10)
    # a time that has passed is the end of nothing that is still to come
    assert lists.due_at({"models": [model(at(0), at(-5)), model(at(50))]}, now) == now + timedelta(minutes=50)


def test_a_row_is_computed_again_when_a_time_it_names_has_passed(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """A used-up quota that is released in 30 seconds: the row names that time, is not due before it and is computed
    again by the pass at that time, long before it is a minute old. The job asks its loop for that pass: a wait until
    the earliest time a stored row names, never a poll (KONZEPT E-105)."""
    asked: list[tuple[str, float]] = []
    monkeypatch.setattr(lists, "next_pass", lambda name, seconds: asked.append((name, seconds)))
    writer = keys.bill.scene.writer
    _settled(keys)
    job = lists.Named()
    assert _pass(keys, job) == 0
    asked.clear()
    soon = keys.hub.clock() + timedelta(seconds=30)
    _record(keys, writer.id, "claude_subscription")
    _quota(keys, writer.id, "five_hour", 100, soon)
    lists.on_moved(SIGNAL, {"owner": writer.id})
    keys.hub.clock.advance(1)
    mine = [pair for pair in _pairs(keys) if pair[1] == UUID(writer.id)]
    assert _pass(keys, job) == len(mine) > 0

    def used_up() -> set[str | None]:
        """The release times the list names for a used-up quota of the person's own subscription."""
        entries = [entry for model in _answer(keys)["models"] for entry in model["access"]]
        return {entry["until"] for entry in entries if (entry["kind"], entry["reason"]) == SUBSCRIPTION_USED_UP}

    assert used_up() == {format_time(soon)}
    due = "SELECT DISTINCT due_at FROM hub.org_model_list WHERE user_id = %s"
    assert keys.rows(due, writer.id) == [(soon,)]
    # the pass computed rows, so one pass follows after the margin of a change committed meanwhile, before that time
    assert asked == [(lists.NAMED_NAME, lists.FOLLOW_SECONDS)]
    keys.hub.clock.advance(28)
    assert _pass(keys, job) == 0
    assert used_up() == {format_time(soon)}
    # a pass that found nothing asks for the next one at the time the row names: one second from now
    assert asked[-1] == (lists.NAMED_NAME, 1.0)
    keys.hub.clock.advance(1)
    assert _pass(keys, job) == len(mine)
    assert _computed_now(keys) == mine
    assert format_time(soon) not in used_up()
    assert keys.rows(due, writer.id) != [(soon,)]


def test_a_failure_holds_up_nobody_and_comes_again_after_a_minute(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    pairs = _pairs(keys)
    assert len(pairs) > 1
    monkeypatch.setattr(lists, "PAIRS", 1)
    job, real = lists.Pass(), lists.compute

    def compute(connection: Any, org: UUID, user: UUID, shared: lists.Shared) -> Json:
        if (org, user) == pairs[0]:
            raise ValueError("no list")
        return real(connection, org, user, shared)

    monkeypatch.setattr(lists, "compute", compute)
    # one pair per pass: the first one fails and the next pass goes on with the second one
    assert [_pass(keys, job) for _pair in pairs] == [0] + [1] * (len(pairs) - 1)
    assert [(org, user) for org, user in keys.rows(STORED)] == pairs[1:]
    monkeypatch.setattr(lists, "compute", real)
    monkeypatch.setattr(lists, "PAIRS", 40)
    # the failed pair waits a minute like everybody
    assert [_pass(keys, job), _pass(keys, job)] == [0, 0]
    keys.hub.clock.advance(lists.EVERY.total_seconds())
    assert _pass(keys, job) == len(pairs)
    assert [(org, user) for org, user in keys.rows(STORED)] == pairs


def test_with_more_pairs_than_one_pass_takes_nobody_is_left_out(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every row is due again before the next pass: the pass goes on with the oldest row, never from the first pair."""
    pairs = _pairs(keys)
    assert len(pairs) > 1
    monkeypatch.setattr(lists, "PAIRS", 1)
    job = lists.Pass()
    for _pair in pairs:
        assert _pass(keys, job) == 1
        keys.hub.clock.advance(lists.EVERY.total_seconds())
    assert [(org, user) for org, user in keys.rows(STORED)] == pairs


def test_a_later_computation_is_never_replaced_by_an_earlier_one(keys: Keys, published: MemoryPublisher) -> None:
    org, user = UUID(keys.org), UUID(keys.bill.scene.writer.id)
    now = keys.hub.clock()
    later = lists.shared_at(keys.hub, now + timedelta(seconds=10))
    assert lists.write(keys.hub, org, user, later) is True
    published.clear()
    assert lists.write(keys.hub, org, user, lists.shared_at(keys.hub, now)) is False
    kept = "SELECT computed_at FROM hub.org_model_list WHERE org_id = %s AND user_id = %s"
    assert keys.rows(kept, keys.org, keys.bill.scene.writer.id) == [(later.now,)]
    # nothing was stored, so nothing is announced
    assert _frames(published) == []


def _frames(published: MemoryPublisher) -> list[tuple[str, UUID, Json]]:
    """The frames `org_models` in the order they were published: the kind and ID of the audience and the data."""
    found = [item for item in published.items() if item.frame == lists.FRAME]
    return [(item.audience.kind, item.audience.id, dict(item.data)) for item in found]


def _write(keys: Keys, org: UUID, user: UUID) -> bool:
    """Compute and store the row of one pair at the hub clock, as a pass does."""
    return lists.write(keys.hub, org, user, lists.shared_at(keys.hub, keys.hub.clock()))


def test_a_pass_announces_each_new_row_to_its_person_alone(keys: Keys, published: MemoryPublisher) -> None:
    """KONZEPT E-105: the frame `org_models` after the commit, to the user channel of the row's person, with the
    organization and the time of the computation and nothing of the list."""
    pairs = _pairs(keys)
    published.clear()
    assert _pass(keys) == len(pairs)
    at = format_time(keys.hub.clock())
    expected = [("user", user, {"org_id": str(org), "computed_at": at}) for org, user in pairs]
    assert sorted(_frames(published), key=str) == sorted(expected, key=str)
    # the row the frame names is the one the request answers
    assert _answer(keys)["computed_at"] == at


def test_a_row_is_announced_when_it_says_something_else_and_not_when_it_says_the_same(
    keys: Keys, published: MemoryPublisher
) -> None:
    writer = keys.bill.scene.writer
    org, user = UUID(keys.org), UUID(writer.id)
    assert _write(keys, org, user) is True
    published.clear()
    # computed again with the same content: stored with its new time, and no frame
    keys.hub.clock.advance(1)
    before = keys.rows("SELECT listed FROM hub.org_model_list WHERE org_id = %s AND user_id = %s", org, user)
    assert _write(keys, org, user) is False
    assert keys.rows(AT, keys.hub.clock()) == [(org, user)]
    assert keys.rows("SELECT listed FROM hub.org_model_list WHERE org_id = %s AND user_id = %s", org, user) == before
    assert _frames(published) == []
    # the person's default changed: the row says something else
    body = {"model_access": "api_key", "model_id": None, "locale": "en"}
    assert writer.browser.put("/v1/me/settings", json=body).status_code == 200
    keys.hub.clock.advance(1)
    assert _write(keys, org, user) is True
    at = format_time(keys.hub.clock())
    assert _frames(published) == [("user", user, {"org_id": str(org), "computed_at": at})]
    assert _answer(keys)["default"]["model_access"] == "api_key"


def test_a_row_that_follows_one_too_old_to_be_answered_is_announced(keys: Keys, published: MemoryPublisher) -> None:
    """The page was answered no list for the old row, so it waits for the frame also when the list says the same."""
    org, user = UUID(keys.org), UUID(keys.bill.scene.writer.id)
    assert _write(keys, org, user) is True
    keys.hub.clock.advance(lists.STALE.total_seconds())
    assert _answer(keys)["computed_at"] is None
    published.clear()
    assert _write(keys, org, user) is True
    at = format_time(keys.hub.clock())
    assert _frames(published) == [("user", user, {"org_id": str(org), "computed_at": at})]
    assert _answer(keys)["computed_at"] == at


def test_a_pair_that_fails_announces_nothing(
    keys: Keys, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    def compute(*_arguments: Any, **_named: Any) -> Json:
        raise ValueError("no list")

    monkeypatch.setattr(lists, "compute", compute)
    published.clear()
    assert _pass(keys) == 0
    assert _frames(published) == []
    assert keys.rows(STORED) == []


def test_a_removed_member_and_a_device_have_no_row(keys: Keys) -> None:
    """Only the active human members of an organization: a device of it is left out, and a person who left is computed
    no more; the row that person had stays and is read by nobody (E-66)."""
    reader = keys.bill.scene.reader
    device = new_id()
    joined = (
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " VALUES (%s, %s, 'device', 'device', 1)"
    )
    keys.execute(joined, keys.org, device)
    everyone = _pairs(keys)
    gone = (UUID(keys.org), UUID(reader.id))
    assert gone in everyone
    job = lists.Pass()
    assert _pass(keys, job) == len(everyone)
    assert [(org, user) for org, user in keys.rows(STORED)] == everyone
    keys.execute(LEAVE, keys.org, reader.id)
    left = _pairs(keys)
    assert left == [pair for pair in everyone if pair != gone]
    keys.hub.clock.advance(lists.EVERY.total_seconds())
    assert _pass(keys, job) == len(left)
    assert _computed_now(keys) == left
    assert [(org, user) for org, user in keys.rows(STORED)] == everyone
    # a signal that names the organization computes no row for either of them
    keys.hub.clock.advance(1)
    lists.on_moved(SIGNAL, {"org": keys.org})
    assert _pass(keys, lists.Named()) == len(_concerned(keys, keys.org)) > 0
    assert gone not in _computed_now(keys)
    assert set(_computed_now(keys)) >= {pair for pair in left if pair[0] == UUID(keys.org)}


def test_one_full_pass_takes_a_missing_row_first_also_while_every_row_is_asked_for_and_then_the_oldest(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new member never waits with an empty picker behind the rows a start of the hub computes again."""
    # a person who is no member while the job stores its first rows, and a member again afterwards: no row yet
    missing = (UUID(keys.org), UUID(keys.bill.scene.reader.id))
    member = "UPDATE hub.org_member SET removed_seq = %s WHERE org_id = %s AND principal_id = %s"
    keys.execute(member, 1_000_000, *missing)
    job = _settled(keys)
    keys.execute(member, None, *missing)
    pairs = _pairs(keys)
    assert missing in pairs
    assert len(pairs) >= 3
    assert missing not in [(org, user) for org, user in keys.rows(STORED)]
    keys.hub.clock.advance(lists.EVERY.total_seconds())  # every row is old
    now = keys.hub.clock()
    oldest = [pair for pair in pairs if pair != missing][-1]
    older = "UPDATE hub.org_model_list SET computed_at = computed_at - interval '10 seconds'"
    keys.execute(older + " WHERE org_id = %s AND user_id = %s", *oldest)
    old = [pair for pair in pairs if pair not in (missing, oldest)]
    # the safety net alone: the missing row (reason 0), then the old ones (reason 2), the oldest first
    found = job._due(keys.hub, now)
    assert [(org, user) for org, user, _computed, _reason in found] == [missing, oldest, *old]
    assert [reason for _org, _user, _computed, reason in found] == [0] + [lists.OLD] * (len(pairs) - 1)
    # every row is asked for (reason 1), as after a start of the hub: the missing row still comes first
    lists.on_moved(SIGNAL, {"platform": 7})
    keys.hub.clock.advance(1)
    found = job._due(keys.hub, keys.hub.clock())
    assert [(org, user) for org, user, _computed, _reason in found] == [missing, oldest, *old]
    assert [reason for _org, _user, _computed, reason in found] == [0] + [1] * (len(pairs) - 1)
    # a pass that takes two pairs takes these two, and the passes after it the other rows in their order
    monkeypatch.setattr(lists, "PAIRS", 2)
    assert _pass(keys, job) == 2
    assert _computed_now(keys) == sorted([missing, oldest])
    assert _pass(keys, job) == min(2, len(old))
    assert _computed_now(keys) == sorted([missing, oldest, *old[:2]])
    while _pass(keys, job):
        pass
    assert _computed_now(keys) == pairs


def test_what_a_signal_named_is_kept_while_a_pass_is_full(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass that took as many pairs as it may has not got through what was named: the next pass goes on with it,
    and the pass that finds nothing more forgets it."""
    mine = _concerned(keys, keys.org)
    assert len(mine) > 1
    sweep = _settled(keys)
    job = lists.Named()
    asked: list[tuple[str, float]] = []
    monkeypatch.setattr(lists, "next_pass", lambda name, seconds: asked.append((name, seconds)))
    monkeypatch.setattr(lists, "PAIRS", 1)
    lists.on_moved(SIGNAL, {"org": keys.org})
    assert [_pass(keys, job) for _pair in mine] == [1] * len(mine)
    assert _computed_now(keys) == mine
    assert job.names == Names(orgs={UUID(keys.org)})
    # a full pass is followed by the next one at once, not after the period of the job
    assert asked == [(lists.NAMED_NAME, 0.0)] * len(mine)
    assert _pass(keys, job) == 0
    assert job.names == Names()
    # and a write that concerns every row likewise, in the sweep
    keys.hub.clock.advance(1)
    asked.clear()
    lists.on_moved(SIGNAL, {"platform": 7})
    pairs = _pairs(keys)
    assert [_pass(keys, sweep) for _pair in pairs] == [1] * len(pairs)
    assert _computed_now(keys) == pairs
    assert sweep.everyone is True
    assert asked == [(lists.NAME, 0.0)] * len(pairs)
    assert _pass(keys, sweep) == 0
    assert sweep.everyone is False


DEVICE_SIGNALS = (
    "device.presence",
    "device.renewed",
    "device.certified",
    "device.decertified",
    "device.pause",
    "device.retired",
    "wraps.stored",
)


def _waker(woken: list[str]) -> Callable[[str], bool]:
    """`agent_hub.jobs.wake` of a process that runs the jobs: it notes the job and finds its loop."""

    def wake(name: str) -> bool:
        woken.append(name)
        return True

    return wake


def test_the_signals_of_the_models_area_and_of_a_device_wake_the_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each signal begins a pass at once and names what the pass computes again: the named job for an organization, a
    person, a device and the kept rows of a person, the sweep for every row."""
    from agent_hub.models import candidate_rows, pending, signals  # noqa: PLC0415 - the subscribers of the area
    from agent_hub.stream import presence  # noqa: PLC0415 - the name of its signal

    woken: list[str] = []
    monkeypatch.setattr(listnames, "wake", _waker(woken))
    assert lists.on_personal in signals.SUBSCRIBERS[pending.SIGNAL]
    assert lists.on_moved in signals.SUBSCRIBERS[candidate_rows.SIGNAL]
    org, owner, device = UUID(new_id()), UUID(new_id()), UUID(new_id())
    lists.on_personal(pending.SIGNAL, {})
    assert woken == [lists.NAMED_NAME]
    assert (listnames.ASKED.take(), listnames.ASKED.take_everyone()) == (Names(), False)
    lists.on_moved(candidate_rows.SIGNAL, {"org": str(org)})
    assert woken == [lists.NAMED_NAME] * 2
    assert (listnames.ASKED.take(), listnames.ASKED.take_everyone()) == (Names(orgs={org}), False)
    # a new epoch of an owner: its own rows at once, and every row, since its records may serve any organization
    lists.on_moved(candidate_rows.SIGNAL, {"owner": str(owner)})
    assert woken == [*[lists.NAMED_NAME] * 3, lists.NAME]
    assert (listnames.ASKED.take(), listnames.ASKED.take_everyone()) == (Names(orgs={owner}, users={owner}), True)
    lists.on_moved(candidate_rows.SIGNAL, {"record": new_id()})
    assert woken == [*[lists.NAMED_NAME] * 3, lists.NAME, lists.NAME]
    assert (listnames.ASKED.take(), listnames.ASKED.take_everyone()) == (Names(), True)
    # a write that names its rows through its effects: a person, an organization, or every row
    assert signals.SUBSCRIBERS[listnames.SIGNAL] == [lists.on_changed]
    lists.on_changed(listnames.SIGNAL, {"user": str(owner)})
    assert (listnames.ASKED.take(), listnames.ASKED.take_everyone()) == (Names(users={owner}), False)
    lists.on_changed(listnames.SIGNAL, {"org": org})
    assert (listnames.ASKED.take(), listnames.ASKED.take_everyone()) == (Names(orgs={org}), False)
    lists.on_changed(listnames.SIGNAL, {})
    assert (listnames.ASKED.take(), listnames.ASKED.take_everyone()) == (Names(), True)
    # a device that goes online or offline, connects anew with another runner, and every change of its state
    assert signals.DEVICE_SIGNALS == DEVICE_SIGNALS
    assert {presence.PRESENCE_SIGNAL, presence.RENEWED_SIGNAL} <= set(DEVICE_SIGNALS)
    # a key wrap stored for a device: with the key of an organization's records it opens their subscriptions
    assert WRAPS_SIGNAL in signals.DEVICE_SIGNALS
    woken.clear()
    for name in DEVICE_SIGNALS:
        assert signals.SUBSCRIBERS[name] == [lists.on_device]
    lists.on_device("device.presence", {"device_id": device, "online": 0})
    assert listnames.ASKED.take() == Names(devices={device})
    lists.on_device("device.certified", {"device": str(device)})
    assert listnames.ASKED.take() == Names(devices={device})
    assert woken == [lists.NAMED_NAME] * 2


def test_a_process_without_the_jobs_names_the_rows_to_the_other_processes(
    monkeypatch: pytest.MonkeyPatch, published: MemoryPublisher
) -> None:
    """No job of the lists runs here (`wake` finds no loop): what a write names goes to the live services of the
    process, which send it over the bus as the internal frame `org_models_named`, and the process that receives it
    keeps the names and wakes its own jobs. The publisher of the frames for browsers and devices never sees it."""
    org, user, device = UUID(new_id()), UUID(new_id()), UUID(new_id())
    monkeypatch.setattr(listnames, "wake", lambda _name: False)
    live = MemoryPublisher()  # stands for a live service of this process
    LIVE.attach(live)
    try:
        _named_to_the_other_processes(monkeypatch, published, live, (org, user, device))
    finally:
        LIVE.detach(live)
    # what nobody takes stays bounded: beyond the most names kept, every row is asked for instead
    monkeypatch.setattr(listnames, "MOST_KEPT", 3)
    listnames.ASKED.take(), listnames.ASKED.take_everyone()
    listnames.named(orgs=[UUID(new_id()) for _number in range(3)])
    assert (listnames.ASKED.take().count(), listnames.ASKED.take_everyone()) == (3, False)
    listnames.named(orgs=[UUID(new_id()) for _number in range(4)])
    assert (listnames.ASKED.take(), listnames.ASKED.take_everyone()) == (Names(), True)


def _named_to_the_other_processes(
    monkeypatch: pytest.MonkeyPatch, published: MemoryPublisher, live: MemoryPublisher, ids: tuple[UUID, UUID, UUID]
) -> None:
    org, user, device = ids
    published.clear()
    listnames.named(orgs=[org], users=[user], keys=["own:" + str(user)], devices=[device], everyone=True)
    listnames.personal()
    assert published.items() == []
    sent = live.items()
    assert [(item.audience, item.frame) for item in sent] == [(Audience("all", ALL), LISTS_NAMED)] * 6
    assert [dict(item.data) for item in sent] == [
        {"everyone": True},
        {"orgs": [str(org)]},
        {"users": [str(user)]},
        {"keys": ["own:" + str(user)]},
        {"devices": [str(device)]},
        {"personal": True},
    ]
    # each one travels as a bus message of its own, far below the limit of a notification
    for item in sent:
        message = bus.decode(bus.encode("another-process", item))
        assert (message.oversized, message.item) == (False, item)
    many = [UUID(new_id()) for _number in range(listnames.MOST + 1)]
    live.clear()
    listnames.named(orgs=many)
    assert [len(item.data["orgs"]) for item in live.items()] == [listnames.MOST, 1]
    # the receiving process: the live service hands the data to `received`, which wakes the jobs there
    listnames.ASKED.take(), listnames.ASKED.take_everyone()
    woken: list[str] = []
    monkeypatch.setattr(listnames, "wake", _waker(woken))
    live.clear()
    assert TAKERS[LISTS_NAMED] is listnames.received
    for item in sent:
        TAKERS[LISTS_NAMED](item.data)
    assert listnames.ASKED.take() == Names({org}, {user}, {"own:" + str(user)}, {device})
    assert listnames.ASKED.take_everyone() is True
    assert sorted(woken) == sorted([lists.NAME, *[lists.NAMED_NAME] * 5])
    assert (live.items(), published.items()) == ([], [])  # never handed on


def test_the_live_service_hands_a_named_message_to_the_jobs_and_to_no_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_hub.stream.service import StreamService  # noqa: PLC0415 - only this test needs the service

    taken: list[Any] = []
    delivered: list[Any] = []
    monkeypatch.setitem(TAKERS, LISTS_NAMED, taken.append)
    item = Published(Audience("all", ALL), LISTS_NAMED, {"personal": True})
    sent: list[str] = []
    service = SimpleNamespace(
        instance="here", bus=SimpleNamespace(send=sent.append), _call=lambda *call: delivered.append(call)
    )
    # from another process: taken by the area, delivered to no stream
    StreamService._on_message(service, bus.BusMessage("there", item))  # type: ignore[arg-type]
    assert (taken, delivered) == ([{"personal": True}], [])
    # published here: sent to the other processes, delivered to no stream of this one
    StreamService.publish(service, item)  # type: ignore[arg-type]
    assert (len(sent), delivered, len(taken)) == (1, [], 1)
    assert bus.decode(sent[0]).item == item


def test_a_row_keeps_the_access_keys_it_read_and_a_write_that_names_one_computes_it(keys: Keys) -> None:
    """A reading or a limit names the access key it is kept under; the rows whose computation read that key are
    computed again, and no other row."""
    writer = keys.bill.scene.writer
    _record(keys, writer.id, "claude_subscription")
    _settled(keys)
    own = limits.own_key(writer.id)
    kept = "SELECT org_id, user_id FROM hub.org_model_list WHERE access_keys ? %s ORDER BY org_id, user_id"
    mine = [pair for pair in _pairs(keys) if pair[1] == UUID(writer.id)]
    assert [(org, user) for org, user in keys.rows(kept, own)] == mine
    job = lists.Named()
    listnames.named(keys=["own:" + new_id()])
    assert _pass(keys, job) == 0
    keys.hub.clock.advance(1)
    listnames.named(keys=[own])
    assert _pass(keys, job) == len(mine) > 0
    assert _computed_now(keys) == mine
    assert _pass(keys, job) == 0


def test_a_named_device_stands_for_the_organizations_it_is_or_was_a_member_of(keys: Keys) -> None:
    _settled(keys)
    job = lists.Named()
    member = "SELECT org_id FROM hub.org_member WHERE principal_id = %s"
    orgs = {org for (org,) in keys.rows(member, keys.device.id)}
    assert orgs
    theirs = _concerned(keys, *orgs, by_device=True)
    assert {pair for pair in _pairs(keys) if pair[0] in orgs} <= set(theirs)
    lists.on_device("device.presence", {"device_id": new_id(), "online": 1})
    assert _pass(keys, job) == 0
    keys.hub.clock.advance(1)
    lists.on_device("device.presence", {"device_id": keys.device.id, "online": 0})
    assert _pass(keys, job) == len(theirs) > 0
    assert _computed_now(keys) == theirs
    # a new connection of a device that is still online may announce other features or another runner version
    keys.hub.clock.advance(1)
    lists.on_device("device.renewed", {"device_id": keys.device.id})
    assert _pass(keys, job) == len(theirs)


def test_a_key_wrap_stored_for_a_device_names_the_rows_of_its_organizations(keys: Keys) -> None:
    """Whether a device opens an organization's subscription decides whether a person's own login of the same account
    gives way there (`opening.places`), and a device opens it only with the key wrapped for it. The routes that store
    a wrap send `wraps.stored` after their commit; its subscribers of the models area name the device, so the rows of
    its organizations are computed - also for a platform device, whose wraps arrive after the entry that admits it."""
    from agent_hub.models import signals  # noqa: PLC0415 - the subscribers of the area

    _settled(keys)
    job = lists.Named()
    member = "SELECT org_id FROM hub.org_member WHERE principal_id = %s"
    orgs = {org for (org,) in keys.rows(member, keys.device.id)}
    theirs = _concerned(keys, *orgs, by_device=True)
    assert theirs
    for subscriber in signals.SUBSCRIBERS.get(WRAPS_SIGNAL, ()):  # what `signals.emit` calls after the commit
        subscriber(WRAPS_SIGNAL, {"device_id": UUID(keys.device.id)})
    assert _pass(keys, job) == len(theirs)
    assert _computed_now(keys) == theirs


def test_a_named_platform_device_stands_for_every_row(keys: Keys) -> None:
    """A central executor serves the model traffic of every organization, so what a platform device announces, and its
    state, may change any row: the named job asks for every row, by a statement of its own."""
    sweep = _settled(keys)
    job = lists.Named()
    device = keys.device.id
    [(kind,)] = keys.rows("SELECT kind FROM hub.device WHERE id = %s", device)
    lists.on_device("device.renewed", {"device_id": device})
    _pass(keys, job)
    assert listnames.ASKED.take_everyone() is (kind == "platform")
    keys.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", device)
    keys.hub.clock.advance(1)
    lists.on_device("device.retired", {"device_id": device})
    _pass(keys, job)
    keys.hub.clock.advance(1)
    assert _pass(keys, sweep) == len(_pairs(keys))
    assert _pass(keys, sweep) == 0


def test_a_named_organization_stands_for_the_private_organizations_of_its_members(keys: Keys) -> None:
    """The private organization of an admin is served with the records, the devices and the log of the organizations
    that person is an admin of: a write that names one of them computes the row of the private organization too, and
    no row of anybody else."""
    writer = keys.bill.scene.writer
    private = new_id()
    keys.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, true, %s, %s, %s, 0, '')",
        private,
        new_id(),
        writer.id,
        keys.hub.clock(),
    )
    keys.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user', 'admin', 0)",
        private,
        writer.id,
    )
    own = (UUID(private), UUID(writer.id))
    _settled(keys)
    job = lists.Named()
    lists.on_moved(SIGNAL, {"org": new_id()})
    assert _pass(keys, job) == 0
    keys.hub.clock.advance(1)
    lists.on_moved(SIGNAL, {"org": keys.org})
    theirs = _concerned(keys, keys.org)
    assert own in theirs
    assert _pass(keys, job) == len(theirs)
    assert _computed_now(keys) == theirs
    # and so does a device of that organization
    member = "SELECT 1 FROM hub.org_member WHERE org_id = %s AND principal_id = %s"
    if keys.rows(member, keys.org, keys.device.id):
        keys.hub.clock.advance(1)
        lists.on_device("device.presence", {"device_id": keys.device.id, "online": 1})
        _pass(keys, job)
        assert own in _computed_now(keys)


def test_a_named_organization_stands_for_those_that_show_a_record_of_it_or_its_members(keys: Keys) -> None:
    """The verdict on a record is judged by the logs of its owner's organizations, so an entry of such a log changes
    the list of every organization the record is released to: the rows of an organization whose prepared candidate
    list holds a record of the named organization, or of one of its members, are computed with it."""
    writer = keys.bill.scene.writer
    _settled(keys)
    other = new_id()
    keys.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, %s, 0, '')",
        other,
        new_id(),
        writer.id,
        keys.hub.clock(),
    )
    keys.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user', 'admin', 0)",
        other,
        writer.id,
    )
    theirs = (UUID(other), UUID(writer.id))
    # the organization whose log gets an entry: the writer is no member of it, one other person is
    source, stranger = new_id(), new_id()
    keys.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user', 'admin', 0)",
        source,
        stranger,
    )

    def due() -> set[Pair]:
        """The pairs of a pass of the named job after an entry of the organization's log."""
        job = lists.Named()
        lists.on_moved(SIGNAL, {"org": source})
        return {(org, user) for org, user, _computed in job._due(keys.hub, keys.hub.clock())}

    def shows(owner: str) -> None:
        """The other organization's prepared list holds a record of `owner`, and no other one."""
        now = keys.hub.clock()
        keys.execute("DELETE FROM hub.access_candidate WHERE org_id = %s", other)
        keys.execute(
            "INSERT INTO hub.access_candidate (org_id, platform, credential_id, owner_id, named, pooled,"
            " record_version, record_updated_at, use_set_at, verdict, author_key, mac, key_id, built_at)"
            " VALUES (%s, false, %s, %s, true, false, 1, %s, %s, 'verified', %s, %s, 'k', %s)",
            other,
            new_id(),
            owner,
            now,
            now,
            b"",
            bytes(32),
            now,
        )

    assert theirs not in due()  # it shows no record of that organization
    shows(new_id())
    assert theirs not in due()  # nor does a record of somebody else change that
    shows(source)  # a record the named organization owns
    assert theirs in due()
    shows(stranger)  # a record of a member of the named organization
    assert theirs in due()


def test_an_entry_of_an_organizations_log_names_every_row_of_its_members(keys: Keys) -> None:
    """The further records a person uses for the own sessions are shown in each of that person's organizations and
    judged by the logs of all of them (`choice._mine`, `verdict.Writers.readers`): an entry of one organization's log
    names the rows its members have in every other organization, private or not. A device that names the organization
    does not: its state is no part of a verdict."""
    writer = keys.bill.scene.writer
    _settled(keys)
    other = new_id()
    keys.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, %s, 0, '')",
        other,
        new_id(),
        writer.id,
        keys.hub.clock(),
    )
    keys.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user', 'admin', 0)",
        other,
        writer.id,
    )
    theirs = (UUID(other), UUID(writer.id))

    def due() -> set[Pair]:
        return {(org, user) for org, user, _computed in lists.Named()._due(keys.hub, keys.hub.clock())}

    lists.on_moved(SIGNAL, {"org": new_id()})  # an organization the person is no member of
    assert theirs not in due()
    lists.on_device("device.presence", {"device_id": keys.device.id, "online": 1})
    assert theirs not in due()
    lists.on_moved(SIGNAL, {"org": keys.org})
    found = due()
    assert theirs in found
    assert set(_concerned(keys, keys.org)) == found
    # a former member of the organization is judged by its log as well
    keys.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
        keys.org,
        writer.id,
    )
    lists.on_moved(SIGNAL, {"org": keys.org})
    assert theirs in due()


def test_a_named_own_key_stands_for_every_row_of_its_owner(keys: Keys) -> None:
    """A row whose own login gives way to an organization's subscription of the same account, or whose person holds no
    own login yet, reads no limit under the own key and keeps none; a measurement that names another account for the
    login is reported under that key, so the key stands for the owner's rows whatever they keep."""
    writer = keys.bill.scene.writer
    _settled(keys)
    own = limits.own_key(writer.id)
    kept = "SELECT 1 FROM hub.org_model_list WHERE access_keys ? %s"
    assert keys.rows(kept, own) == []  # no row read the key
    mine = [pair for pair in _pairs(keys) if pair[1] == UUID(writer.id)]
    job = lists.Named()
    listnames.named(keys=[limits.own_key(new_id()), limits.own_key(new_id(), "openai"), "own:", "dfxkey:" + new_id()])
    assert _pass(keys, job) == 0
    keys.hub.clock.advance(1)
    listnames.named(keys=[own])
    assert _pass(keys, job) == len(mine) > 0
    assert _computed_now(keys) == mine


def test_a_named_record_stands_for_every_key_of_that_record(keys: Keys) -> None:
    """A device reports what a record needs under the record's ID (the item `quota` with `subscription_id`), while the
    row of its owner reads a primary record under the own key and keeps only that one: the job reads the keys of a
    named record by its primary key, so the owner's rows are computed when the login of the record ends or is back."""
    writer = keys.bill.scene.writer
    _record(keys, writer.id, "claude_subscription")
    [(record,)] = keys.rows("SELECT id FROM hub.credential WHERE owner_id = %s AND is_primary", writer.id)
    _settled(keys)
    own = limits.own_key(writer.id)
    mine = [pair for pair in _pairs(keys) if pair[1] == UUID(writer.id)]
    kept = "SELECT org_id, user_id FROM hub.org_model_list WHERE access_keys ? %s ORDER BY org_id, user_id"
    assert [(org, user) for org, user in keys.rows(kept, own)] == mine
    assert keys.rows(kept, str(record)) == []  # no row keeps the ID of the primary record
    with keys.hub.pool.connection() as connection:
        assert store.keys_of(connection, [record, UUID(new_id())]) == {own}
    # one row of the owner keeps no own key, as a row whose own login gives way to an organization's subscription:
    # the owner of the keys read for the record stands for it
    org, user = mine[0]
    keys.execute("UPDATE hub.org_model_list SET access_keys = '[]' WHERE org_id = %s AND user_id = %s", org, user)
    assert mine[0] not in [(org, user) for org, user in keys.rows(kept, own)]
    job = lists.Named()
    listnames.named(keys=[new_id()])  # the ID of no record
    assert _pass(keys, job) == 0
    keys.hub.clock.advance(1)
    # the push of the device: the handler names the ID after the commit and runs no statement for it
    body = SimpleNamespace(
        family=None, failure=None, unopened=None, owner_id=writer.id, subscription_id=str(record), unavailable=True
    )
    item = SimpleNamespace(dropped=False, after=[])
    outbox.quota_read(item, body)  # type: ignore[arg-type]
    [call] = item.after
    call()
    assert _pass(keys, job) == len(mine) > 0
    assert _computed_now(keys) == mine


def test_a_write_of_a_further_subscription_names_every_row_through_its_effects(keys: Keys) -> None:
    """`pending.credential`: the owner's own record is found by the kept row; a further subscription, which may be
    released to any organization, records the signal once on the effects of its write, sent after the commit."""
    from agent_hub.models import pending  # noqa: PLC0415 - the writer of the kept rows
    from agent_hub.sessions.effects import Effects  # noqa: PLC0415 - what a write sends after its commit

    owner, now = UUID(keys.bill.scene.writer.id), keys.hub.clock()
    kind = "claude_subscription"
    effects, other = Effects(), Effects()
    with keys.hub.pool.connection() as connection:
        pending.credential(connection, effects, owner, kind, now)
        assert (listnames.SIGNAL, {}) not in effects.signals
        pending.credential(connection, effects, owner, kind, now, record=UUID(new_id()))
        pending.credential(connection, effects, owner, kind, now, record=UUID(new_id()), removed=True)
        pending.credential(connection, other, owner, "github", now, record=UUID(new_id()))  # no model access
        connection.rollback()  # the rows are not the subject here
    assert other.signals == []
    assert effects.signals.count((listnames.SIGNAL, {})) == 1
    assert listnames.ASKED.take_everyone() is False  # nothing before the signal is sent
    for name, ids in effects.signals:
        if name == listnames.SIGNAL:
            lists.on_changed(name, ids)
    assert listnames.ASKED.take_everyone() is True


def test_the_day_a_model_is_retired_is_a_time_the_row_names() -> None:
    """From the day (UTC) its provider retires a model no access offers it: the row is due at the beginning of that
    day, so the list without the model is computed at that moment."""
    now = parse_time("2027-01-01T12:00:00.000Z")
    soon = format_time(now + timedelta(days=3))
    models = [
        {"until": None, "access": [], "retires": "2027-01-02"},
        {"until": soon, "access": [], "retires": None},
        {"until": None, "access": [], "retires": "2026-12-31"},  # passed: the end of nothing that is still to come
        {"until": None, "access": []},
    ]
    assert lists.due_at({"models": models}, now) == parse_time("2027-01-02T00:00:00.000Z")
    assert lists.due_at({"models": models[1:]}, now) == now + timedelta(days=3)


def test_the_outbox_handlers_name_the_access_key_after_the_commit() -> None:
    """A reading, a limit and an ended block leave one call for after the commit of the push (`_listed`): it names the
    key in memory and wakes the job, and runs no statement."""
    item = SimpleNamespace(after=[])
    outbox._listed(item, [])  # type: ignore[arg-type]
    assert item.after == []
    own = "own:" + new_id()
    outbox._listed(item, [own])  # type: ignore[arg-type]
    assert listnames.ASKED.take() == Names()  # nothing before the commit
    [call] = item.after
    call()
    assert listnames.ASKED.take() == Names(keys={own})


def test_a_change_of_the_own_settings_reaches_the_stored_row_and_the_frame_within_a_second(
    keys: Keys, published: MemoryPublisher
) -> None:
    """KONZEPT E-105, with the job's own loop: from the answer of `PUT /v1/me/settings`, whose signal woke the job
    after its commit, to the stored row and the frame `org_models` of the person. Nothing is advanced and no pass is
    called by the test: the wake alone begins it, outside the period and the spacing of any other pass."""
    writer = keys.bill.scene.writer
    _settled(keys)
    mine = [pair for pair in _pairs(keys) if pair[1] == UUID(writer.id)]
    body = {"model_access": "api_key", "model_id": None, "locale": "en"}
    job = Job(lists.NAMED_NAME, lists.INTERVAL_SECONDS, lists.Named(), wakeable=True, spacing_seconds=0.2)

    async def scene() -> float:
        runner = JobRunner([job], keys.hub, start_offsets=no_offsets)
        runner.start()
        try:
            await asyncio.sleep(0.5)  # its first pass, which finds nothing, is over
            published.clear()
            response = await asyncio.to_thread(writer.browser.put, "/v1/me/settings", json=body)
            assert response.status_code == 200
            answered = time.monotonic()
            while len(_frames(published)) < len(mine):
                assert time.monotonic() - answered < 5, "no frame followed the change"
                await asyncio.sleep(0.005)
            return time.monotonic() - answered
        finally:
            await runner.stop()

    took = asyncio.run(scene())
    assert took < 1.0, took
    assert sorted(_frames(published), key=str) == sorted(
        [("user", user, {"org_id": str(org), "computed_at": format_time(keys.hub.clock())}) for org, user in mine],
        key=str,
    )
    assert _computed_now(keys) == mine
    assert _answer(keys)["default"]["model_access"] == "api_key"


def test_the_safety_net_logs_a_change_no_event_named(keys: Keys, caplog: pytest.LogCaptureFixture) -> None:
    """KONZEPT E-105 point 6: what the sweep finds changed in a row that is only old reached it by no event, which is
    a defect of the event path and is logged as one; a row that says the same is not."""
    writer = keys.bill.scene.writer
    job = _settled(keys)
    caplog.set_level(logging.INFO, logger="agent_hub")

    def missed() -> list[str]:
        found = [record.getMessage() for record in caplog.records]
        return [text for text in found if text.startswith("models.lists_event_missed ")]

    keys.hub.clock.advance(lists.EVERY.total_seconds())
    assert _pass(keys, job) == len(_pairs(keys))
    assert missed() == []
    # a change written past every signal
    keys.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at)"
        " VALUES (%s, 'api_key', NULL, 'en', now()) ON CONFLICT (user_id) DO UPDATE SET model_access = 'api_key'",
        writer.id,
    )
    keys.hub.clock.advance(lists.EVERY.total_seconds())
    mine = [pair for pair in _pairs(keys) if pair[1] == UUID(writer.id)]
    assert _pass(keys, job) == len(_pairs(keys))
    assert sorted(missed()) == sorted(
        f"models.lists_event_missed org={org} user={user} age_seconds=60" for org, user in mine
    )


def _behind(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    """The level and the text of the log lines of a pass that is behind."""
    found = [record for record in caplog.records if record.getMessage().startswith("models.lists_behind ")]
    return [(record.levelno, record.getMessage()) for record in found]


def test_a_pass_that_is_behind_says_so_in_one_log_line(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pairs = _pairs(keys)
    count = len(pairs)
    assert 1 < count < lists.PAIRS
    job = _settled(keys)
    caplog.set_level(logging.INFO, logger="agent_hub")
    # a pass that keeps up says nothing
    keys.hub.clock.advance(lists.EVERY.total_seconds())
    assert _pass(keys, job) == count
    assert _behind(caplog) == []
    # the job stood still for longer than a row is answered: every picker was empty, and the pass names it
    keys.hub.clock.advance(lists.STALE.total_seconds() + 7)
    assert _pass(keys, job) == count
    text = f"models.lists_behind due={count} stored={count} failed=0 unanswered={count} oldest_seconds=307 full=no"
    assert _behind(caplog) == [(logging.WARNING, text)]
    # a pass that took as many pairs as it may: more may be due
    caplog.clear()
    monkeypatch.setattr(lists, "PAIRS", 1)
    keys.hub.clock.advance(lists.EVERY.total_seconds())
    assert _pass(keys, job) == 1
    text = "models.lists_behind due=1 stored=1 failed=0 unanswered=0 oldest_seconds=0 full=yes"
    assert _behind(caplog) == [(logging.INFO, text)]
    # a pair that failed
    caplog.clear()

    def compute(*_arguments: Any, **_named: Any) -> Json:
        raise ValueError("no list")

    monkeypatch.setattr(lists, "compute", compute)
    assert _pass(keys, job) == 0
    text = "models.lists_behind due=1 stored=0 failed=1 unanswered=0 oldest_seconds=0 full=yes"
    assert _behind(caplog) == [(logging.WARNING, text)]


MARK = "SELECT since, alive_at FROM hub.org_model_list_alive"
TIMES = "SELECT computed_at FROM hub.org_model_list ORDER BY org_id, user_id"


def _served(keys: Keys, pairs: list[Pair]) -> list[str | None]:
    """The time the request answers for each pair at the hub clock of now, None where it answers no list."""
    with keys.hub.pool.connection() as connection, connection.transaction():
        return [lists.served(connection, org, user, keys.hub.clock())["computed_at"] for org, user in pairs]


def test_a_list_stays_answered_while_the_sweep_lives_whatever_the_age_of_its_row(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A hub with more pairs than the sweep gets through in five minutes: a row older than that is still answered,
    because the jobs lived all the time since it was computed (red before: every row the sweep had not reached again
    within five minutes was an empty list, without any event). After an outage longer than five minutes the rows from
    before it are answered to nobody until they are computed again."""
    pairs = _pairs(keys)
    assert len(pairs) >= 3
    job = lists.Pass()
    assert _pass(keys, job) == len(pairs)
    began = keys.hub.clock()
    # the first mark of a hub: what the age of a row answered until then stays answered
    first = began - lists.STALE
    assert keys.rows(MARK) == [(first, began)]
    # the sweep gets through one pair in half of the five minutes: the last pairs wait longer than that
    monkeypatch.setattr(lists, "PAIRS", 1)
    half = lists.STALE.total_seconds() / 2
    caplog.set_level(logging.INFO, logger="agent_hub")
    for _half in range(2):
        keys.hub.clock.advance(half)
        assert _pass(keys, job) == 1
    now = keys.hub.clock()
    assert keys.rows(MARK) == [(first, now)]
    times = [computed for (computed,) in keys.rows(TIMES)]
    assert sorted(times) == sorted([began + timedelta(seconds=half), now, *[began] * (len(pairs) - 2)])
    # every list is there, also the ones as old as five minutes, and the pass calls none of them unanswered
    assert _served(keys, pairs) == [format_time(computed) for computed in times]
    assert [text for _level, text in _behind(caplog) if "unanswered=0 " not in text] == []
    # the jobs stand still for five minutes: no list is answered any more, the ones of the last pass included
    keys.hub.clock.advance(lists.STALE.total_seconds())
    assert _served(keys, pairs) == [None] * len(pairs)
    # they are back: the mark begins anew, and a row from before the outage waits for its computation
    caplog.clear()
    assert _pass(keys, job) == 1
    back = keys.hub.clock()
    assert keys.rows(MARK) == [(back, back)]
    assert sorted(_served(keys, pairs), key=str) == sorted([format_time(back), *[None] * (len(pairs) - 1)], key=str)
    [(level, text)] = _behind(caplog)
    assert (level, "unanswered=1 " in text, "full=yes" in text) == (logging.WARNING, True, True)
    # a pass that takes longer than a minute says meanwhile that the job lives
    monkeypatch.setattr(lists, "PAIRS", 40)
    keys.hub.clock.advance(1)
    minute = lists.EVERY.total_seconds()
    assert job(keys.hub, sleep=lambda _seconds: keys.hub.clock.advance(minute)) == len(pairs) - 1
    assert keys.rows(MARK) == [(back, keys.hub.clock())]


def test_whether_the_row_before_was_answered_is_judged_when_the_row_is_stored(
    keys: Keys, published: MemoryPublisher
) -> None:
    """A pass begins a moment before a row is too old to be answered and stores the row a moment after: a request
    in between was answered no list, so its page waits for the frame also when the list says the same (red before:
    the row before was judged at the beginning of the pass, and no frame followed)."""
    org, user = UUID(keys.org), UUID(keys.bill.scene.writer.id)
    assert _write(keys, org, user) is True
    published.clear()
    # a row that is answered for longer than the margin of a request's own time: the same list sends nothing
    keys.hub.clock.advance((lists.STALE - lists.MARGIN).total_seconds() - 1)
    assert _write(keys, org, user) is False
    # the pass takes its time one second before the row is too old
    keys.hub.clock.advance(lists.STALE.total_seconds() - 1)
    shared = lists.shared_at(keys.hub, keys.hub.clock())
    assert _answer(keys)["computed_at"] is not None
    keys.hub.clock.advance(2)
    assert _answer(keys)["computed_at"] is None
    assert lists.write(keys.hub, org, user, shared) is True
    at = format_time(shared.now)
    assert _frames(published) == [("user", user, {"org_id": str(org), "computed_at": at})]
    assert _answer(keys)["computed_at"] == at
    # a row within that margin of being too old: a request that took its time later than the write may have read it
    # before the commit and answered no list, so the frame is sent
    published.clear()
    keys.hub.clock.advance((lists.STALE - lists.MARGIN).total_seconds() - 2)
    assert _answer(keys)["computed_at"] == at
    assert _write(keys, org, user) is True
    assert len(_frames(published)) == 1


def test_a_list_whose_computation_keeps_failing_runs_out_until_a_computation_of_it_is_stored(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sweep lives and computes everybody else, while the computation of one pair fails every time: the row of
    that pair is answered by its age alone, so the request answers no list once it is five minutes old, for as long
    as the failure lasts, and the list is back with the next row that is stored (red before: the mark of the jobs
    kept the row of the failing pair answered without end)."""
    mine = (UUID(keys.org), UUID(keys.bill.scene.writer.id))
    others = [pair for pair in _pairs(keys) if pair != mine]
    assert others
    job = _settled(keys)
    computed = _answer(keys)["computed_at"]
    assert computed is not None
    real = lists.compute

    def compute(connection: Any, org: UUID, user: UUID, shared: lists.Shared) -> Json:
        if (org, user) == mine:
            raise ValueError("no list")
        return real(connection, org, user, shared)

    monkeypatch.setattr(lists, "compute", compute)
    minute = lists.EVERY.total_seconds()

    def a_minute_later() -> Json:
        keys.hub.clock.advance(minute)
        _pass(keys, job)
        assert _computed_now(keys) == others  # the sweep lives, and the pair failed again
        return _answer(keys)

    # younger than five minutes the row is answered as it is
    for _minute in range(4):
        assert a_minute_later()["computed_at"] == computed
    # then it has run out, and it stays so while the failure lasts: for more than five minutes
    for _minute in range(7):
        found = a_minute_later()
        assert (found["computed_at"], found["models"]) == (None, [])
    # the mark of the jobs was never old, and everybody else has a list
    [(_since, alive)] = keys.rows(MARK)
    assert alive == keys.hub.clock()
    assert None not in _served(keys, others)
    # the computation succeeds again: the pair is computed first, and the list is there
    monkeypatch.setattr(lists, "compute", real)
    monkeypatch.setattr(lists, "PAIRS", 1)
    keys.hub.clock.advance(minute)
    assert _pass(keys, job) == 1
    assert _computed_now(keys) == [mine]
    found = _answer(keys)
    assert (found["computed_at"], bool(found["models"])) == (format_time(keys.hub.clock()), True)


LEAVE = "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s"
JOIN_AGAIN = (
    "UPDATE hub.org_member SET joined_seq = removed_seq + 1, removed_seq = NULL WHERE org_id = %s AND principal_id = %s"
)
"""A person leaves an organization and joins it again, as the projection of the log writes it
(`agent_hub.orgs.projection`): the row of the membership stays and gets the sequence number of the new join."""


def test_a_person_who_joins_again_is_answered_no_list_of_the_earlier_membership(keys: Keys) -> None:
    """A person leaves an organization, what the list shows changes, and the person joins again while the jobs lived
    all the time: the row of the earlier membership is answered no more, and the request answers no list until the
    pair is computed for the new membership (red before: the request answered the list from before the departure)."""
    reader = keys.bill.scene.reader
    mine = (UUID(keys.org), UUID(reader.id))
    job = _settled(keys)
    before = _answer(keys, reader)
    assert before["computed_at"] is not None
    assert before["default"]["model_access"] != "api_key"
    keys.execute(LEAVE, keys.org, reader.id)
    assert reader.browser.get(f"/v1/orgs/{keys.org}/models").status_code == 404
    # what the list of the person shows changes while the person is no member
    body = {"model_access": "api_key", "model_id": None, "locale": "en"}
    assert reader.browser.put("/v1/me/settings", json=body).status_code == 200
    # the jobs live on, for longer than a row is answered by its age, and compute nothing for the pair
    for _minute in range(6):
        keys.hub.clock.advance(lists.EVERY.total_seconds())
        _pass(keys, job)
        assert mine not in _computed_now(keys)
    keys.execute(JOIN_AGAIN, keys.org, reader.id)
    found = _answer(keys, reader)
    assert (found["computed_at"], found["models"]) == (None, [])
    # the entry of the log names the organization: the pair is computed for the new membership
    keys.hub.clock.advance(1)
    lists.on_moved(SIGNAL, {"org": keys.org})
    _pass(keys, lists.Named())
    assert mine in _computed_now(keys)
    found = _answer(keys, reader)
    assert (found["computed_at"], found["default"]["model_access"]) == (format_time(keys.hub.clock()), "api_key")
    # and the sweep takes a pair whose row is of an earlier membership first, as one without a row
    keys.execute(LEAVE, keys.org, reader.id)
    keys.execute(JOIN_AGAIN, keys.org, reader.id)
    assert _answer(keys, reader)["computed_at"] is None
    keys.hub.clock.advance(1)
    assert _pass(keys, job) == 1
    assert _computed_now(keys) == [mine]
    assert _answer(keys, reader)["computed_at"] == format_time(keys.hub.clock())


def test_a_row_computed_while_its_person_left_and_joined_again_is_not_answered(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The membership is read before the list is computed: a computation that began in the earlier membership stores
    its row for that one, so the request does not answer it to the new one (red before: it was answered)."""
    reader = keys.bill.scene.reader
    org, user = UUID(keys.org), UUID(reader.id)
    real = lists.compute

    def compute(connection: Any, org: UUID, user: UUID, shared: lists.Shared) -> Json:
        answer = real(connection, org, user, shared)
        keys.execute(LEAVE, keys.org, reader.id)
        keys.execute(JOIN_AGAIN, keys.org, reader.id)
        return answer

    monkeypatch.setattr(lists, "compute", compute)
    _write(keys, org, user)
    assert keys.rows(AT, keys.hub.clock()) == [(org, user)]
    assert _answer(keys, reader)["computed_at"] is None
    # the next computation is for the membership the pair has now
    monkeypatch.setattr(lists, "compute", real)
    keys.hub.clock.advance(1)
    assert _write(keys, org, user) is True
    assert _answer(keys, reader)["computed_at"] == format_time(keys.hub.clock())


@pytest.mark.parametrize("read", ["its pairs", "what they share"])
def test_a_sweep_whose_pass_fails_before_its_pairs_vouches_for_no_row(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    """Every pass of the sweep fails at a read its pairs depend on, for longer than five minutes: it renews no mark,
    so every row runs out by its own age and the request answers no list, and the first pass that succeeds brings
    the lists back (red before: the pass renewed the mark before those reads, and every row stayed answered)."""
    pairs = _pairs(keys)
    job = _settled(keys)
    computed = _answer(keys)["computed_at"]
    assert computed is not None
    mark = keys.rows(MARK)
    due, shared = lists.Pass._due, lists.shared_at

    def fails(*_arguments: Any, **_named: Any) -> Any:
        raise ValueError("no read")

    if read == "its pairs":
        monkeypatch.setattr(lists.Pass, "_due", fails)
    else:
        monkeypatch.setattr(lists, "shared_at", fails)
    minute = lists.EVERY.total_seconds()
    for passed in range(1, 12):
        keys.hub.clock.advance(minute)
        with pytest.raises(ValueError, match="no read"):
            _pass(keys, job)
        found = _answer(keys)
        if passed < 5:  # younger than five minutes a row is answered by its age
            assert found["computed_at"] == computed
        else:
            assert (found["computed_at"], found["models"]) == (None, [])
    assert keys.rows(MARK) == mark
    assert _served(keys, pairs) == [None] * len(pairs)
    # a pass succeeds: the mark begins anew with it, and every list is there
    monkeypatch.setattr(lists.Pass, "_due", due)
    monkeypatch.setattr(lists, "shared_at", shared)
    keys.hub.clock.advance(minute)
    assert _pass(keys, job) == len(pairs)
    now = keys.hub.clock()
    assert keys.rows(MARK) == [(now, now)]
    assert _served(keys, pairs) == [format_time(now)] * len(pairs)
    assert _answer(keys)["computed_at"] == format_time(now)


FAILED_AT = "SELECT failed_at FROM hub.org_model_list WHERE org_id = %s AND user_id = %s"
JOINED = "SELECT joined_seq FROM hub.org_member WHERE org_id = %s AND principal_id = %s"


def test_a_failure_whose_own_write_fails_keeps_the_mark_as_it_was(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The computation of a pair fails and the row cannot be told so: the failure stays owed, and the sweep renews no
    mark before it is stored, so the row runs out by its age all the same."""
    mine = (UUID(keys.org), UUID(keys.bill.scene.writer.id))
    job = _settled(keys)
    real, stored = lists.compute, lists.FAILED

    def compute(connection: Any, org: UUID, user: UUID, shared: lists.Shared) -> Json:
        if (org, user) == mine:
            raise ValueError("no list")
        return real(connection, org, user, shared)

    monkeypatch.setattr(lists, "compute", compute)
    monkeypatch.setattr(lists, "FAILED", "UPDATE hub.no_such_table SET failed_at = %(now)s")
    minute = lists.EVERY.total_seconds()
    keys.hub.clock.advance(minute)
    _pass(keys, job)
    failed = keys.hub.clock()
    mark = keys.rows(MARK)
    assert [alive for _since, alive in mark] == [failed]
    assert keys.rows(FAILED_AT, *mine) == [(None,)]
    # every further pass stores what is owed first, fails with it and leaves the mark as it was
    for _minute in range(5):
        keys.hub.clock.advance(minute)
        with pytest.raises(psycopg.Error):
            _pass(keys, job)
        assert keys.rows(MARK) == mark
    assert _answer(keys)["computed_at"] is None
    # the write works again: what was owed is stored first, and only then the mark is renewed
    monkeypatch.setattr(lists, "FAILED", stored)
    lists.OWED.mark(keys.hub)
    assert keys.rows(FAILED_AT, *mine) == [(failed,)]
    keys.hub.clock.advance(minute)
    _pass(keys, job)
    assert keys.rows(FAILED_AT, *mine) == [(keys.hub.clock(),)]  # the pair failed again, at the time of this pass
    assert [alive for _since, alive in keys.rows(MARK)] == [keys.hub.clock()]
    assert _answer(keys)["computed_at"] is None


def test_a_late_row_of_an_earlier_membership_never_replaces_one_of_the_current(keys: Keys) -> None:
    """A computation for an earlier membership that stores later, and with a later time, gives way (`KEEP`)."""
    reader = keys.bill.scene.reader
    org, user = UUID(keys.org), UUID(reader.id)
    [(earlier,)] = keys.rows(JOINED, org, user)
    assert _write(keys, org, user) is True
    keys.execute(LEAVE, keys.org, reader.id)
    keys.execute(JOIN_AGAIN, keys.org, reader.id)
    keys.hub.clock.advance(1)
    assert _write(keys, org, user) is True
    current = keys.hub.clock()
    late = lists.shared_at(keys.hub, current + timedelta(seconds=10))
    with keys.hub.pool.connection() as connection, connection.transaction():
        answer = lists.compute(connection, org, user, late)
        assert lists.keep(connection, org, user, answer, late.now, joined=earlier) is None
    assert keys.rows(AT, current) == [(org, user)]
    assert _answer(keys, reader)["computed_at"] == format_time(current)


def test_a_row_without_a_membership_is_not_answered_and_is_computed_first(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row from before the column names no membership: the request does not answer it, and the sweep takes its pair
    before every other one, as a pair without a row."""
    mine = (UUID(keys.org), UUID(keys.bill.scene.writer.id))
    job = _settled(keys)
    keys.execute("UPDATE hub.org_model_list SET joined_seq = NULL WHERE org_id = %s AND user_id = %s", *mine)
    assert _answer(keys)["computed_at"] is None
    monkeypatch.setattr(lists, "PAIRS", 1)
    keys.hub.clock.advance(1)
    assert _pass(keys, job) == 1
    assert _computed_now(keys) == [mine]
    assert _answer(keys)["computed_at"] == format_time(keys.hub.clock())


def test_a_frame_that_fails_after_the_commit_is_no_failed_computation(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The row is stored when its frame is sent: a frame that fails is logged, and the row stands (red before: the
    pair counted as failed, and its row was answered by its age alone)."""

    def announce(*_arguments: Any, **_named: Any) -> None:
        raise ValueError("no stream")

    monkeypatch.setattr(lists, "announce", announce)
    pairs = _pairs(keys)
    job = lists.Pass()
    assert _pass(keys, job) == len(pairs)
    assert job.failed == {}
    assert keys.rows("SELECT count(*) FROM hub.org_model_list WHERE failed_at IS NOT NULL") == [(0,)]
    assert len([record for record in caplog.records if "models.lists_unannounced" in record.message]) == len(pairs)
    assert _answer(keys)["computed_at"] == format_time(keys.hub.clock())


ROW = "SELECT computed_at, failed_at FROM hub.org_model_list WHERE org_id = %s AND user_id = %s"


def _fail(keys: Keys, org: UUID, user: UUID, at: datetime) -> None:
    """Store that a computation of the pair that began at `at` failed, as a job does."""
    lists.OWED.add(org, user, at)
    lists.OWED.mark(keys.hub)


def test_a_failure_of_a_later_attempt_stays_on_the_row_whichever_of_the_two_commits_first(keys: Keys) -> None:
    """Success and failure are ordered by the time their attempt began. A computation that began before a failure
    and is stored after it leaves the failure on the row (red before: it cleared the failure, and the row stood by
    the mark of the jobs again); stored before it, the failure is set afterwards; and a computation that began after
    the failure clears it."""
    org, user = UUID(keys.org), UUID(keys.bill.scene.writer.id)
    assert _write(keys, org, user) is True
    lists._alive(keys.hub, keys.hub.clock())
    # the failure of the later attempt is committed first, the success of the earlier one after it
    keys.hub.clock.advance(60)
    earlier = lists.shared_at(keys.hub, keys.hub.clock())
    keys.hub.clock.advance(10)
    later = keys.hub.clock()
    _fail(keys, org, user, later)
    lists.write(keys.hub, org, user, earlier)
    assert keys.rows(ROW, org, user) == [(earlier.now, later)]
    # the jobs live on: the row is answered by its age alone and runs out
    keys.hub.clock.advance(200)
    lists._alive(keys.hub, keys.hub.clock())
    assert _answer(keys)["computed_at"] == format_time(earlier.now)
    keys.hub.clock.advance(110)
    lists._alive(keys.hub, keys.hub.clock())
    assert _answer(keys)["computed_at"] is None
    # the other order of commit: the success first, which began after the old failure and clears it, then the
    # failure of an attempt that began after that success
    earlier = lists.shared_at(keys.hub, keys.hub.clock())
    keys.hub.clock.advance(10)
    later = keys.hub.clock()
    lists.write(keys.hub, org, user, earlier)
    assert keys.rows(ROW, org, user) == [(earlier.now, None)]
    _fail(keys, org, user, later)
    assert keys.rows(ROW, org, user) == [(earlier.now, later)]
    # a failure of an attempt that began before the row's computation changes nothing
    keys.hub.clock.advance(1)
    _write(keys, org, user)
    now = keys.hub.clock()
    _fail(keys, org, user, later)
    assert keys.rows(ROW, org, user) == [(now, None)]
    assert _answer(keys)["computed_at"] == format_time(now)


def test_a_failure_of_a_pair_without_a_row_is_kept_until_a_later_attempt_is_stored(keys: Keys) -> None:
    """A pair without a row whose computation fails gets a row that carries the failure alone, which holds no list
    and is answered to nobody; a computation that began before the failure and is stored after it leaves the failure
    there (red before: nothing kept the failure, and the earlier computation stood by the mark)."""
    org, user = UUID(keys.org), UUID(keys.bill.scene.writer.id)
    earlier = lists.shared_at(keys.hub, keys.hub.clock())
    keys.hub.clock.advance(10)
    later = keys.hub.clock()
    _fail(keys, org, user, later)
    assert keys.rows(ROW, org, user) == [(None, later)]
    assert keys.rows(STORED) == []
    found = _answer(keys)
    assert (found["computed_at"], found["models"]) == (None, [])
    lists.write(keys.hub, org, user, earlier)
    assert keys.rows(ROW, org, user) == [(earlier.now, later)]
    # the attempt that begins after the failure clears it
    keys.hub.clock.advance(1)
    _write(keys, org, user)
    assert keys.rows(ROW, org, user) == [(keys.hub.clock(), None)]


def test_a_missing_row_is_computed_whatever_the_number_of_pairs_that_keep_failing(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More pairs keep failing than a pass holds, and the hub starts anew: the pair without a list has its share of
    the first pass, and the retries take their turns in the other share (red before: the failed pairs filled every
    pass, and the missing list was never computed)."""
    pairs = _pairs(keys)
    assert len(pairs) >= 4
    failing, missing = pairs[:-1], pairs[-1]
    monkeypatch.setattr(lists, "PAIRS", len(failing))
    assert _pass(keys) == len(failing)
    assert [(org, user) for org, user in keys.rows(STORED)] == failing
    for org, user in failing:
        _fail(keys, org, user, keys.hub.clock())
    real = lists.compute

    def compute(connection: Any, org: UUID, user: UUID, shared: lists.Shared) -> Json:
        if (org, user) in failing:
            raise ValueError("no list")
        return real(connection, org, user, shared)

    monkeypatch.setattr(lists, "compute", compute)
    monkeypatch.setattr(lists, "PAIRS", 2)
    job = lists.Pass()  # a start of the hub: it knows of no failure
    minute = lists.EVERY.total_seconds()
    keys.hub.clock.advance(minute)
    assert _pass(keys, job) == 1
    assert _computed_now(keys) == [missing]
    assert list(job.failed) == failing[:1]
    # no list is missing any more: the row that stands is due by its age and has its turn, and the retries go on in
    # theirs, the pair whose failure is the oldest first
    keys.hub.clock.advance(minute)
    assert _pass(keys, job) == 1
    assert _computed_now(keys) == [missing]
    assert list(job.failed) == failing[1:2]


def test_a_row_that_stands_is_computed_in_its_turn_whatever_the_number_of_pairs_that_keep_failing(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As many pairs keep failing as a pass holds, and each is due for its retry again in every pass, for longer than
    a row is answered by its age: the rows that stand and are due - first because every row is asked for, then by
    their age - have their share of the passes, and so has the pair without a list, while the retries go on. The
    request answers the pair whose row stands a list that is never older than two passes (red before: the retries
    filled every pass, the row was never computed again, and the mark kept it answered as it was)."""
    org = UUID(keys.org)
    stands, missing = (org, UUID(keys.bill.scene.writer.id)), (org, UUID(keys.bill.scene.reader.id))
    member = "UPDATE hub.org_member SET removed_seq = %s WHERE org_id = %s AND principal_id = %s"
    keys.execute(member, 1_000_000, *missing)
    _settled(keys)
    keys.execute(member, None, *missing)
    failing = [pair for pair in _pairs(keys) if pair not in (stands, missing)]
    assert len(failing) >= 2
    for pair in failing:
        _fail(keys, *pair, keys.hub.clock())
    real = lists.compute

    def compute(connection: Any, org: UUID, user: UUID, shared: lists.Shared) -> Json:
        if (org, user) in failing:
            raise ValueError("no list")
        return real(connection, org, user, shared)

    monkeypatch.setattr(lists, "compute", compute)
    monkeypatch.setattr(lists, "PAIRS", len(failing))  # the retries alone fill a pass
    job = lists.Pass()  # a start of the hub: every row is asked for
    retried: set[Pair] = set()
    passes = 2 + int(lists.STALE / lists.EVERY) * 2
    for passed in range(1, passes + 1):
        keys.hub.clock.advance(lists.EVERY.total_seconds())
        _pass(keys, job)
        now = keys.hub.clock()
        again = {pair for pair in failing if job.failed.get(pair) == now}
        assert again, passed  # the retries go on in every pass
        retried |= again
        if passed < 2:
            continue
        # from the second pass on neither row is older than two passes, and the request answers the one that stands
        for pair in (stands, missing):
            [(computed, failed)] = keys.rows(ROW, *pair)
            assert (now - computed <= 2 * lists.EVERY, failed) == (True, None), (passed, pair)
        [(computed, _failed)] = keys.rows(ROW, *stands)
        found = _answer(keys)
        assert (found["computed_at"], bool(found["models"])) == (format_time(computed), True), passed
    assert retried == set(failing)
    assert keys.rows("SELECT count(*) FROM hub.org_model_list WHERE failed_at IS NOT NULL") == [(len(failing),)]


def test_a_time_the_sweep_stores_before_the_one_the_named_job_waits_for_wakes_the_named_job(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-105: the sweep stores a row with a used-up quota that is released in 30 seconds while the named job
    waits for its period. The sweep wakes it, and its pass waits for that time (red before: the release came with
    the next pass of either job, up to 60 s late). A time that is not earlier wakes nobody."""
    woken: list[str] = []
    asked: list[tuple[str, float]] = []

    def wake(name: str) -> bool:
        woken.append(name)
        return True

    monkeypatch.setattr(lists, "wake", wake)
    monkeypatch.setattr(lists, "next_pass", lambda name, seconds: asked.append((name, seconds)))
    writer = keys.bill.scene.writer
    sweep = _settled(keys)
    named = lists.Named()
    keys.hub.clock.advance(lists.EVERY.total_seconds())
    assert _pass(keys, named) == 0
    # no row names a time within its period: the named job waits for that, and what it knows is far away or nothing
    assert asked == []
    far = lists.NEAREST.at()
    assert far is None or far > keys.hub.clock() + lists.EVERY
    woken.clear()  # the first row of a hub that names a time woke the job as well
    soon = keys.hub.clock() + timedelta(seconds=30)
    _record(keys, writer.id, "claude_subscription")
    _quota(keys, writer.id, "five_hour", 100, soon)
    listnames.ASKED.take(), listnames.ASKED.take_everyone()  # written past every signal: the sweep alone finds it
    assert _pass(keys, sweep) == len(_pairs(keys))
    due = "SELECT DISTINCT due_at FROM hub.org_model_list WHERE user_id = %s"
    assert keys.rows(due, writer.id) == [(soon,)]
    assert woken == [lists.NAMED_NAME]
    # the woken pass finds nothing to compute and waits for that time
    assert _pass(keys, named) == 0
    assert asked == [(lists.NAMED_NAME, 30.0)]
    assert lists.NEAREST.at() == soon
    # every row is computed again and names the same time: the named job waits for it already
    lists.on_moved(SIGNAL, {"platform": 7})
    keys.hub.clock.advance(1)
    assert _pass(keys, sweep) == len(_pairs(keys))
    assert woken == [lists.NAMED_NAME]
    # once no time is known any more the first one the sweep stores wakes the job again, and so does each earlier
    # one after it, down to the earliest
    lists.NEAREST.forget()
    lists.on_moved(SIGNAL, {"platform": 7})
    keys.hub.clock.advance(1)
    assert _pass(keys, sweep) == len(_pairs(keys))
    assert len(woken) > 1
    assert set(woken) == {lists.NAMED_NAME}
    assert lists.NEAREST.at() == soon


def test_the_wait_for_a_time_a_row_names_is_what_is_left_of_it_when_the_pass_ends(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loop of the job waits from the end of a pass: the pass asks for what is left of the time then, not for
    what was left when it began (red before: the release came later by the time the pass took)."""
    asked: list[tuple[str, float]] = []
    monkeypatch.setattr(lists, "next_pass", lambda name, seconds: asked.append((name, seconds)))
    writer = keys.bill.scene.writer
    _settled(keys)
    job = lists.Named()
    mine = [pair for pair in _pairs(keys) if pair[1] == UUID(writer.id)]
    took = 0.5 * len(mine)  # each pair of the pass takes half a second
    assert 0 < took < lists.FOLLOW_SECONDS - 2
    keys.hub.clock.advance(1)
    soon = keys.hub.clock() + timedelta(seconds=took + 2)
    _record(keys, writer.id, "claude_subscription")
    _quota(keys, writer.id, "five_hour", 100, soon)
    lists.on_moved(SIGNAL, {"owner": writer.id})
    assert job(keys.hub, sleep=lambda _seconds: keys.hub.clock.advance(0.5)) == len(mine)
    assert keys.rows("SELECT DISTINCT due_at FROM hub.org_model_list WHERE user_id = %s", writer.id) == [(soon,)]
    assert asked == [(lists.NAMED_NAME, 2.0)]
    assert lists.NEAREST.at() == soon
    # the pass that follows the margin of a kept change is counted from the row's time as well; the time the rows
    # named has passed by then, so the pass computes each of them once, for that time and for the name alike
    asked.clear()
    resets = "UPDATE hub.quota_snapshot SET resets_at = %s WHERE owner_id = %s"
    keys.execute(resets, keys.hub.clock() + timedelta(hours=1), writer.id)
    lists.on_moved(SIGNAL, {"owner": writer.id})
    keys.hub.clock.advance(3)
    assert job(keys.hub, sleep=lambda _seconds: keys.hub.clock.advance(0.5)) == len(mine)
    assert asked == [(lists.NAMED_NAME, lists.FOLLOW_SECONDS - took)]
    # a time that comes while the pass runs is computed by that pass, after the pair in work: the first row names a
    # release a quarter of a second ahead, the pause after it goes past that, and the row is computed again at once
    asked.clear()
    passed = keys.hub.clock() + timedelta(seconds=1.25)
    keys.execute(resets, passed, writer.id)
    lists.on_moved(SIGNAL, {"owner": writer.id})
    keys.hub.clock.advance(1)
    assert job(keys.hub, sleep=lambda _seconds: keys.hub.clock.advance(0.5)) == len(mine) + 1
    assert (passed,) not in keys.rows("SELECT DISTINCT due_at FROM hub.org_model_list WHERE user_id = %s", writer.id)
    assert asked == [(lists.NAMED_NAME, lists.FOLLOW_SECONDS - took)]


def test_names_that_arrive_while_a_batch_is_in_flight_wait_as_the_next_batch(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unrelated name arrives during every full pass: the batch in flight keeps its names and the time they were
    taken at, so each of its rows is computed once and the pass after the last one finds no more of it (red before:
    the new name gave the kept names a new time, every finished row was due again, and the names never ended)."""
    mine = _concerned(keys, keys.org)
    assert len(mine) > 1
    _settled(keys)
    job = lists.Named()
    asked: list[tuple[str, float]] = []
    monkeypatch.setattr(lists, "next_pass", lambda name, seconds: asked.append((name, seconds)))
    monkeypatch.setattr(lists, "PAIRS", 1)
    computed: list[Pair] = []
    real = lists.compute

    def compute(connection: Any, org: UUID, user: UUID, shared: lists.Shared) -> Json:
        computed.append((org, user))
        return real(connection, org, user, shared)

    monkeypatch.setattr(lists, "compute", compute)
    lists.on_moved(SIGNAL, {"org": keys.org})
    began = keys.hub.clock()
    strangers: set[UUID] = set()
    for _pair in mine:
        assert _pass(keys, job) == 1
        stranger = UUID(str(new_id()))
        strangers.add(stranger)
        listnames.named(users=[stranger])
        keys.hub.clock.advance(1)
    assert sorted(computed) == mine
    assert (job.names, job.asked) == (Names(orgs={UUID(keys.org)}), began)
    # what arrived meanwhile was a batch of its own each time, and each was through with the pass that took it
    assert job.waiting == Names()
    assert asked == [(lists.NAMED_NAME, 0.0)] * len(mine)
    # the pass that finds no more of any batch ends them all
    assert _pass(keys, job) == 0
    assert sorted(computed) == mine
    assert (job.batches, job.names, job.asked) == ([], Names(), None)
    assert asked[: len(mine)] == [(lists.NAMED_NAME, 0.0)] * len(mine)


def _strange_org(keys: Keys) -> UUID:
    """An organization of the person who is no member of the scene's organization."""
    orgs = (
        "SELECT org_id FROM hub.org_member WHERE principal_id = %s AND kind = 'user' AND removed_seq IS NULL"
        " ORDER BY org_id LIMIT 1"
    )
    [(org,)] = keys.rows(orgs, keys.bill.scene.stranger.id)
    found: UUID = org
    return found


def test_what_waits_behind_the_oldest_batch_stays_bounded(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Names that keep arriving behind a batch in flight are kept up to the bound of the names nobody took; beyond it
    every row stands for them, which the sweep computes."""
    mine = _concerned(keys, keys.org)
    other = _strange_org(keys)
    assert len(mine) > 1
    assert _concerned(keys, other)
    _settled(keys)
    job = lists.Named()
    monkeypatch.setattr(lists, "next_pass", lambda _name, _seconds: None)
    monkeypatch.setattr(lists, "PAIRS", 1)
    monkeypatch.setattr(listnames, "MOST_KEPT", 2)
    lists.on_moved(SIGNAL, {"org": keys.org})
    assert _pass(keys, job) == 1
    lists.on_moved(SIGNAL, {"org": str(other)})
    assert _pass(keys, job) == 1
    assert job.waiting == Names(orgs={other})
    assert listnames.ASKED.take_everyone() is False
    listnames.named(users={UUID(str(new_id())), UUID(str(new_id()))})
    _pass(keys, job)
    assert (job.names, job.waiting) == (Names(orgs={UUID(keys.org)}), Names())
    assert listnames.ASKED.take_everyone() is True


def test_an_organization_named_while_a_batch_is_in_flight_is_computed_after_the_pair_in_work(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-105: a pass works on the rows of one organization when another one is named, whose member waits for
    the list. The round ends after the pair in work, and the next round of the same pass computes a row of that
    member next and goes on with the batch in flight, each of whose rows is computed once (red before: the new name
    waited until the batch in flight was through, each of its full passes 40 pauses long)."""
    mine = _concerned(keys, keys.org)
    other = _strange_org(keys)
    theirs = _concerned(keys, other)
    assert len(mine) > 2
    assert theirs
    assert set(theirs).isdisjoint(mine)
    _settled(keys)
    job = lists.Named()
    asked: list[tuple[str, float]] = []
    monkeypatch.setattr(lists, "next_pass", lambda name, seconds: asked.append((name, seconds)))
    computed = _computing(monkeypatch)

    def pause(_seconds: float) -> None:
        if len(computed) == 1:  # the other organization is named while the first pair of the pass pauses
            lists.on_moved(SIGNAL, {"org": str(other)})

    lists.on_moved(SIGNAL, {"org": keys.org})
    assert job(keys.hub, sleep=pause) == len(mine) + len(theirs)
    assert computed[0] == mine[0]
    assert computed[1] in theirs  # the member who waits is next, whatever is left of the batch in flight
    assert sorted(computed) == sorted(mine + theirs)
    assert job.batches == []
    # everything is through: the pass asks only for the one that follows the margin of a kept change
    assert asked == [(lists.NAMED_NAME, lists.FOLLOW_SECONDS)]


def _computing(monkeypatch: pytest.MonkeyPatch) -> list[Pair]:
    """The pairs the jobs compute from now on, in their order."""
    computed: list[Pair] = []
    real = lists.compute

    def compute(connection: Any, org: UUID, user: UUID, shared: lists.Shared) -> Json:
        computed.append((org, user))
        return real(connection, org, user, shared)

    monkeypatch.setattr(lists, "compute", compute)
    return computed


class _Loop:
    """The loop of the named job as the runner keeps it, on the hub clock of the test: a wake begins a pass at the
    next turn, and so does the time the last pass asked for (`next_pass`)."""

    def __init__(self, keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
        self.keys, self.job = keys, lists.Named()
        self.woken = False
        self.at: datetime | None = None
        self.passes: list[tuple[datetime, int]] = []
        """The hub clock and the rows stored of every pass so far."""
        monkeypatch.setattr(lists, "wake", self.wake)
        monkeypatch.setattr(lists, "next_pass", self.next_pass)

    def wake(self, name: str) -> bool:
        assert name == lists.NAMED_NAME
        self.woken = True
        return True

    def next_pass(self, name: str, seconds: float) -> None:
        if name == lists.NAMED_NAME:
            self.at = self.keys.hub.clock() + timedelta(seconds=seconds)

    def turn(self) -> None:
        """Begin the pass that is due at the hub clock, if one is."""
        now = self.keys.hub.clock()
        if self.woken or (self.at is not None and self.at <= now):
            self.woken, self.at = False, None
            self.passes.append((now, _pass(self.keys, self.job)))


def test_a_second_near_time_of_the_same_pass_of_the_sweep_reaches_the_named_job_as_well(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-105, two times in one pass of the sweep: its first row names a release 0.3 s ahead, the named job is
    woken, computes the row at that time and then waits for the pass that follows the margin, 5.5 s later. A later
    row of the same pass of the sweep names a release in 3 s: the named job is woken again and waits for that time
    (red before: the sweep remembered the first time for the whole pass and woke nobody for a later one, so the
    second release came with the pass after the margin, seconds late)."""
    sweep = _settled(keys)
    loop = _Loop(keys, monkeypatch)
    loop.woken = True
    loop.turn()  # no row names a time: the named job waits for its period
    assert (loop.passes, loop.at) == ([(keys.hub.clock(), 0)], None)
    pairs = _pairs(keys)
    first = pairs[0][1]
    second = next(user for _org, user in reversed(pairs) if user != first)
    began = keys.hub.clock()
    near, later = began + timedelta(seconds=0.3), began + timedelta(seconds=3)
    for user, resets in ((first, near), (second, later)):
        _record(keys, str(user), "claude_subscription")
        _quota(keys, str(user), "five_hour", 100, resets)
    listnames.ASKED.take(), listnames.ASKED.take_everyone()  # written past every signal: the sweep alone finds it
    lists.on_moved(SIGNAL, {"platform": 7})
    pauses: list[float] = []

    def pause(seconds: float) -> None:
        """The first pause goes past the first release; the loop of the named job has its turn in every pause."""
        pauses.append(seconds)
        keys.hub.clock.advance(0.5 if len(pauses) == 1 else seconds)
        loop.turn()

    assert len(pairs) * lists.PAUSE_SECONDS < 2
    assert sweep(keys.hub, sleep=pause) == len(pairs)
    # the first release was computed when it came, in the first pause of the sweep
    assert loop.passes[1] == (began + timedelta(seconds=0.5), 1)
    assert keys.hub.clock() < later
    due = "SELECT DISTINCT due_at FROM hub.org_model_list WHERE user_id = %s"
    assert keys.rows(due, second) == [(later,)]
    # and the named job waits for the second one, not for the pass after the margin
    assert loop.at == later
    keys.hub.clock.advance((later - keys.hub.clock()).total_seconds())
    loop.turn()
    assert loop.passes[-1][0] == later
    assert loop.passes[-1][1] > 0
    assert keys.rows(due, second) != [(later,)]


def test_a_time_that_comes_while_the_named_job_pauses_reaches_the_member_who_waits_at_that_time(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, published: MemoryPublisher
) -> None:
    """KONZEPT E-105, the delivery: the named job works on the rows of one organization. During its first pause the
    sweep stores the row of a person of another organization, whose quota is released 0.07 s later, and wakes the
    job. The running pass does not pause past that time: it computes that row when the time has come, before what is
    left of its batch, and the person's pages get the frame of that moment (red before: the wake named nothing, so
    the pass went through the pause of every pair it had, 2 s in a pass of 40, and the release followed after it)."""
    stranger = keys.bill.scene.stranger
    mine = _concerned(keys, keys.org)
    his = [pair for pair in _pairs(keys) if pair[1] == UUID(stranger.id)]
    assert len(mine) > 2
    assert his
    assert set(his).isdisjoint(mine)
    sweep = _settled(keys)
    job = lists.Named()
    woken: list[str] = []
    monkeypatch.setattr(lists, "wake", _waker(woken))
    monkeypatch.setattr(lists, "next_pass", lambda _name, _seconds: None)
    computed = _computing(monkeypatch)
    began = keys.hub.clock()
    soon = began + timedelta(seconds=0.07)
    old = "UPDATE hub.org_model_list SET computed_at = computed_at - interval '2 minutes' WHERE user_id = %s"

    def pause(seconds: float) -> None:
        if len(computed) == 1:
            # past every signal the person's quota is used up until `soon`; the sweep finds the old rows and stores it
            _record(keys, stranger.id, "claude_subscription")
            _quota(keys, stranger.id, "five_hour", 100, soon)
            keys.execute(old, stranger.id)
            assert _pass(keys, sweep) == len(his)
            assert woken == [lists.NAMED_NAME]
        keys.hub.clock.advance(seconds)

    lists.on_moved(SIGNAL, {"org": keys.org})
    published.clear()
    assert job(keys.hub, sleep=pause) == len(mine) + len(his)
    # the first pair of the batch, the sweep's computation in its pause, the second pair: then the time has come,
    # 0.02 s into a pause of 0.05 s, and the release is computed next, before what is left of the batch
    count = len(his)
    assert computed[0] == mine[0]
    assert sorted(computed[1 : 1 + count]) == his
    assert computed[1 + count] == mine[1]
    assert computed[2 + count] in his
    assert sorted(computed[2 + count :]) == sorted(his + mine[2:])
    at = "SELECT DISTINCT computed_at FROM hub.org_model_list WHERE user_id = %s"
    assert keys.rows(at, stranger.id) == [(soon,)]
    frames = [data for _kind, user, data in _frames(published) if user == UUID(stranger.id)]
    assert sorted(data["org_id"] for data in frames if data["computed_at"] == format_time(soon)) == sorted(
        str(org) for org, _user in his
    )


def test_an_organization_named_while_many_batches_are_in_flight_is_computed_next(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, published: MemoryPublisher
) -> None:
    """KONZEPT E-105, many names in flight: four sets of names were taken one after another, each with rows still
    due - three people and then their organization - when another organization is named whose one member changed
    something and waits for the list. Its row is older than none of the others, and the pass takes few pairs. The
    next pass computes that row first and the member's pages get the frame (red before: at four batches the new name
    joined the youngest one, whose older rows filled the pairs of the pass, and the member waited for a later
    pass)."""
    stranger = keys.bill.scene.stranger
    mine = _concerned(keys, keys.org)
    other = _strange_org(keys)
    theirs = _concerned(keys, other)
    target = (other, UUID(stranger.id))
    people = sorted({user for _org, user in mine}, key=str)[:3]
    assert len(people) == 3
    assert target in theirs
    assert set(theirs).isdisjoint(mine)
    _settled(keys)
    # the rows of the batch in flight are the oldest, the member's row the oldest of its organization's names
    age = "UPDATE hub.org_model_list SET computed_at = computed_at - %s::interval WHERE org_id = %s AND user_id = %s"
    for org, user in mine:
        keys.execute(age, "2 seconds", org, user)
    keys.execute(age, "1 second", *target)
    job = lists.Named()
    monkeypatch.setattr(lists, "next_pass", lambda _name, _seconds: None)
    monkeypatch.setattr(lists, "PAIRS", 2)
    for person in people:
        listnames.named(users=[person])
        assert job._due(keys.hub, keys.hub.clock())  # taken as a batch of its own, and rows of it are due
    lists.on_moved(SIGNAL, {"org": keys.org})
    assert job._due(keys.hub, keys.hub.clock())
    assert len(job.batches) == 4
    keys.hub.clock.advance(1)
    # the member's change, and the entry of the organization's log that names it
    _record(keys, stranger.id, "claude_subscription")
    _quota(keys, stranger.id, "five_hour", 100, keys.hub.clock() + timedelta(hours=1))
    lists.on_moved(SIGNAL, {"org": str(other)})
    computed = _computing(monkeypatch)
    published.clear()
    now = format_time(keys.hub.clock())
    assert _pass(keys, job) == 2
    assert computed[0] == target
    assert computed[1] == mine[0]
    assert ("user", UUID(stranger.id), {"org_id": str(other), "computed_at": now}) in _frames(published)
    # and every row that was named is computed, none of them twice
    while _pass(keys, job):
        assert len(computed) == len(set(computed))
    assert set(mine + theirs) <= set(computed)
    assert job.batches == []


def test_a_steady_stream_of_names_does_not_hold_up_the_oldest_batch(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another organization is named again in every pause of the job, so every round ends after one pair and has
    rows of a newer batch in front. One of every `OLDEST_EVERY` pairs is of the oldest batch all the same, and each
    of its rows is computed once (red before: what was named last always came first, and the rows of the batch in
    flight waited for as long as the names kept arriving)."""
    mine = _concerned(keys, keys.org)
    other = _strange_org(keys)
    theirs = _concerned(keys, other)
    assert len(mine) > 2
    assert theirs
    assert set(theirs).isdisjoint(mine)
    _settled(keys)
    job = lists.Named()
    monkeypatch.setattr(lists, "next_pass", lambda _name, _seconds: None)
    computed = _computing(monkeypatch)
    most = lists.OLDEST_EVERY * len(mine)

    def pause(seconds: float) -> None:
        keys.hub.clock.advance(seconds)
        if len(computed) < most:
            lists.on_moved(SIGNAL, {"org": str(other)})

    lists.on_moved(SIGNAL, {"org": keys.org})
    while len(computed) < most:
        assert job(keys.hub, sleep=pause) > 0
    # the first pair is of the batch in flight, which was alone then, and after it every fourth one
    every = lists.OLDEST_EVERY
    places = [place for place, pair in enumerate(computed) if pair in mine]
    assert places == [0, *range(every - 1, every * (len(mine) - 1), every)]
    # the stream ends: what is left is computed, every batch ends, and no row of the oldest one was computed twice
    while _pass(keys, job):
        pass
    assert [pair for pair in computed if pair in mine] == mine
    assert job.batches == []


def test_a_near_time_the_sweep_stores_wakes_the_named_job_at_the_commit_of_its_row(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-105: the sweep computes every row, with its pause after each, and one of them newly names a quota
    that is released in half a second while the named job waits for its period. That job is woken when the row is
    committed, before the pause of the row and the pairs that follow (red before: it was woken at the end of the
    pass, after the pauses of all its pairs, which are 2 s in a pass of 40 pairs)."""
    woken: list[datetime] = []
    stored: list[tuple[datetime, datetime | None]] = []
    real = lists.put

    def wake(name: str) -> bool:
        assert name == lists.NAMED_NAME
        woken.append(keys.hub.clock())
        return True

    def put(context: Any, org: UUID, user: UUID, shared: lists.Shared) -> lists.Stored | None:
        kept = real(context, org, user, shared)
        stored.append((keys.hub.clock(), None if kept is None else kept.due))
        return kept

    writer = keys.bill.scene.writer
    sweep = _settled(keys)
    assert _pass(keys, lists.Named()) == 0  # the named job waits for its period: no row names a time within it
    monkeypatch.setattr(lists, "wake", wake)
    monkeypatch.setattr(lists, "put", put)
    soon = keys.hub.clock() + timedelta(seconds=0.5)
    _record(keys, writer.id, "claude_subscription")
    _quota(keys, writer.id, "five_hour", 100, soon)
    listnames.ASKED.take(), listnames.ASKED.take_everyone()  # written past every signal: the sweep alone finds it
    lists.on_moved(SIGNAL, {"platform": 7})
    pairs = len(_pairs(keys))
    assert pairs > 1
    assert sweep(keys.hub, sleep=keys.hub.clock.advance) == pairs
    [committed, *_same] = [at for at, due in stored if due == soon]
    assert woken == [committed]
    # the pass went on after it, with the pause of that row and of every pair that followed
    assert keys.hub.clock() > committed


def test_a_nearer_time_stored_for_a_pair_the_running_pass_stored_is_computed_by_that_pass(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The named job stored the row of a pair in its running pass, and during its pause the row of that pair is
    stored anew with a time that comes 0.07 s later, as the sweep stores it. The pass judges the pair by the time its
    stored row names now: it computes the pair again when that time has come, before what is left of its batch (red
    before: the pass judged it by the time of the row it had stored itself and left the pair to the next pass)."""
    mine = _concerned(keys, keys.org)
    assert len(mine) > 2
    _settled(keys)
    job = lists.Named()
    monkeypatch.setattr(lists, "next_pass", lambda _name, _seconds: None)
    computed = _computing(monkeypatch)
    soon = keys.hub.clock() + timedelta(seconds=0.07)
    nearer = "UPDATE hub.org_model_list SET due_at = %s WHERE org_id = %s AND user_id = %s"

    def pause(seconds: float) -> None:
        if len(computed) == 1:
            keys.execute(nearer, soon, *mine[0])
            lists.NEAREST.note(soon)  # what the sweep does at the commit of such a row, with its wake
        keys.hub.clock.advance(seconds)

    lists.on_moved(SIGNAL, {"org": keys.org})
    assert job(keys.hub, sleep=pause) == len(mine) + 1
    # the first pair, the second one, then the time has come: the first pair again, and what is left of the batch
    assert computed[:3] == [mine[0], mine[1], mine[0]]
    assert sorted(computed[3:]) == mine[2:]
    at = "SELECT computed_at FROM hub.org_model_list WHERE org_id = %s AND user_id = %s"
    assert keys.rows(at, *mine[0]) == [(soon,)]


def test_the_pairs_a_job_leaves_out_are_bounded_and_a_pair_beyond_the_bound_is_due_again(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every pair fails in one pass. The job leaves out the pairs that failed last, at most `MOST_LEFT_OUT`, and a
    pair beyond that number is due for its retry in the next pass, so nothing is lost with it (red before: the pairs
    a job left out had no bound)."""
    pairs = _pairs(keys)
    assert len(pairs) >= 4
    monkeypatch.setattr(lists, "MOST_LEFT_OUT", 2)
    tried: list[Pair] = []

    def compute(_connection: Any, org: UUID, user: UUID, _shared: lists.Shared) -> Json:
        tried.append((org, user))
        raise ValueError("no list")

    monkeypatch.setattr(lists, "compute", compute)
    job = lists.Pass()
    assert _pass(keys, job) == 0
    assert sorted(tried) == pairs
    assert list(job.failed) == tried[-2:]
    left = set(job.failed)
    del tried[:]
    # at once, within the minute a failed pair is left out: the pairs beyond the bound are retried, those two are not
    assert _pass(keys, job) == 0
    assert sorted(tried) == sorted(set(pairs) - left)
    assert len(job.failed) == 2
    # the values of the statements name the pairs a job leaves out, each once and in one order
    assert lists.left_out([pairs[0], pairs[1]]) == {
        "left_orgs": [pairs[0][0], pairs[1][0]],
        "left_users": [pairs[0][1], pairs[1][1]],
    }
