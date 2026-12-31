"""U-HUB-models (KONZEPT E-73, ADR-818 sections 5 and 6, ADR-1027): the limits of the second agent program's own
records are kept under keys of their own (`own:<family>:<owner>`, `apikey:<family>:<owner>`), never under the first
program's. An observation, a success or a runner's refusal of a session pinned to the second program's family limits
only that family's record, one of a first-program session only the first program's - and the second program's own
step (`agent_hub.models.access.own_step`) honours the limits and refusals of its record."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import combinations, programs
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import AGENT_CODEX, MODEL_ACCESS_ORDER, TASK_MODEL
from agent_hub.models import access, limits, moves, pending
from agent_hub.models.access import SHARED, Order
from agent_hub.scheduler import settings
from agent_hub.scheduler.reschedule import reschedule
from agent_hub.sessions import recovery
from tests.platform.hub.models import programs as kinds
from tests.platform.hub.models.pending_support import left
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current, _decide, _limit, _session, _settings, _task

FAMILY = "openai"
REFUSED = "gpt-refused"
"""A model a `model_not_in_plan` names, not the session's."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration the decisions of the outbox handlers need, bound."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _now(keys: Keys) -> datetime:
    found: datetime = keys.hub.clock()
    return found


def _wait(keys: Keys, seconds: float) -> datetime:
    keys.hub.clock.advance(seconds)
    return _now(keys)


def _record(keys: Keys, kind: str) -> None:
    """The writer's own record of the second program's `kind` under `CK`, written now."""
    keys.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, true)",
        uuid7(),
        keys.bill.scene.writer.id,
        f"{FAMILY}_{kind}",
        b"ct",
        bytes(64),
        _now(keys),
        _now(keys),
    )


def _pinned(keys: Keys, kind: str) -> str:
    """A session of the writer whose task is pinned to the second program's family with `kind`, placed now on an
    order a runner carries out (its own record)."""
    session = _session(keys)
    keys.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " SELECT task_id, 'codex-app-server', %s, %s, %s FROM hub.session WHERE id = %s",
        FAMILY,
        kind,
        _now(keys),
        session,
    )
    assert _decide(keys, session, _now(keys), applied=True) == Order(kind, "own")
    return session


def _own(keys: Keys, program: kinds.Program) -> tuple[str, str, str]:
    """The writer's own subscription of every program, and a session whose task is pinned to the one of `program`,
    placed on it; the session, and the limit keys of `program`'s record and of the other one."""
    for entry in kinds.PROGRAMS:
        entry.own(keys)
    session = _session(keys)
    agent, family = PINS[program.kind]
    keys.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " SELECT task_id, %s, %s, 'subscription', %s FROM hub.session WHERE id = %s",
        agent,
        family,
        _now(keys),
        session,
    )
    assert _decide(keys, session, _now(keys), applied=True) == Order("subscription", "own")
    writer = keys.bill.scene.writer.id
    [other] = [entry for entry in kinds.PROGRAMS if entry != program]
    return session, program.key(writer), other.key(writer)


def _claude(keys: Keys) -> str:
    """A first-program session of the writer on the own subscription, placed now."""
    session = _session(keys)
    assert _decide(keys, session, _now(keys), applied=True) == Order("subscription", "own")
    return session


def _observe(keys: Keys, session: str, status: str, **fields: Any) -> Any:
    """Push one observation of the session's first order a second later, observed when the hub receives it."""
    at = _wait(keys, 0.7) + timedelta(seconds=0.3)
    body = {"session_id": session, "seq": 1, "status": status, "at": format_time(at), **fields}
    return keys.status("access_observation", body, keys.device)


def _refuse(keys: Keys, session: str) -> Any:
    return keys.status("access_refused", {"session_id": session, "seq": 1, "reason": "unreadable"}, keys.device)


def _held(keys: Keys, key: str) -> list[tuple[Any, ...]]:
    """`(kind, until, ended_at)` of every limit ever made for an access, oldest first."""
    return keys.rows(
        "SELECT kind, until, ended_at FROM hub.access_limit WHERE access_key = %s ORDER BY created_at, at, id", key
    )


def _effects(keys: Keys, session: str) -> list[str]:
    rows = keys.rows(
        "SELECT effect FROM hub.access_observation WHERE session_id = %s ORDER BY received_at, at, id", session
    )
    return [row[0] for row in rows]


def _renewed_rows(keys: Keys, session: str) -> int:
    """The audit rows `session.model_switched` with the cause `renewed` of a session."""
    [(count,)] = keys.rows(
        "SELECT count(*) FROM hub.audit WHERE action = %s AND session_id = %s AND detail->>'cause' = %s",
        moves.ACTION,
        session,
        moves.RENEWED,
    )
    return int(count)


def _model_unavailable(keys: Keys, session: str) -> list[tuple[Any, ...]]:
    """`(to_access, until, cause)` of the audit rows `session.model_switched` of a session that waits for its model
    (`moves.MODEL_UNAVAILABLE`), in order."""
    return keys.rows(
        "SELECT detail->>'to_access', detail->>'until', detail->>'cause' FROM hub.audit WHERE action = %s"
        " AND session_id = %s AND detail->>'cause' = %s ORDER BY seq",
        moves.ACTION,
        session,
        moves.MODEL_UNAVAILABLE,
    )


def _decisions(keys: Keys, session: str) -> int:
    """The orders the hub made for the session (a decision that gives the same order records none)."""
    [(count,)] = keys.rows("SELECT count(*) FROM hub.access_decision WHERE session_id = %s", session)
    return int(count)


def _keys(keys: Keys) -> tuple[str, str]:
    writer = keys.bill.scene.writer.id
    return limits.own_key(writer), limits.own_key(writer, FAMILY)


def test_the_keys_of_the_second_programs_own_records() -> None:
    owner = "0193002d-0000-7000-8000-000000000042"
    assert limits.own_key(owner) == f"own:{owner}"
    assert limits.own_key(owner, FAMILY) == f"own:openai:{owner}"
    assert limits.own_api_key(owner) == f"apikey:{owner}"
    assert limits.own_api_key(owner, FAMILY) == f"apikey:openai:{owner}"
    assert limits.owned(limits.own_key(owner)) == (None, owner)
    assert limits.owned(limits.own_key(owner, FAMILY)) == (FAMILY, owner)


def test_observations_and_successes_of_either_program_limit_only_its_own_record(keys: Keys) -> None:
    """A `429` of the second program's login counts into its own streak, its success ends only that streak, its
    `401` blocks only its own record - and the first program's streak and block stay its own, both ways."""
    meter = keys.bill.meter
    meter.subscribe(keys.bill.scene.writer)
    first, second = _keys(keys)
    _record(keys, "subscription")
    codex, claude, other = _pinned(keys, "subscription"), _claude(keys), _claude(keys)
    _wait(keys, 120)
    # two counted `429` each; the success of the second program's session ends its streak alone
    for session in (claude, claude, codex, codex):
        assert _observe(keys, session, "429") == ("ok", None)
    assert meter.usage(codex, keys.device, output_tokens=7) == ("ok", None)
    assert _effects(keys, codex) == ["counted", "counted", "success"]
    assert _effects(keys, claude) == ["counted", "counted"]
    # the first program's third `429` completes its streak: the success of the other program ended nothing of it
    assert _observe(keys, claude, "429") == ("ok", None)
    until = _now(keys) + limits.PROBE
    assert _held(keys, first) == [("exhausted", until, None)]
    assert _held(keys, second) == []
    # the second program's streak starts again after its success: one more `429` marks nothing
    assert _observe(keys, codex, "429") == ("ok", None)
    assert _held(keys, second) == []
    # its `401` blocks its own record only, and the session that runs on it keeps its order, as a first-program session
    # on its own subscription does (`_holds`, ADR-818 section 6): its runner continues it on the renewed record
    assert _observe(keys, codex, "401") == ("ok", None)
    assert _held(keys, second) == [("blocked", None, None)]
    assert _held(keys, first) == [("exhausted", until, None)]
    assert _current(keys, codex)[1:4] == ("subscription", "own", None)
    # another session of the second program is not placed on the refused record (ADR-818 amendment 2026-12-16): its
    # pinned combination has no record it could run on, and it fails visibly instead of with `401`
    fresh = _session(keys)
    keys.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " SELECT task_id, 'codex-app-server', %s, 'subscription', %s FROM hub.session WHERE id = %s",
        FAMILY,
        _now(keys),
        fresh,
    )
    unavailable = Order(reason=combinations.UNAVAILABLE, detail=combinations.CREDENTIAL)
    assert _decide(keys, fresh, _now(keys), applied=True) == unavailable
    # a `401` of the first program blocks the first program's record only
    assert _observe(keys, other, "401") == ("ok", None)
    assert [row[0] for row in _held(keys, first)] == ["exhausted", "blocked"]
    assert _held(keys, second) == [("blocked", None, None)]
    # a stored record of the second program ends its block alone; the first program's block holds
    renewed_before = {session: _renewed_rows(keys, session) for session in (codex, claude, other)}
    assert renewed_before == {codex: 0, claude: 0, other: 0}
    now = _wait(keys, 1)
    writer = UUID(keys.bill.scene.writer.id)
    left(
        keys, lambda connection, effects: pending.credential(connection, effects, writer, f"{FAMILY}_subscription", now)
    )
    assert _held(keys, second) == [("blocked", None, now)]
    assert _held(keys, first)[-1] == ("blocked", None, None)
    # the session kept its order through the block and runs on the stored record
    assert _current(keys, codex)[1:4] == ("subscription", "own", None)
    # it gets the hub's row for that, exactly once, as a first-program session does from its own stored record
    # (`occasions._renewed`, ADR-818 section 6); the first program's sessions get none from the second program's record
    renewed = {session: _renewed_rows(keys, session) for session in (codex, claude, other)}
    assert renewed == {codex: 1, claude: 0, other: 0}


@kinds.both
def test_a_pinned_session_is_held_on_its_providers_refusal_also_after_a_production_log_read(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, program: kinds.Program
) -> None:
    """`_holds` for a session pinned to a subscription while its provider refuses the record: its order is kept - also
    for a task that has read production logs (ADR-775 section 3 as amended on 2026-12-23: both families are permitted
    provider families). A family outside the list is left out, fail closed."""
    session, key, _other = _own(keys, program)
    now = _now(keys)
    _limit(keys, key, "blocked", session, at=now - timedelta(seconds=1))
    with keys.hub.pool.connection() as connection:
        facts = access.facts_of(connection, session, now, keys.hub.config.platform_root_key)
        assert facts is not None
        current = connection.execute(access.CURRENT, (facts.session,)).fetchone()
        assert current is not None
        none = Order(reason=access.UNAVAILABLE)

        def holds(read: access.Facts) -> bool:
            reader = access.Reader(connection, read, keys.hub.config.model_catalog, read.org)
            return access._holds(current, none, reader)

        assert holds(facts) is True
        assert holds(dataclasses.replace(facts, logs=True)) is True
        monkeypatch.setattr(combinations, "LOG_PROVIDERS", combinations.LOG_PROVIDERS - {PINS[program.kind][1]})
        # the list bars a family beside the registry's first one (`access._logs_bar`)
        assert holds(dataclasses.replace(facts, logs=True)) is (program.family is None)


@kinds.both
def test_a_runner_refusal_of_the_pinned_record_is_no_refusal_of_its_provider(
    keys: Keys, program: kinds.Program
) -> None:
    """A pinned session keeps its order only while its provider refuses the record (`401`/`403`, `_holds`): the
    runner's own refusal of the record on its device takes the access of the session that runs on it until the
    refusal ends, as before."""
    session, _key, _other = _own(keys, program)
    _wait(keys, 120)
    assert _refuse(keys, session) == ("ok", None)
    ends = _now(keys) + limits.RUNNER_REFUSED_TIME
    assert _current(keys, session)[1:4] == (None, None, None)
    assert _current(keys, session)[4] == {"until": format_time(ends), "dfx_choice": False}


def test_an_observation_changes_no_order_of_the_other_programs_session(keys: Keys) -> None:
    """One `429` of a first-program session is counted and changes none of its orders, as on the base; a streak of the
    second program's session marks only the family's own key used up, so it decides again for the pinned session and
    changes no order of the first program's session, which runs under the first program's key."""
    keys.bill.meter.subscribe(keys.bill.scene.writer)
    first, second = _keys(keys)
    _record(keys, "subscription")
    codex, claude = _pinned(keys, "subscription"), _claude(keys)
    _wait(keys, 120)
    made = _decisions(keys, claude)
    assert _observe(keys, claude, "429") == ("ok", None)
    assert _effects(keys, claude) == ["counted"]
    assert _decisions(keys, claude) == made
    for _ in range(limits.STREAK):
        assert _observe(keys, codex, "429") == ("ok", None)
    assert [row[0] for row in _held(keys, second)] == ["exhausted"]
    assert _held(keys, first) == []
    assert _decisions(keys, claude) == made


@kinds.both
def test_a_refusal_of_a_login_right_after_its_renewal_blocks_nothing(keys: Keys, program: kinds.Program) -> None:
    """The grace of an own subscription (`GRACE`): a `401` within it after the record was written is the refusal of
    the token its renewal revoked - judged by that record, never by the one of the other program."""
    session, key, other = _own(keys, program)
    _wait(keys, 120)
    written = "UPDATE hub.credential SET version = version + 1, updated_at = %s WHERE owner_id = %s AND kind = %s"
    writer = keys.bill.scene.writer.id
    keys.execute(written, _now(keys), writer, program.kind)
    assert _observe(keys, session, "401") == ("ok", None)
    assert _effects(keys, session) == ["none"]
    assert _held(keys, key) == []
    # the other program's record written just now does not shield this one: a later `401` blocks
    _wait(keys, 120)
    [apart] = [entry.kind for entry in kinds.PROGRAMS if entry != program]
    keys.execute(written, _now(keys), writer, apart)
    assert _observe(keys, session, "401") == ("ok", None)
    assert _held(keys, key) == [("blocked", None, None)]
    assert _held(keys, other) == []


@kinds.both
def test_the_grace_read_of_a_record_and_of_a_key_without_one(keys: Keys, program: kinds.Program) -> None:
    """`_renewed_since` beside the own keys: an access key that is a record's ID is judged by the write of that record
    (after `since`, not at it), and the key of a former token file (`operator:<label>`) has no record, so it was
    never renewed."""
    program.own(keys)
    [(record, written)] = keys.rows(
        "SELECT id::text, updated_at FROM hub.credential WHERE owner_id = %s AND kind = %s",
        keys.bill.scene.writer.id,
        program.kind,
    )
    assert limits.RECORD_RE.fullmatch(record)
    with keys.hub.pool.connection() as connection:
        assert limits._renewed_since(connection, record, written - timedelta(seconds=1)) is True
        assert limits._renewed_since(connection, record, written) is False
        assert limits._renewed_since(connection, f"{limits.OPERATOR}max-01", written - timedelta(days=1)) is False


@pytest.mark.parametrize("kind", ["subscription", "api_key"])
def test_a_runner_refusal_bars_only_the_refused_programs_own_step(keys: Keys, kind: str) -> None:
    """The runner's refusal of the second program's order is kept under its family's key, on that device: its own
    step is not usable there until the refusal ends, and the first program's own step stays usable - and a refusal of
    the first program's order leaves the second program's step as it is."""
    keys.bill.meter.subscribe(keys.bill.scene.writer)
    writer = keys.bill.scene.writer.id
    first = limits.own_key(writer)
    second = (limits.own_key if kind == "subscription" else limits.own_api_key)(writer, FAMILY)
    _record(keys, kind)
    codex, claude = _pinned(keys, kind), _claude(keys)
    # the first program's refusal: kept under its key, the second program's own step stays free
    assert _refuse(keys, claude) == ("ok", None)
    assert [row[0] for row in _held(keys, first)] == ["runner_refused"]
    assert _decide(keys, codex, _now(keys), again=True) == Order(kind, "own")
    # the second program's refusal: kept under its family's key alone
    assert _refuse(keys, codex) == ("ok", None)
    ends = _now(keys) + limits.RUNNER_REFUSED_TIME
    assert _held(keys, second) == [("runner_refused", ends, None)]
    assert [row[0] for row in _held(keys, first)] == ["runner_refused"]
    for other in (limits.own_api_key(writer), limits.own_key(writer, "google")):
        assert _held(keys, other) == []
    # the refused session waits until the refusal ends (decided again after the push), then runs on it again
    assert _current(keys, codex)[1] is None
    assert _current(keys, codex)[4] == {"until": format_time(ends), "dfx_choice": False}
    assert _decide(keys, codex, ends) == Order(kind, "own")
    # the first program's own step on the device is barred by its own refusal only, not by the second program's
    _wait(keys, limits.RUNNER_REFUSED_TIME.total_seconds() + 1)
    assert _decide(keys, claude, _now(keys)) == Order("subscription", "own")


DEFAULT = programs.FAMILY_DEFAULTS[FAMILY]
"""The model a session of the family runs when its task names none."""


@pytest.mark.parametrize("of", ["own", "organization"])
@pytest.mark.parametrize(
    ("named", "setting", "task", "ran"),
    [
        ({}, None, None, DEFAULT),
        ({}, kinds.SECOND.model, None, DEFAULT),
        ({}, None, kinds.SECOND.model, kinds.SECOND.model),
        ({"requested_model": kinds.SECOND.model}, None, DEFAULT, kinds.SECOND.model),
        ({"subagent_setting_model": kinds.SECOND.model}, None, DEFAULT, kinds.SECOND.model),
    ],
    ids=["no-model", "the-owners-default", "the-tasks-model", "the-requests-model", "the-setting-for-subagents"],
)
def test_a_refused_model_is_judged_by_the_model_the_device_runs(
    keys: Keys, named: dict[str, Any], setting: str | None, task: str | None, *, ran: str, of: str
) -> None:
    """A `refused_model` limit names the model the session ran, so the decision reads it for the model the hub sends to
    the device (`access.PROGRAM_MODELS`, `programs.session_model`): the one its request or its owner's setting for
    subagents names, else the task's, else the family's default, never the owner's default model. A limit of that model
    takes the own subscription - or the organization's - out for the session, and one of another model does not."""
    if of == "own":
        _record(keys, "subscription")
        key, order = _keys(keys)[1], Order("subscription", "own")
    else:
        key = kinds.SECOND.shared(keys)
        order = Order("subscription", SHARED, key)
    _settings(keys, "auto", setting)
    session = kinds.SECOND.session(keys, **named)
    _task(keys, session, model_id=task)
    now = _now(keys)
    assert _decide(keys, session, now, applied=True) == order
    [entry] = [item for item in keys.state(keys.device)["sessions"] if item["session_id"] == session]
    assert entry["program"]["model_id"] == ran
    at, until = now - timedelta(seconds=1), now + timedelta(hours=1)
    _limit(keys, key, "refused_model", session, at=at, until=until, model=REFUSED)
    assert _decide(keys, session, now, again=True) == order
    _limit(keys, key, "refused_model", session, at=at, until=until, model=ran)
    waits = _decide(keys, session, now, again=True)
    assert waits is not None
    assert (waits.kind, waits.source, waits.key, waits.wait_until) == (order.kind, order.source, order.key, until)


PINS = {kinds.FIRST.kind: ("claude-code", "claude"), kinds.SECOND.kind: ("codex-app-server", "openai")}
"""The agent program and family a task of each program's subscription is pinned to."""


def _access(keys: Keys, program: kinds.Program, of: str) -> tuple[str, Order]:
    """The one access a session of `program` gets at its start: the writer's own subscription or one of the
    organization; its limit key and the order that names it."""
    if of == "own":
        program.own(keys)
        return program.key(keys.bill.scene.writer.id), Order("subscription", "own")
    record = program.shared(keys, 20, 0)
    return record, Order("subscription", SHARED, record)


def _started(keys: Keys, program: kinds.Program) -> tuple[str, str]:
    """A task of the writer pinned to `program`'s subscription, created through the browser API with its first prompt,
    and its main session, which the scheduler's worker placed on the scene's device right after the answer; that
    placement decided its access (`agent_hub.sessions.lifecycle.place`). The device's runner carries the access orders
    out, runs both programs and the model a person chose for a task; the other scene device is offline. The task of the
    first program names its model, as a person does who chooses one."""
    desk = keys.bill.meter.desk
    keys.execute(
        "UPDATE hub.device SET features = features || ARRAY(SELECT f FROM unnest(%s::text[]) f"
        " WHERE NOT f = ANY(features)) WHERE id = %s",
        [MODEL_ACCESS_ORDER, AGENT_CODEX, TASK_MODEL],
        keys.device.id,
    )
    desk.offline(keys.issuer)
    desk.online(keys.device)
    agent, family = PINS[program.kind]
    pinned = {"agent_program": agent, "provider_family": family, "access_kind": "subscription"}
    chosen = {"model_id": program.model} if program.family is None else {}
    task, session = desk.started(program={**pinned, **chosen})
    return str(task), str(session)


def _ran(keys: Keys, program: kinds.Program, session: str) -> str:
    """The model the session runs: what a person chose for the task of the first program (`access.DECIDED_MODEL`; the
    next attempt, bound to nothing, runs it as well), else the one the device is told, its family's default."""
    if program.family is None:
        return program.model
    [entry] = [item for item in keys.state(keys.device)["sessions"] if item["session_id"] == session]
    assert entry["program"]["model_id"] == DEFAULT
    return str(DEFAULT)


def _attempt(keys: Keys, failed: str) -> str:
    """The hub's next attempt of the task of `failed` after its start failed, as the runner's report leaves it: the
    outbox applies `failed` with `agent_start_failed` (`agent_hub.sessions.transitions`), which plans and creates the
    attempt of the same task with its prompt (`agent_hub.sessions.recovery.planned`, `recovery.start`); the attempt
    waits unplaced for its backoff, and then the scheduler places it (`agent_hub.scheduler.reschedule`), whose
    placement decides its access (`agent_hub.sessions.lifecycle.place`)."""
    desk = keys.bill.meter.desk
    desk.walk(failed, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", device=keys.device)
    desk.transition(failed, "failed", "agent_start_failed", device=keys.device)
    [(attempt, number, device)] = keys.rows(
        "SELECT id::text, recovery_attempt, device_id FROM hub.session WHERE recovery_of = %s", failed
    )
    assert device is None
    _wait(keys, recovery.BACKOFF_SECONDS[number - 1] + 1)
    desk.online(keys.device)
    reschedule(keys.hub.app.state.hub, [UUID(desk.wg)])
    assert keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", attempt) == [(keys.device.id,)]
    return str(attempt)


def _task_switches(keys: Keys, task: str) -> list[tuple[Any, ...]]:
    """`(session, to_access, cause)` of every audit row `session.model_switched` of a task, in order."""
    return keys.rows(
        "SELECT session_id::text, detail->>'to_access', detail->>'cause' FROM hub.audit WHERE action = %s"
        " AND task_id = %s ORDER BY seq",
        moves.ACTION,
        task,
    )


@kinds.both
@pytest.mark.parametrize("of", ["own", "organization"])
def test_a_model_refused_at_the_start_of_a_session_is_judged_within_the_grace(
    keys: Keys, program: kinds.Program, of: str
) -> None:
    """Review 1 of #3768: within `limits.GRACE` of a session's first order every observation but a `401`/`403` was
    graced, so a model the provider refused at the session's start - exactly the failed start of a program on a
    subscription - made no `refused_model` limit, the task showed no wait, and the next attempt ran the same model
    again. A session that ran on no other access before is judged at once for its model as for its credential
    (`limits.FIRST_PLACEMENT_FACTS`): the limit holds for the model it ran, the session waits for its end, and the hub's
    next attempt after the failed start (`agent_hub.sessions.recovery`) is not ordered to run that model on that access
    but waits as well."""
    key, order = _access(keys, program, of)
    if program.family is None:
        _settings(keys, "subscription")  # the first program's session waits for a subscription
    _wait(keys, 120)  # the records were written long before: no renewal race
    task, session = _started(keys, program)
    assert _current(keys, session)[1:4] == (order.kind, order.source, order.key)
    ran = _ran(keys, program, session)
    _wait(keys, 5)  # well within the grace of the first order
    assert _observe(keys, session, "model_not_in_plan", model=ran) == ("ok", None)
    until = _now(keys) + limits.REFUSED_MODEL_TIME
    assert _effects(keys, session) == ["refused_model"]
    assert _held(keys, key) == [("refused_model", until, None)]
    # the hub decided again for the session at once (`outbox._again`): it waits for the end of the refusal
    assert _current(keys, session)[4]["until"] == format_time(until)
    # and the task shows why, the same for the owner's own subscription as for the organization's, and the same as for
    # the first program (amendment of 2026-12-28): the model is refused - not a used-up subscription with a release
    label = "subscription" if of == "own" else access.OPERATOR
    assert _current(keys, session)[5]["former"] == {"access": label, "why": "model", "until": None}
    assert _model_unavailable(keys, session) == [(label, None, "model_unavailable")]
    waits = _decide(keys, session, _now(keys), again=True)
    assert waits is not None
    assert (waits.kind, waits.source, waits.key, waits.wait_until) == (order.kind, order.source, order.key, until)
    # the hub's attempt after the failed start runs the same model of the same task: it waits too, never runs it there
    attempt = _attempt(keys, session)
    retried = _decide(keys, attempt, _now(keys), again=True)
    assert retried is not None
    assert (retried.kind, retried.source, retried.key, retried.wait_until) == (
        order.kind,
        order.source,
        order.key,
        until,
    )
    # the task named the refusal with the failed session's wait already: the attempt's wait adds no second line
    assert _task_switches(keys, task) == [(session, label, "model_unavailable")]
    # a session that moved from another access keeps the grace for a refusal of its model (`Observed.before`)
    with keys.hub.pool.connection() as connection:
        seen = limits.Observed(
            UUID(attempt),
            1,
            UUID(keys.org),
            UUID(keys.device.id),
            key,
            limits.MODEL_NOT_IN_PLAN,
            ran,
            _now(keys),
            _now(keys) - timedelta(seconds=5),
        )
        assert limits._judge(seen, connection, _now(keys)) == (limits.GRACED, None)
        first = dataclasses.replace(seen, before=False)
        refused = limits._judge(first, connection, _now(keys))
        assert refused == (limits.REFUSED_MODEL, _now(keys) + limits.REFUSED_MODEL_TIME)


@kinds.both
@pytest.mark.parametrize("of", ["own", "organization"])
def test_a_start_that_failed_before_its_model_was_refused_shows_the_refusal_on_the_next_attempt(
    keys: Keys, program: kinds.Program, of: str
) -> None:
    """Review 2 of #3784: the runner reported the failed start before the relay's refusal of the session's model reached
    the hub. The refusal made its `refused_model` limit, but the failed session was no longer live, so the decision
    made again for the sessions on that access left it out (`limits.sessions_on`); the hub's attempt after the failed
    start then waited on the refused access as its first order, which has no former order to carry the reason, and the
    task showed neither the reason nor the event `model_unavailable`. The placement of the attempt now writes that
    event of its first wait on an access refusing its model (`access._first_wait`), the same for both agent programs and
    for the owner's own subscription as for the organization's, and the task's read serves it; a further attempt that
    waits for the same refusal writes no second one."""
    key, order = _access(keys, program, of)
    if program.family is None:
        _settings(keys, "subscription")  # the first program's session waits for a subscription
    _wait(keys, 120)  # the records were written long before: no renewal race
    task, session = _started(keys, program)
    assert _current(keys, session)[1:4] == (order.kind, order.source, order.key)
    ran = _ran(keys, program, session)
    # the start fails, and the hub creates its next attempt, waiting for its backoff, before the refusal arrives
    desk = keys.bill.meter.desk
    desk.walk(session, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", device=keys.device)
    desk.transition(session, "failed", "agent_start_failed", device=keys.device)
    _wait(keys, 1)
    assert _observe(keys, session, "model_not_in_plan", model=ran) == ("ok", None)
    until = _now(keys) + limits.REFUSED_MODEL_TIME
    assert _held(keys, key) == [("refused_model", until, None)]
    # the failed session is decided no more: it names nothing on the task
    assert _model_unavailable(keys, session) == []
    assert _task_switches(keys, task) == []
    # the attempt the failure created is placed after its backoff and waits on the refused access for the end of the
    # refusal, its first order
    [(created,)] = keys.rows("SELECT id::text FROM hub.session WHERE recovery_of = %s", session)
    _wait(keys, recovery.BACKOFF_SECONDS[0] + 1)
    desk.online(keys.device)
    reschedule(keys.hub.app.state.hub, [UUID(desk.wg)])
    attempt = str(created)
    assert keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", attempt) == [(keys.device.id,)]
    current = _current(keys, attempt)
    assert current[1:4] == (order.kind, order.source, order.key)
    assert current[4]["until"] == format_time(until)
    assert current[5] == {"trigger": "start", "reason": None}
    # the task names the refused model as for a session that ran on the access (`moves.stayed`), once
    label = "subscription" if of == "own" else access.OPERATOR
    assert _model_unavailable(keys, attempt) == [(label, None, "model_unavailable")]
    assert _task_switches(keys, task) == [(attempt, label, "model_unavailable")]
    response = keys.bill.scene.writer.browser.get(f"/v1/tasks/{task}")
    assert response.status_code == 200, response.text
    shown = response.json()["model_switch"]
    assert (shown["session_id"], shown["from_access"], shown["to_access"], shown["cause"], shown["until"]) == (
        attempt,
        label,
        label,
        "model_unavailable",
        None,
    )
    # the attempt fails to start as well while the refusal holds: the next attempt waits for the same refusal, and the
    # task's line stays the one it has
    following = _attempt(keys, attempt)
    assert _current(keys, following)[4]["until"] == format_time(until)
    assert _model_unavailable(keys, following) == []
    assert _task_switches(keys, task) == [(attempt, label, "model_unavailable")]


def test_the_second_programs_own_step_reads_the_limits_of_its_record(keys: Keys) -> None:
    """`own_step` with the limits the hub keeps of the second program's subscription: used up until the end of a
    streak mark or of a refused model (for the session's model), refused for the session that runs on it while its
    provider refuses it, with the release it has besides that - and none of the first program's limits counts. The
    session that runs on the refused record keeps its order exactly as a first-program session on its own
    subscription does under the same limits (`_holds`, ADR-818 section 6)."""
    keys.bill.meter.subscribe(keys.bill.scene.writer)
    first, second = _keys(keys)
    _record(keys, "subscription")
    codex, claude = _pinned(keys, "subscription"), _claude(keys)
    now = _now(keys)
    soon, later = now + timedelta(minutes=5), now + timedelta(minutes=10)
    # the first program's limits mean nothing for it
    for kind, until in (("blocked", None), ("exhausted", later)):
        _limit(keys, first, kind, codex, at=now - timedelta(seconds=1), until=until)
    assert _decide(keys, codex, now, again=True) == Order("subscription", "own")
    # a refused model of another model means nothing; a streak mark uses it up until its end
    _limit(keys, second, "refused_model", codex, at=now - timedelta(seconds=1), until=later, model=REFUSED)
    _limit(keys, second, "exhausted", codex, at=now - timedelta(seconds=1), until=soon)
    with keys.hub.pool.connection() as connection:
        facts = access.facts_of(connection, codex, now, keys.hub.config.platform_root_key)
        assert facts is not None
        assert facts.model != REFUSED
        assert access.own_step(connection, facts, "subscription") == access.Step(access.USED_UP, until=soon)
        # the session's own model is refused until later besides: the state of the whole subscription counts first
        found = access.own_step(connection, dataclasses.replace(facts, model=REFUSED), "subscription", REFUSED)
        assert found == access.Step(access.USED_UP, until=soon)
        # a block of its provider: refused, with the release besides it
        _limit(keys, second, "blocked", codex, at=now - timedelta(seconds=1))
        assert access.own_step(connection, facts, "subscription") == access.Step(
            access.REFUSED, until=soon, why=access.BLOCKED
        )
    # the session that runs on it keeps its order, as the first program's session does while its own record is
    # refused by its provider with a mark besides it (the first program's limits above): its runner continues it on
    # the renewed record - no wait, no other access, and the stored order stays as it was
    for session in (codex, claude):
        made = _decisions(keys, session)
        assert _decide(keys, session, now, again=True) == Order("subscription", "own")
        assert _current(keys, session)[1:5] == ("subscription", "own", None, None)
        assert _decisions(keys, session) == made
    # a new session is not placed on the refused record, nor waits on it (ADR-818 amendment 2026-12-16): its pinned
    # combination has no record it could run on
    fresh = _session(keys)
    keys.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " SELECT task_id, 'codex-app-server', %s, 'subscription', %s FROM hub.session WHERE id = %s",
        FAMILY,
        now,
        fresh,
    )
    unavailable = Order(reason=combinations.UNAVAILABLE, detail=combinations.CREDENTIAL)
    assert _decide(keys, fresh, now, applied=True) == unavailable
