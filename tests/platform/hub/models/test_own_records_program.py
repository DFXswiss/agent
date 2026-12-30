"""ADR-1882, "Built: the own sessions as a use": a record a person uses for the own sessions counts in the choice of an
agent program - of a new task, of a subagent and of the Review 2 reviewer - like the marked one of that program, for
either program and only where a device of the workgroup takes such records."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import choice, combinations, review2_fallback, review_child
from agent_hub.device.features import OWN_RECORDS, PROGRAM_RECORDS
from agent_hub.log.platform import PlatformState
from agent_hub.log.state import OrgState
from agent_hub.models import access, limits
from agent_hub.models.access import SHARED
from agent_hub.scheduler import load, settings
from agent_hub.subscriptions import shared, verdict
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _account, _further, _settings
from tests.platform.hub.models.test_binding import _dfx
from tests.platform.hub.models.test_org_program_records import _mark, _needs_login
from tests.platform.hub.models.test_own_records import older_executor
from tests.platform.hub.models.test_pinned import _desk, _order, _record
from tests.platform.hub.models.test_program_choice import (
    FIRST,
    KEYS,
    KINDS,
    OTHER,
    PROGRAM,
    RUNS,
    SECOND,
    _decided,
    _elsewhere,
    _limit_key,
    _new,
    _no_relay,
    _own,
    _pin,
    _runs,
    _shared,
    _subagent,
    _working,
    both,
)
from tests.platform.hub.models.test_review2_fallback import _fallbacks, _linked
from tests.platform.hub.models.test_review_child import ASTRA, CODEX, FABLE, ROOM, _accepted, _features, _main
from tests.platform.hub.models.test_review_child_org import _child, _holds_key

__all__ = ("_no_relay",)


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    _holds_key(keys)
    yield
    settings.unbind()


@pytest.fixture
def device(keys: Keys) -> None:
    """The scene's device runs both programs and takes the records of the own sessions; the other one is offline."""
    _features(keys, keys.device, *RUNS, OWN_RECORDS)
    _desk(keys).online(keys.device, ROOM)
    _desk(keys).offline(keys.issuer)


def _used(keys: Keys, kind: str, used: float, *orgs: str) -> str:
    """A record of the writer beside the marked one that serves the own sessions, and the organizations `orgs`."""
    writer = keys.bill.scene.writer.id
    return _further(keys, writer, used, fetched=keys.hub.clock(), orgs=[writer, *orgs], kind=kind)


@both
@pytest.mark.parametrize("crossing", [False, True])
def test_a_further_own_record_alone_decides_the_program(keys: Keys, device: None, kind: str, crossing: bool) -> None:
    """Without the crossing it keeps the organization's better one of the other program away; with it that one wins."""
    _settings(keys, own_to_dfx=crossing)
    own, better = _used(keys, kind, 50), _shared(keys, OTHER[kind], 10)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind] if crossing else kind], "subscription", True)
    assert _order(keys, session)[:3] == ("subscription", SHARED, better if crossing else own)
    # what the choice waits under until its placement: the record's own key
    [(key,)] = keys.rows("SELECT access_key FROM hub.task_combination WHERE task_id = %s", task)
    assert key == (better if crossing else own)


@both
def test_a_device_that_does_not_take_the_use_leaves_the_choice_as_it_was(keys: Keys, device: None, kind: str) -> None:
    """There no session gets such a record, so it neither wins nor keeps the organization's away."""
    _used(keys, kind, 0)
    _shared(keys, OTHER[kind], 50)
    assert _decided(keys) == (PROGRAM[kind], "subscription")
    keys.execute("UPDATE hub.device SET features = array_remove(features, %s)", OWN_RECORDS)
    assert _decided(keys) == (PROGRAM[OTHER[kind]], "subscription")


@both
@pytest.mark.parametrize("why", ["none", "duplicate", "exhausted", "better"])
def test_the_marked_and_the_further_own_records_take_part_together(
    keys: Keys, device: None, kind: str, why: str
) -> None:
    """The best free one of both programs decides, whichever is marked: one with the higher figure, one beside a marked
    one that is used up, and one beside a marked one whose account an organization holds."""
    marked = _own(keys, OTHER[kind], 0 if why != "better" else 60)
    _used(keys, kind, 40)
    if why == "duplicate":
        _account(keys, marked, _shared(keys, OTHER[kind], 0))
    if why == "exhausted":
        _mark(keys, _limit_key(keys, OTHER[kind], marked, "own"))
    expected = OTHER[kind] if why == "none" else kind
    assert _decided(keys) == (PROGRAM[expected], "subscription")


@both
@pytest.mark.parametrize("why", ["login", "blocked", "unverified", "exhausted"])
def test_a_further_own_record_that_cannot_serve_is_judged_like_the_marked_one(
    keys: Keys, device: None, kind: str, why: str
) -> None:
    """A dead one is no access its owner has, so the organization's serve; one that is only used up keeps them away."""
    own = _used(keys, kind, 0)
    _shared(keys, OTHER[kind], 50)
    if why == "login":
        _needs_login(keys, own)
    elif why == "blocked":
        _mark(keys, own, limits.BLOCKED, until=None)
    elif why == "unverified":
        keys.execute("UPDATE hub.credential SET sig = %s WHERE id = %s", bytes(64), own)
    else:
        _mark(keys, own)
    assert _decided(keys) == (PROGRAM[kind if why == "exhausted" else OTHER[kind]], "subscription")


def test_further_own_records_of_both_programs_share_the_tasks(keys: Keys, device: None) -> None:
    """Their placements count by the record, as those of every order that names one."""
    for kind in KINDS:
        _used(keys, kind, 10)
    pins = [_pin(keys, _new(keys)[0])[0] for _ in range(4)]
    assert sorted(pins) == sorted([*PROGRAM.values()] * 2)


@both
def test_a_record_for_the_own_sessions_and_the_organization_is_one_candidate(
    keys: Keys, device: None, kind: str
) -> None:
    _settings(keys, own_to_dfx=True)
    record = _used(keys, kind, 10, keys.org)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    assert _order(keys, session)[:3] == ("subscription", SHARED, record)


def _kind_of(keys: Keys, program: str) -> str:
    """The access kind of a new task of the writer whose model named `program`."""
    scene, config = keys.bill.scene, keys.hub.config
    ids = UUID(scene.writer.id), UUID(keys.org), UUID(scene.wg)
    asked = choice.Asked(*ids, config.platform_root_key, keys.hub.clock())
    with keys.hub.pool.connection() as connection:
        return choice.decide(connection, asked, frozenset({program})).kind


@both
def test_a_model_named_with_the_task_takes_the_own_access_of_its_program(keys: Keys, device: None, kind: str) -> None:
    """A subscription comes before an API key, as with a marked one."""
    _record(keys, keys.bill.scene.writer.id, KEYS[kind])
    assert _kind_of(keys, PROGRAM[kind]) == combinations.API_KEY
    _used(keys, kind, 0)
    assert _kind_of(keys, PROGRAM[kind]) == combinations.SUBSCRIPTION


@both
def test_a_further_own_record_keeps_paid_dfx_access_away(keys: Keys, device: None, kind: str) -> None:
    """Without the crossing, whichever program it is of, as a marked one does."""
    _dfx(keys)
    assert _kind_of(keys, PROGRAM[FIRST]) == combinations.PLATFORM
    _used(keys, kind, 0)
    assert _kind_of(keys, PROGRAM[FIRST]) == combinations.SUBSCRIPTION


@both
def test_a_subagent_takes_the_program_of_a_further_own_record(keys: Keys, device: None, kind: str) -> None:
    """The subagent of a task the hub chose the program for, once the task's own one is used up."""
    first = _used(keys, OTHER[kind], 10)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "subscription", True)
    _working(keys, session)
    _mark(keys, first)
    own = _used(keys, kind, 0)
    child = _subagent(keys, session)["child_session_id"]
    assert _runs(keys, child) == (PROGRAM[kind], None, keys.device.id)
    assert _order(keys, child)[:3] == ("subscription", SHARED, own)


@both
@pytest.mark.parametrize("beside", [True, False])
def test_a_subagent_on_a_further_own_record_goes_where_a_device_takes_it(
    keys: Keys, device: None, kind: str, beside: bool
) -> None:
    """Both devices run both programs, and only one of them takes the records of the own sessions: its parent's
    (`beside`) or the other one."""
    first = _used(keys, OTHER[kind], 10)
    _task, session = _new(keys)
    _working(keys, session)
    _elsewhere(keys)
    _mark(keys, first)
    own = _used(keys, kind, 0)
    if not beside:
        _features(keys, keys.device, *RUNS)
        _features(keys, keys.issuer, *RUNS, OWN_RECORDS)
    child = _subagent(keys, session)["child_session_id"]
    assert _runs(keys, child) == (PROGRAM[kind], None, (keys.device if beside else keys.issuer).id)
    assert _order(keys, child)[:3] == ("subscription", SHARED, own)


@both
def test_a_device_behind_a_relay_with_an_older_executor_takes_no_part(keys: Keys, device: None, kind: str) -> None:
    """The announcement of the device alone is not enough: the relay's executors serve its sessions, so the choice
    judges the device as the order does."""
    keys.bill.platform(keys.device)
    _features(keys, keys.device, *RUNS, OWN_RECORDS, shared.RELAY_RUNNER)
    _used(keys, kind, 0)
    _shared(keys, OTHER[kind], 50)
    assert _decided(keys) == (PROGRAM[kind], "subscription")
    older_executor(keys, keys.issuer)
    assert _decided(keys) == (PROGRAM[OTHER[kind]], "subscription")
    keys.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", OWN_RECORDS, keys.issuer.id
    )
    assert _decided(keys) == (PROGRAM[kind], "subscription")


def _refused_on_platform_devices(monkeypatch: pytest.MonkeyPatch, record: str) -> None:
    """The verdict of `record` is good without the platform state alone: it serves on no platform device."""
    read = verdict.where

    def where(verified: Any, platform: Any, kinds: Any) -> dict[Any, Any]:
        found = read(verified, platform, kinds)
        return {
            key: (item, verdict.Where(there=False) if str(getattr(item, "record", "")) == record else on)
            for key, (item, on) in found.items()
        }

    monkeypatch.setattr(verdict, "where", where)


@both
def test_a_used_up_own_record_bars_only_the_devices_it_verifies_on(
    keys: Keys, device: None, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Review 2 of #4449: on a platform device the record does not verify, so there it is no own access and the
    organization's serve, as in the walk."""
    own = _used(keys, kind, 0)
    _shared(keys, OTHER[kind], 0)
    _mark(keys, own)
    _elsewhere(keys)
    keys.bill.platform(keys.issuer)
    _features(keys, keys.issuer, *RUNS, OWN_RECORDS)
    assert _decided(keys) == (PROGRAM[kind], "subscription")
    _refused_on_platform_devices(monkeypatch, own)
    assert _decided(keys) == (PROGRAM[OTHER[kind]], "subscription")


# --- the reviewer ---


def _reviewer(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str, Any]:
    """A task of the first program and its session, on a hub that prefers the second program for Review 2, whose other
    device takes the records of the own sessions and the organization's further ones."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    opens = [OWN_RECORDS, PROGRAM_RECORDS]
    keys.execute("UPDATE hub.device SET features = features || %s::text[] WHERE id = %s", opens, keys.issuer.id)
    return task, session, ops


def _model(keys: Keys, child: str) -> str:
    [(model,)] = keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", child)
    return str(model)


def _named(keys: Keys, task: str, repo: UUID) -> tuple[Any, Any, Any]:
    """What the hub names before a reviewer is asked for (`review2_fallback`)."""
    with keys.hub.pool.connection() as connection:
        return (
            review2_fallback.task_models(connection, [task]),
            review2_fallback.of_tasks_and_models(connection, [task])[1],
            review2_fallback.unstartable_pulls(connection, [(repo, 7)]),
        )


def test_the_reviewer_runs_on_a_further_own_record_once_a_device_takes_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a marked record, and what the hub names before a reviewer is asked for says the same."""
    task, session, ops = _reviewer(keys, monkeypatch)
    repo, own = _linked(keys, task), _used(keys, SECOND, 0)
    keys.execute("UPDATE hub.device SET features = array_remove(features, %s)", OWN_RECORDS)
    assert _named(keys, task, repo) == ({task: {ASTRA: FABLE}}, {task: {ASTRA: FABLE}}, {(repo, 7): FABLE})
    assert _model(keys, _child(keys, ops, session)) == FABLE
    assert _fallbacks(keys, task) == [(CODEX, ASTRA, FABLE, review2_fallback.CREDENTIAL)]
    keys.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", OWN_RECORDS, keys.issuer.id
    )
    assert _named(keys, task, repo) == ({}, {}, {})
    child = _child(keys, ops, session)
    assert _model(keys, child) == ASTRA
    assert _order(keys, child)[:3] == ("subscription", SHARED, own)


class _NobodyExcluded(PlatformState):
    """A platform state without entries that keeps every platform device as a reader."""

    def excluded(self, org: OrgState) -> frozenset[str]:
        return frozenset()


def _judged_with_the_platform_state(monkeypatch: pytest.MonkeyPatch, record: str) -> None:
    """The hub has a platform state - for the reviewer's request, the placement and the access decision -, and with it
    `record` does not verify."""
    judge = verdict.of_records
    state = _NobodyExcluded(root="", seq=1, head="h")

    def judged(connection: Any, held: Any, platform: Any, **options: Any) -> dict[UUID, str]:
        found = judge(connection, held, None if platform is state else platform, **options)
        if platform is state and UUID(record) in found:
            found = {**found, UUID(record): verdict.UNVERIFIABLE}
        return found

    monkeypatch.setattr(review_child, "_platform", lambda _connection: state)
    monkeypatch.setattr(load, "platform_state", lambda *_asked: state)
    monkeypatch.setattr(access, "platform_state", lambda *_asked: state)
    monkeypatch.setattr(verdict, "of_records", judged)


def test_the_reviewer_takes_a_further_own_record_that_verifies_beside_the_platform_devices(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4449: the verdict with the platform state alone would pass it over."""
    _task, session, ops = _reviewer(keys, monkeypatch)
    keys.bill.platform(keys.device)
    keys.execute("UPDATE hub.device SET kind = 'org', owner_org = %s WHERE id = %s", keys.org, keys.issuer.id)
    own = _used(keys, SECOND, 0)
    _judged_with_the_platform_state(monkeypatch, own)
    child = _child(keys, ops, session)
    assert _model(keys, child) == ASTRA
    assert _order(keys, child)[:3] == ("subscription", SHARED, own)


def test_a_used_up_own_record_leaves_the_reviewer_the_platform_devices_it_does_not_verify_on(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4450: both devices take own records, so the kind of the device alone tells them apart. On the
    platform device the used-up record is no own access, and the organization's serves there."""
    _task, session, ops = _reviewer(keys, monkeypatch)
    keys.bill.platform(keys.issuer)
    keys.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", OWN_RECORDS, keys.device.id
    )
    own, shared_one = _used(keys, SECOND, 0), _shared(keys, SECOND, 0)
    _mark(keys, own)
    assert _model(keys, _child(keys, ops, session)) == FABLE
    _judged_with_the_platform_state(monkeypatch, own)
    child = _child(keys, ops, session)
    assert _model(keys, child) == ASTRA
    assert _runs(keys, child)[2] == keys.issuer.id
    assert _order(keys, child)[:3] == ("subscription", SHARED, shared_one)


def test_the_further_own_record_of_another_person_starts_no_reviewer(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session, ops = _reviewer(keys, monkeypatch)
    reader = keys.bill.scene.reader.id
    _further(keys, reader, 0, fetched=keys.hub.clock(), orgs=[reader], kind=SECOND)
    assert _named(keys, task, _linked(keys, task))[0] == {task: {ASTRA: FABLE}}
    assert _model(keys, _child(keys, ops, session)) == FABLE


@pytest.mark.parametrize("further", ["free", "used_up"])
def test_a_further_own_record_serves_the_reviewer_beside_a_used_up_marked_one(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, further: str
) -> None:
    """With both used up the organization's free one stays closed without the crossing, so the reviewer falls back."""
    task, session, ops = _reviewer(keys, monkeypatch)
    marked, own = _own(keys, SECOND, 100), _used(keys, SECOND, 0)
    assert marked != own
    _shared(keys, SECOND, 0)
    if further == "used_up":
        _mark(keys, own)
    child = _child(keys, ops, session)
    if further == "free":
        assert _model(keys, child) == ASTRA
        assert _order(keys, child)[:3] == ("subscription", SHARED, own)
    else:
        assert _model(keys, child) == FABLE
        assert _fallbacks(keys, task) == [(CODEX, ASTRA, FABLE, review2_fallback.QUOTA)]
