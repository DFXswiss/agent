"""U-HUB-models (KONZEPT E-104, ADR-4487): Review 1 runs the implementer's agent program, and the refusal of a
`subagent.request` names the reason and what is allowed.

A `subagent.request` with the profile `review` and no model is a Review 1. Every rule is proven for both programs with
the same test (`both` of `test_program_choice`): the task runs the program under test, the other one has the better
free subscription. The runner's sentence is tested in `tests/platform/runner/operations/test_child_refusal.py`."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import choice, combinations, implementer
from agent_hub.agents.programs import FAMILY_DEFAULTS
from agent_hub.device.features import CHILD_REFUSAL, SUBAGENT_BESIDE
from agent_hub.operations import child_refusal, review_records
from agent_hub.records import store
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _settings
from tests.platform.hub.models.test_org_program_records import _mark
from tests.platform.hub.models.test_pinned import _desk, _order, _record
from tests.platform.hub.models.test_program_choice import (
    FAMILY,
    FIRST,
    KEYS,
    MODEL,
    OTHER,
    PROGRAM,
    RUNS,
    SECOND,
    _entry,
    _limit_key,
    _new,
    _no_relay,
    _own,
    _pin,
    _refused,
    _runs,
    _shared,
    _subagent,
    _working,
    both,
    ready,
)
from tests.platform.hub.models.test_review_child import ROOM, _accepted, _features
from tests.platform.hub.operations.support import NOT_CONTRACT
from tests.platform.hub.operations.test_review_records import ACCEPTED, HEAD, REPO, refused, seed, told, verdict
from tests.platform.hub.operations.test_review_records_timing import LANES, V7

__all__ = ("_no_relay", "ready")  # the fixtures of the program choice

REVIEW = {"child_profile": "review"}


def _started(keys: Keys, kind: str) -> tuple[str, str, str]:
    """A task whose program `kind` the hub chose and whose access is used up since, beside a free subscription of the
    other program: `(task, working main session, that subscription)`."""
    mine = _shared(keys, kind, 10)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    _working(keys, session)
    _mark(keys, mine)
    return task, session, _shared(keys, OTHER[kind], 0)


def _pushes(keys: Keys, session: str) -> str:
    """The session pushes: the operation the hub accepted."""
    keys.hub.clock.advance(1)
    operation, answer = keys.bill.meter.ops.decide(session, "github.push")
    assert answer["state"] == "accepted", answer
    return operation


def _implementer(keys: Keys, session: str, kind: str) -> str:
    """A subagent the hub put on the other program, which pushed the change."""
    child = str(_subagent(keys, session)["child_session_id"])
    assert _runs(keys, child)[0] == PROGRAM[OTHER[kind]]
    _pushes(keys, _working(keys, child))
    return child


def _program(keys: Keys, session: str) -> str:
    """The agent program the session's device starts it on."""
    return str(_entry(keys, session).get("agent_program") or PROGRAM[FIRST])


def _refusal(keys: Keys, session: str, **request: Any) -> dict[str, Any]:
    """The answer of a refused `subagent.request`, to a runner that reads its reason; no child exists."""
    ops = keys.bill.meter.ops
    body = {**ops.request(session, "subagent.request"), **request}
    answer = dict(ops.register(body).json())
    assert keys.rows("SELECT count(*) FROM hub.session WHERE origin_operation_id = %s", body["operation_id"]) == [(0,)]
    again = dict(ops.register(body).json())  # a repetition answers the code alone
    assert (again["error_code"], "child_refused" in again) == (answer["error_code"], False)
    return answer


# --- the program of Review 1 ---


@both
def test_review_1_runs_the_program_of_its_implementer_and_takes_no_part_in_the_choice(keys: Keys, kind: str) -> None:
    """Red before: the review subagent went to the other program, whose subscription is the better free one, as a
    subagent of any other profile still does. The platform shows the model of the program it runs."""
    _task, session, _better = _started(keys, kind)
    _pushes(keys, session)
    assert _runs(keys, _subagent(keys, session)["child_session_id"])[0] == PROGRAM[OTHER[kind]]
    review = _subagent(keys, session, **REVIEW)["child_session_id"]
    assert _runs(keys, review)[:2] == (None, None)
    assert _program(keys, review) == PROGRAM[kind]
    entry = _entry(keys, review)
    if kind == SECOND:
        assert entry["program"]["model_id"] == FAMILY_DEFAULTS[FAMILY[SECOND]]
    else:
        assert "program" not in entry


@both
def test_review_1_follows_an_implementer_the_hub_put_on_the_other_program(keys: Keys, kind: str) -> None:
    """Red before: with the task's subscription free again, the reviewer ran the task's program and not the one of the
    subagent that pushed. A push the hub refused implements nothing; the next accepted one decides."""
    _task, session, better = _started(keys, kind)
    _implementer(keys, session, kind)
    freed = _shared(keys, kind, 0)
    assert freed != better
    answer = _subagent(keys, session, **REVIEW)
    review = answer["child_session_id"]
    assert _runs(keys, review) == (PROGRAM[OTHER[kind]], None, keys.device.id)
    assert _program(keys, review) == PROGRAM[OTHER[kind]]
    assert _order(keys, review)[:2] == ("subscription", "shared")
    keys.hub.clock.advance(1)
    ops = keys.bill.meter.ops
    ops.decide(session, "github.push", local_check="rejected", error_code="path_invalid")
    assert _runs(keys, _subagent(keys, session, **REVIEW)["child_session_id"])[0] == PROGRAM[OTHER[kind]]
    _pushes(keys, session)
    assert _runs(keys, _subagent(keys, session, **REVIEW)["child_session_id"])[0] is None


@both
def test_without_a_push_review_1_runs_the_program_of_the_session_that_asks(keys: Keys, kind: str) -> None:
    _task, session, _better = _started(keys, kind)
    child = str(_subagent(keys, session)["child_session_id"])
    assert _runs(keys, child)[0] == PROGRAM[OTHER[kind]]
    _working(keys, child)
    _shared(keys, kind, 0)
    assert _runs(keys, _subagent(keys, child, **REVIEW)["child_session_id"])[0] == PROGRAM[OTHER[kind]]
    assert _runs(keys, _subagent(keys, session, **REVIEW)["child_session_id"])[0] is None


def _tag(name: str) -> str:
    """The opaque tag of an invented pull request under one key epoch."""
    return name * 42 + "A"


def _named(*places: tuple[int, str]) -> dict[str, Any]:
    """`review_pull` of a registration: the pull request by its tag under each of its epochs."""
    return {"tags": [{"epoch": epoch, "tag": _tag(name)} for epoch, name in places]}


def _told(keys: Keys, operation: str, name: str, epoch: int = 1) -> None:
    """The device reported the pull request of a push, as it does within a poll."""
    keys.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT id, wg_id, %s, %s, task_id, session_id, 'pushed', repeat('S', 378) || 'Q',"
        " COALESCE(finished_at, created_at), COALESCE(finished_at, created_at)"
        " FROM hub.operation WHERE id = %s",
        epoch, _tag(name), operation,
    )  # fmt: skip


def _values(keys: Keys, task: str, session: str, *places: tuple[int, str]) -> dict[str, Any]:
    pull = implementer.ReviewPull.model_validate(_named(*places)) if places else None
    ids = {"wg": UUID(keys.bill.scene.wg), "task": UUID(task), "asking": UUID(session)}
    return {**ids, "pull": pull, "now": keys.hub.clock()}


@both
def test_each_pull_request_of_a_task_gets_the_program_of_its_own_implementer(keys: Keys, kind: str) -> None:
    """Red before: the newest push of the task decided for every pull request of it, so the reviewer of the one a
    subagent on the other program implemented ran the program of whoever pushed last."""
    task, session, _better = _started(keys, kind)
    child = str(_subagent(keys, session)["child_session_id"])
    _told(keys, _pushes(keys, _working(keys, child)), "a")
    _told(keys, _pushes(keys, session), "b")
    _shared(keys, kind, 0)
    for name, program in (("a", PROGRAM[OTHER[kind]]), ("b", PROGRAM[kind])):
        review = _subagent(keys, session, review_pull=_named((1, name)), **REVIEW)["child_session_id"]
        assert _program(keys, review) == program

    def program_of(*places: tuple[int, str]) -> str:
        with keys.hub.pool.connection() as connection:
            return implementer.program_of(connection, **_values(keys, task, session, *places))

    assert program_of((2, "x"), (1, "a")) == PROGRAM[OTHER[kind]]  # pushed before the key changed
    assert program_of((1, "x")) == PROGRAM[kind]  # nobody is known to have pushed to it: the task's last push
    assert program_of() == PROGRAM[kind]
    # a push whose pull request the device has not told yet counts for the one that is named, until it is told
    fresh = _pushes(keys, child)
    assert program_of((1, "b")) == PROGRAM[OTHER[kind]]
    _told(keys, fresh, "a")
    assert program_of((1, "b")) == PROGRAM[kind]
    _pushes(keys, child)  # a branch without a pull request: no row ever comes
    keys.hub.clock.advance(implementer.UNTOLD.total_seconds())
    assert program_of((1, "b")) == PROGRAM[kind]
    assert program_of() == PROGRAM[OTHER[kind]]


@both
def test_a_push_of_a_device_that_does_not_know_the_pull_request_counts_while_it_is_the_only_one(
    keys: Keys, kind: str
) -> None:
    """Red before (Review 1 of #4517): the main session opened the pull request on its device, a subagent on the other
    program pushed the change from one that never read it. No row ever comes, and after two minutes the older push of
    the main session decided."""
    task, session, _better = _started(keys, kind)
    _told(keys, _pushes(keys, session), "a")
    _implementer(keys, session, kind)
    keys.hub.clock.advance(10 * implementer.UNTOLD.total_seconds())

    def program_of(*places: tuple[int, str]) -> str:
        with keys.hub.pool.connection() as connection:
            return implementer.program_of(connection, **_values(keys, task, session, *places))

    assert program_of((1, "a")) == PROGRAM[kind]  # not linked to the task: the hub cannot tell whose push it was
    linked = (
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) VALUES (%s, 1, %s, %s, %s, %s)"
    )
    keys.execute(linked, keys.bill.scene.wg, _tag("a"), task, session, keys.hub.clock())
    assert program_of((2, "x"), (1, "a")) == PROGRAM[OTHER[kind]]
    keys.execute(linked, keys.bill.scene.wg, _tag("b"), task, session, keys.hub.clock())
    assert program_of((1, "a")) == PROGRAM[kind]  # it can belong to the other one: the last reported push decides


@both
@pytest.mark.parametrize(
    ("known", "unknown", "newest"),
    [((0, 20), (10, 30), "unknown"), ((10, 20), (0, 30), "unknown"), ((0, 30), (10, 20), "known")],
)
def test_of_pushes_that_overlap_the_one_that_ended_last_decides(
    keys: Keys, kind: str, known: tuple[int, int], unknown: tuple[int, int], newest: str
) -> None:
    """Red before (Review 2 of #4517): the end of a reported push was compared with the begin of one whose device does
    not know the pull request, and that one was sought by its begin. The pull request is the only one of the task."""
    task, session, _better = _started(keys, kind)
    reported = _pushes(keys, session)
    child = str(_subagent(keys, session)["child_session_id"])
    unreported = _pushes(keys, _working(keys, child))
    start = keys.hub.clock()
    for operation, (began, ended) in ((reported, known), (unreported, unknown)):
        keys.execute(
            "UPDATE hub.operation SET state = 'succeeded', created_at = %s, finished_at = %s WHERE id = %s",
            start + timedelta(seconds=began), start + timedelta(seconds=ended), operation,
        )  # fmt: skip
    _told(keys, reported, "a")
    keys.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) VALUES (%s, 1, %s, %s, %s, %s)",
        keys.bill.scene.wg, _tag("a"), task, session, start,
    )  # fmt: skip
    keys.hub.clock.advance(10 * implementer.UNTOLD.total_seconds())
    with keys.hub.pool.connection() as connection:
        found = implementer.program_of(connection, **_values(keys, task, session, (1, "a")))
        alone = implementer.program_of(connection, **_values(keys, task, session))
    expected = PROGRAM[kind] if newest == "known" else PROGRAM[OTHER[kind]]
    assert (found, alone) == (expected, expected)


def test_the_lanes_of_a_review_are_read_from_their_index(keys: Keys, migrated_db: HubDatabase) -> None:
    """With thousands of children of one session PostgreSQL chooses to scan the table for a condition `=` with a limit
    (measured 5.6 ms at 100,000 sessions, growing with the table); sequential scans stay allowed here to show it."""
    _task, session, _better = _started(keys, FIRST)
    with migrated_db.admin(autocommit=False) as admin:
        admin.execute("SET LOCAL session_replication_role = replica")
        children = LANES.format(v7=V7, parents="SELECT id, task_id AS task FROM hub.session WHERE id = %(session)s")
        admin.execute(children, {"now": keys.hub.clock(), "session": session, "children": 5000})
        admin.execute("ANALYZE hub.session")
    given = {"session": UUID(session), "children": review_records.MAX_CHILDREN + 1}
    with keys.hub.pool.connection() as connection:
        plan = "\n".join(row[0] for row in connection.execute("EXPLAIN " + review_records.RAN, given))
        read = connection.execute(review_records.RAN, given).fetchall()
    assert "session_parent" in plan
    assert "Seq Scan" not in plan
    assert len(read) == review_records.MAX_CHILDREN + 2


def test_the_implementer_is_read_from_the_end_of_two_indexes(keys: Keys) -> None:
    """However large the task and the pull request are (ADR-1191): no scan of the operations or of the involvement."""
    task, session, _better = _started(keys, FIRST)
    _told(keys, _pushes(keys, session), "a")
    values = _values(keys, task, session, (1, "a"))
    given = {
        "task": values["task"], "wg": values["wg"], "asking": values["asking"], "epochs": [1], "tags": [_tag("a")],
        "untold": values["now"] - implementer.UNTOLD,
    }  # fmt: skip
    with keys.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_seqscan = off")
        plan = "\n".join(row[0] for row in connection.execute("EXPLAIN " + implementer.PROGRAM_SQL, given))
    assert "operation_task_pushed" in plan
    assert "pr_involvement_pushed" in plan
    assert "Seq Scan" not in plan


def test_the_pull_request_of_a_review_only_with_a_subagent_request_that_passed(keys: Keys) -> None:
    _task, session, _better = _started(keys, FIRST)
    ops = keys.bill.meter.ops
    request = {**ops.request(session, "subagent.request"), **REVIEW}
    for body in (
        {**ops.request(session, "github.push"), "review_pull": _named((1, "a"))},
        {**request, "local_check": "rejected", "error_code": "path_invalid", "review_pull": _named((1, "a"))},
        {**request, "review_pull": {"tags": []}},
    ):
        response = ops.register(body, extensions=NOT_CONTRACT)
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_an_implementer_on_a_program_without_subagents_is_reviewed_by_no_other(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task, session, _better = _started(keys, FIRST)
    (alone,) = set(combinations.PROGRAMS) - combinations.FULL_PROGRAMS
    monkeypatch.setattr(implementer, "program_of", lambda *_args, **_named: alone)
    _features(keys, keys.device, *RUNS, CHILD_REFUSAL)
    refused = _refusal(keys, session, **REVIEW)
    assert refused["error_code"] == "combination_unavailable"
    assert refused["child_refused"]["agent_program"] == alone


@both
def test_the_record_of_review_1_shows_the_model_its_program_ran(keys: Keys, kind: str) -> None:
    """KONZEPT E-104: the platform shows `models` of the record as the models of Review 1. A record that names a model
    of the other program is refused; the one read back names the models the reviewer and its lane ran."""
    task, session, _better = _started(keys, kind)
    _pushes(keys, session)
    review = _working(keys, str(_subagent(keys, session, **REVIEW)["child_session_id"]))
    assert _program(keys, review) == PROGRAM[kind]
    keys.execute("UPDATE hub.session SET model_id = %s WHERE id = %s", MODEL[kind], review)  # its device reports it
    ops = keys.bill.meter.ops
    seed(ops, task)
    other = verdict(ops, review, models=[MODEL[OTHER[kind]]])
    assert told(ops.register(other).json()) == refused("review_model")
    # a lane that failed before it worked reported no model and keeps nothing open; its next attempt counts
    failed = str(_subagent(keys, review, **REVIEW)["child_session_id"])
    keys.execute("UPDATE hub.session SET state = 'failed', ended_at = now() WHERE id = %s", failed)
    both_lanes = [MODEL[kind], "model-b"]
    assert told(ops.register(verdict(ops, review, models=both_lanes)).json()) == refused("review_model")
    lane = _working(keys, str(_subagent(keys, review, **REVIEW)["child_session_id"]))
    keys.execute("UPDATE hub.session SET model_id = 'model-b' WHERE id = %s", lane)
    assert told(ops.register(verdict(ops, review, models=both_lanes)).json()) == ACCEPTED
    with keys.hub.pool.connection() as connection:
        shown = store.pull_extension(connection, UUID(keys.org), REPO, 7, head=HEAD)["head_records"]
    assert [(item["review"]["run"], item["review"]["models"]) for item in shown] == [(1, both_lanes)]


@both
def test_a_task_whose_program_a_person_named_reviews_on_it(keys: Keys, kind: str) -> None:
    """Proof of what the platform did before: such a task never leaves its program, for no subagent."""
    named = {"agent_program": PROGRAM[kind], "provider_family": FAMILY[kind], "access_kind": "subscription"}
    _shared(keys, kind, 60)
    _shared(keys, OTHER[kind], 0)
    _task, session = _new(keys, **named)
    review = _subagent(keys, _working(keys, session), **REVIEW)["child_session_id"]
    assert _runs(keys, review)[0] is None
    assert _program(keys, review) == PROGRAM[kind]


@both
def test_review_1_waits_for_its_program_and_never_changes_it(keys: Keys, kind: str) -> None:
    """A device without room refuses the reviewer: its next attempt keeps the implementer's program, also while the
    task's own is free, and once no device could ever start it, it ends instead of running the task's program."""
    _task, session, better = _started(keys, kind)
    _implementer(keys, session, kind)
    _shared(keys, kind, 0)
    first, second = (_subagent(keys, session, **REVIEW)["child_session_id"] for _ in range(2))
    for device in (keys.device, keys.issuer):
        _features(keys, device, *RUNS, SUBAGENT_BESIDE)
    _desk(keys).online(keys.issuer, ROOM)
    attempts = "SELECT id::text FROM hub.session WHERE retry_of = %s"
    for child, attempted in ((first, True), (second, False)):
        if not attempted:
            _refused(keys, better, keys.device, keys.issuer)
        _desk(keys).walk(child, "vm_assigning")
        _desk(keys).transition(child, "failed", "capacity_exhausted")
        found = keys.rows(attempts, child)
        assert len(found) == attempted
        assert all(_runs(keys, attempt)[0] == PROGRAM[OTHER[kind]] for (attempt,) in found)


@both
def test_review_1_is_refused_with_its_reason_while_no_device_opens_its_program(keys: Keys, kind: str) -> None:
    """Never the other program in its place: the refusal names the program and the access that is missing."""
    _task, session, better = _started(keys, kind)
    _implementer(keys, session, kind)
    _shared(keys, kind, 0)
    _refused(keys, better, keys.device, keys.issuer)
    _features(keys, keys.device, *RUNS, CHILD_REFUSAL)
    assert _refusal(keys, session, **REVIEW) == {
        "state": "rejected",
        "error_code": "combination_unavailable",
        "child_refused": {
            "reason": "implementer_program",
            "agent_program": PROGRAM[OTHER[kind]],
            "access_kind": "subscription",
            "models": [],
        },
    }


@both
def test_the_access_of_a_reviewer_is_one_of_the_named_program_and_kind(keys: Keys, kind: str) -> None:
    """`choice.on_program`: an own API key only while the owner holds one, and a used-up subscription still names the
    devices the reviewer waits for."""
    scene, config = keys.bill.scene, keys.hub.config
    asked = choice.Asked(
        UUID(scene.writer.id), UUID(keys.org), UUID(scene.wg), config.platform_root_key, keys.hub.clock()
    )

    def found(access: str) -> combinations.Combination | None:
        with keys.hub.pool.connection() as connection:
            return choice.on_program(connection, asked, PROGRAM[kind], access)

    _settings(keys, "auto")
    _record(keys, scene.writer.id, KEYS[OTHER[kind]])
    assert found("api_key") is None
    assert found("subscription") is None
    record = _own(keys, kind, 10)
    _mark(keys, _limit_key(keys, kind, record, "own"))
    held = found("subscription")
    assert held is not None
    assert (held.program, held.kind) == (PROGRAM[kind], "subscription")
    # an offline device counts too, for the reviewer waits; only the scene's own device runs the second program
    both_run = {keys.device.id, keys.issuer.id} if kind == FIRST else {keys.device.id}
    assert held.devices == frozenset(both_run)
    _record(keys, scene.writer.id, KEYS[kind])
    key = found("api_key")
    assert key is not None
    assert (key.program, key.kind) == (PROGRAM[kind], "api_key")


# --- what the refusal of a model names ---


@both
@pytest.mark.parametrize("profile", ["review", "development"])
def test_a_model_of_the_other_program_is_refused_with_the_models_that_are_allowed(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, profile: str
) -> None:
    """The three requests measured on 2026-12-30: what is allowed is unchanged, the answer names it."""
    _accepted(monkeypatch, accepted=False)
    _shared(keys, kind, 10)
    _task, session = _new(keys)
    _working(keys, session)
    asked = {"child_model": "gpt-6.2-sol" if kind == FIRST else "claude-opus-5-6", "child_profile": profile}
    older = _refusal(keys, session, **asked)
    assert older == {"state": "rejected", "error_code": "params_invalid"}
    _features(keys, keys.device, *RUNS, CHILD_REFUSAL)
    refused = _refusal(keys, session, **asked)["child_refused"]
    assert (refused["reason"], refused["agent_program"], refused["access_kind"]) == (
        "outside_combination",
        PROGRAM[kind],
        "subscription",
    )
    assert asked["child_model"] not in refused["models"]
    assert MODEL[kind] in refused["models"]
    # every model it names is one the hub accepts
    for model in refused["models"][:2]:
        _subagent(keys, session, child_model=model)


def test_a_task_without_a_pin_names_the_models_of_the_catalog(keys: Keys) -> None:
    catalog = keys.hub.config.model_catalog
    refused = child_refusal.not_offered(catalog)
    assert refused.decision == ("rejected", "model_not_allowed")
    assert refused.as_json()["agent_program"] is None
    assert len(set(refused.models)) == len(refused.models)
    assert all(catalog.offered(model) for model in refused.models)
    assert {model for models in catalog.allowed.values() for model in models} == set(refused.models)


def test_the_field_only_for_the_decision_written_and_to_a_runner_that_reads_it() -> None:
    refused = child_refusal.Refused(child_refusal.OUTSIDE, "claude-code", "api_key", tuple("m" * 70))
    decided = ("rejected", "params_invalid")
    found = child_refusal.field(refused, decided, announced=True)["child_refused"]
    assert len(found["models"]) == child_refusal.MAX_MODELS
    assert child_refusal.field(refused, decided, announced=False) == {}
    assert child_refusal.field(refused, ("rejected", "params_lost"), announced=True) == {}
    assert child_refusal.field(None, decided, announced=True) == {}
