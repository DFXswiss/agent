"""U-HUB-models (KONZEPT E-101, ADR-5092): the model list of an organization for each of its members is kept in
`hub.org_model_list` by the job `models.lists` before anybody asks, and `GET /v1/orgs/{org}/models` answers the stored
row as it is. What the list says is the subject of `test_choice.py`; here the job, the reasons a row is computed again
and the request that computes nothing, with a real PostgreSQL; every answer of the route is checked against its
contract by the test client."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.models import choice, jobs, lists
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_choice import _quota, _record
from tests.platform.hub.orgs.support import new_id

Json = dict[str, Any]
Pair = tuple[UUID, UUID]
ACTIVE = (
    "SELECT org_id, principal_id FROM hub.org_member WHERE kind = 'user' AND removed_seq IS NULL"
    " ORDER BY org_id, principal_id"
)
STORED = "SELECT org_id, user_id FROM hub.org_model_list ORDER BY org_id, user_id"
AT = "SELECT org_id, user_id FROM hub.org_model_list WHERE computed_at = %s ORDER BY org_id, user_id"
SIGNAL = "access.candidate_rows"
SUBSCRIPTION_USED_UP = ("subscription", "quota_used_up")


@pytest.fixture(autouse=True)
def nothing_asked() -> Iterator[None]:
    """What the signals named lives in the process: no test leaves it to the next one."""
    lists.ASKED.take()
    yield
    lists.ASKED.take()


@pytest.fixture(autouse=True)
def no_kept_change(request: pytest.FixtureRequest) -> None:
    """What the scene itself kept in `hub.access_pending` is long ago: only a change of the test makes a row due."""
    if "keys" in request.fixturenames:
        found: Keys = request.getfixturevalue("keys")
        found.execute("UPDATE hub.access_pending SET requested_at = requested_at - interval '1 hour'")


def _pass(keys: Keys, job: lists.Pass | None = None) -> int:
    return (job or lists.Pass())(keys.hub, sleep=lambda _seconds: None)


def _pairs(keys: Keys) -> list[Pair]:
    return [(org, user) for org, user in keys.rows(ACTIVE)]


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


def test_the_job_is_registered() -> None:
    [job] = [job for job in jobs.JOBS if job.name == "models.lists"]
    assert isinstance(job.run, lists.Pass)
    assert (job.wakeable, job.spacing_seconds) == (True, 2.0)
    assert (job.interval_seconds, lists.EVERY, lists.STALE) == (10.0, timedelta(seconds=60), timedelta(minutes=5))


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
    change = "UPDATE hub.org_model_list SET answer = %s WHERE org_id = %s AND user_id = %s"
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
        "INSERT INTO hub.org_model_list (org_id, user_id, answer, computed_at) VALUES (%s, %s, %s, %s)",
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
    """`PUT /v1/me/settings` keeps its change in `hub.access_pending`; the next pass finds it there and computes the
    rows of that person alone, and the answer shows the new default only then."""
    writer = keys.bill.scene.writer
    job = _settled(keys)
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
    """`access.candidate_rows`: an organization's rows for an entry of its log, a person's for a new epoch of the
    person, every row for a record, its use or the platform log."""
    writer = UUID(keys.bill.scene.writer.id)
    pairs = _pairs(keys)
    job = _settled(keys)
    lists.on_moved(SIGNAL, {"org": new_id()})
    assert _pass(keys, job) == 0
    keys.hub.clock.advance(1)
    lists.on_moved(SIGNAL, {"owner": str(writer)})
    assert _pass(keys, job) == len([pair for pair in pairs if pair[1] == writer])
    assert _computed_now(keys) == [pair for pair in pairs if pair[1] == writer]
    assert _pass(keys, job) == 0  # taken and done
    keys.hub.clock.advance(1)
    lists.on_moved(SIGNAL, {"org": keys.org})
    assert _pass(keys, job) == len([pair for pair in pairs if pair[0] == UUID(keys.org)])
    assert _computed_now(keys) == [pair for pair in pairs if pair[0] == UUID(keys.org)]
    for ids in ({"record": new_id()}, {"platform": 7}):
        keys.hub.clock.advance(1)
        lists.on_moved(SIGNAL, ids)
        assert _pass(keys, job) == len(pairs)
        assert _pass(keys, job) == 0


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


def test_a_row_is_computed_again_when_a_time_it_names_has_passed(keys: Keys) -> None:
    """A used-up quota that is released in 30 seconds: the row names that time, is not due before it and is computed
    again by the first pass after it, long before it is a minute old."""
    writer = keys.bill.scene.writer
    job = _settled(keys)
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
    keys.hub.clock.advance(28)
    assert _pass(keys, job) == 0
    assert used_up() == {format_time(soon)}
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


def test_a_later_computation_is_never_replaced_by_an_earlier_one(keys: Keys) -> None:
    org, user = UUID(keys.org), UUID(keys.bill.scene.writer.id)
    now = keys.hub.clock()
    later = lists.shared_at(keys.hub, now + timedelta(seconds=10))
    lists.write(keys.hub, org, user, later)
    lists.write(keys.hub, org, user, lists.shared_at(keys.hub, now))
    kept = "SELECT computed_at FROM hub.org_model_list WHERE org_id = %s AND user_id = %s"
    assert keys.rows(kept, keys.org, keys.bill.scene.writer.id) == [(later.now,)]
