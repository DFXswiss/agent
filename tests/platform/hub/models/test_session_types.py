"""U-HUB-models (ADR-1027 section 13, ADR-544 "Both agent programs", ADR-320 section 1): every session type runs on the
first and on the second agent program.

A window of the agent tool, a task handled by an orchestrator session and the hosted orchestrator are created with the
same requests for both programs, placed only on a device that runs the type on the program
(`agent_hub.agents.session_types`, `agent_hub.scheduler.load.with_type`), and the hosted orchestrator walks the
subscriptions of its program in an organization of its owner (`agent_hub.models.access`). The third program runs none of
the three."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import combinations, pinning, session_types
from agent_hub.agents.combinations import ALLOWED
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import AGENT_CODEX, MODEL_ACCESS_ORDER, PROGRAM_RECORDS, PROGRAM_SESSIONS
from agent_hub.errors import HubError
from agent_hub.models import access
from agent_hub.models.access import SHARED, Order
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.scheduler import load, reschedule, settings
from agent_hub.sessions import model_kinds, model_retry, recovery, retry, rows
from agent_hub.sessions.taskstate import lock_task
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    DEEPSEEK,
    LATER,
    T0,
    _decide,
    _further,
    _limit,
    _private_org,
    _read,
    _session,
    _task,
    org_credential,
)
from tests.platform.hub.models.test_pinned import (
    CLAUDE_KEY,
    CODEX_KEY,
    CODEX_LOGIN,
    GOOGLE_KEY,
    ROLE_MODEL,
    _creator,
    _desk,
    _obeying,
    _put,
    _record,
)
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions
from tests.platform.hub.models.test_review_child import ASTRA
from tests.platform.hub.models.test_review_child_org import _holds_key, _org_record
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.scheduler import access_cases
from tests.platform.hub.usage.support import window

CLAUDE_LOGIN = {"agent_program": "claude-code", "provider_family": "claude", "access_kind": "subscription"}
BOTH = pytest.mark.parametrize("named", [CLAUDE_LOGIN, CODEX_LOGIN], ids=["first", "second"])


def _window(keys: Keys, **extra: Any) -> Any:
    """`POST /v1/tasks` of `window new`: only the `task.meta` and `start`."""
    desk, writer, task = _desk(keys), keys.bill.scene.writer, new_id()
    events = desk.task_events(writer, task)[:1]
    return writer.browser.post(
        "/v1/tasks", json={"task_id": task, "wg_id": desk.wg, "events": events, "start": True, **extra}
    )


def _program(combination: dict[str, Any]) -> dict[str, Any]:
    return {name: combination[name] for name in combinations.FIELDS}


def _requested(named: dict[str, str]) -> pinning.Requested:
    return pinning.Requested(dict(named), frozenset(named))


@BOTH
def test_a_window_of_the_agent_tool_runs_on_either_program(keys: Keys, named: dict[str, str]) -> None:
    """A window (`start`, E-56, ADR-544) takes the program its request names and a workgroup default of it; the third
    program has no terminal - naming it is `409 combination_unavailable` with the reason `terminal_window`, an unknown
    program `400` at `/agent_program` -, and a default of the third program gives it the first program."""
    opened = _window(keys, **named)
    assert opened.status_code == 200, opened.text
    assert _program(opened.json()["task"]["combination"]) == named
    assert _put(keys, named).status_code == 200
    inherited = _window(keys)
    assert inherited.status_code == 200, inherited.text
    assert _program(inherited.json()["task"]["combination"]) == named
    refused = _window(keys, **GOOGLE_KEY)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"] == "combination_unavailable"
    assert refused.json()["detail"] == {"reason": pinning.TERMINAL_WINDOW}
    assert _put(keys, GOOGLE_KEY).status_code == 200
    third = _window(keys)
    assert _program(third.json()["task"]["combination"]) == CLAUDE_LOGIN
    hub, wg, catalog = keys.hub, UUID(_desk(keys).wg), keys.hub.config.model_catalog
    unknown = _requested({**named, "agent_program": "x"})
    with hub.pool.connection() as connection, pytest.raises(HubError) as error:
        pinning.for_new_task(connection, wg, unknown, None, catalog, creator=_creator(keys), window=True)
    assert (error.value.code, error.value.detail) == ("request_invalid", {"pointers": ["/agent_program"]})


@BOTH
def test_a_window_takes_the_role_model_of_its_handling_where_its_program_allows_it(
    keys: Keys, named: dict[str, str]
) -> None:
    """A window starts its agent now, so it takes the organization's role model as the hub's preference (ADR-1012
    section 7 (a) and (c)); one of the other program's family leaves it without a model."""
    own, other = (ASTRA, ROLE_MODEL) if named is CODEX_LOGIN else (ROLE_MODEL, ASTRA)
    keys.execute(
        "INSERT INTO hub.org_task_handling (org_id, orchestrator_model, executor_model, session_model,"
        " default_handling, set_by, set_at) VALUES (%s, %s, %s, %s, 'session', %s, %s)",
        keys.org, other, other, own, keys.bill.scene.admin.id, T0,
    )  # fmt: skip
    for handling, model in (("session", own), ("orchestrator", None)):
        opened = _window(keys, handling=handling, **named)
        assert opened.status_code == 200, opened.text
        task = opened.json()["task"]
        assert task["combination"] == {**named, "model_id": model}
        assert keys.rows("SELECT handling, model_id, model_by_role FROM hub.task WHERE id = %s", task["task_id"]) == [
            (handling, model, model is not None)
        ]


def _changes(keys: Keys) -> dict[str, Any]:
    """`guest_change` of each session of the scene's device in `GET /v1/device/state` (None: left out)."""
    return {item["session_id"]: item.get("guest_change") for item in keys.state(keys.device)["sessions"]}


@BOTH
def test_a_window_is_placed_only_where_its_program_has_a_terminal(keys: Keys, named: dict[str, str]) -> None:
    """The first program's window starts on every device that runs it; the second program's waits with
    `combination_unavailable` until a device announced `program.sessions`, and the device state then names the guest
    change its VM must hold - until a prompt of the platform makes it an ordinary session."""
    desk, second = _desk(keys), named is CODEX_LOGIN
    _obeying(keys, AGENT_CODEX)
    desk.offline(keys.issuer)
    assert _put(keys, named).status_code == 200
    _record(keys, keys.bill.scene.writer.id, "openai_subscription" if second else "claude_subscription")
    body = _window(keys).json()
    task, session = body["task"]["task_id"], body["session"]["session_id"]
    where = "SELECT device_id::text FROM hub.session WHERE id = %s"
    with keys.hub.pool.connection() as connection:
        found = load.inputs(connection, desk.wg, keys.hub.clock(), 60, task=task)
    if second:
        assert (found.candidates, found.runtime) == ([], PROGRAM_SESSIONS)
        assert desk.task(task)["state_reason"] == "combination_unavailable"
        assert keys.rows(where, session) == [(None,)]
        assert reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)]) == 0
        # an ordinary task of the program needs no more than the program's runtime
        _other, ordinary = desk.started()
        assert keys.rows(where, ordinary) == [(keys.device.id,)]
        _obeying(keys, AGENT_CODEX, PROGRAM_SESSIONS)
        assert reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)]) == 1
        assert _changes(keys)[ordinary] is None
    else:
        assert [item.device_id for item in found.candidates if item.online] == [keys.device.id]
    assert keys.rows(where, session) == [(keys.device.id,)]
    assert _changes(keys)[session] == (session_types.CHANGE if second else None)
    assert desk.prompt(keys.bill.scene.writer, task).status_code == 200
    assert _changes(keys)[session] is None


def test_only_a_main_session_of_the_second_program_is_asked_for_its_type(keys: Keys) -> None:
    """`with_type`: a session without a candidate, or without a task, reads no type; without the program's runtime that
    feature is the one that is missing."""
    desk = _desk(keys)
    _obeying(keys)
    desk.offline(keys.issuer)
    with keys.hub.pool.connection() as connection:
        found = [item for item in load.candidates(connection, desk.wg, keys.hub.clock(), 60) if item.online]
        assert [item.device_id for item in found] == [keys.device.id]
        assert load.with_type(connection, [], AGENT_CODEX, new_id()) == ([], None)
        assert load.with_type(connection, found, AGENT_CODEX, new_id()) == ([], AGENT_CODEX)
        assert load.with_type(connection, found, None, new_id()) == (found, None)
        connection.execute(
            "UPDATE hub.device SET features = %s WHERE id = %s", ([MODEL_ACCESS_ORDER, AGENT_CODEX], keys.device.id)
        )
        kept = load.with_runtime(connection, found, AGENT_CODEX)
        assert [item.device_id for item in kept] == [keys.device.id]
        assert load.with_type(connection, found, AGENT_CODEX, None) == (kept, None)
        assert session_types.types(connection, []) == {}


@BOTH
def test_a_task_handled_by_an_orchestrator_session_runs_on_either_program(keys: Keys, named: dict[str, str]) -> None:
    """The program such a task names, or a workgroup default of it (`limited`); the third program is `400
    request_invalid` at `/agent_program` - no `terminal_window`, it is no window - and its default gives the first."""
    hub, wg, catalog, creator = keys.hub, UUID(keys.bill.scene.wg), keys.hub.config.model_catalog, _creator(keys)
    pin = combinations.find(*named.values())
    with hub.pool.connection() as connection:
        found = pinning.for_new_task(connection, wg, _requested(named), None, catalog, creator=creator, limited=True)
        assert found == (pin, None)
        assert _put(keys, named).status_code == 200
        found = pinning.for_new_task(connection, wg, pinning.NONE, None, catalog, creator=creator, limited=True)
        assert found == (pin, None)
        with pytest.raises(HubError) as error:
            pinning.for_new_task(connection, wg, _requested(GOOGLE_KEY), None, catalog, creator=creator, limited=True)
        assert (error.value.code, error.value.detail) == ("request_invalid", {"pointers": ["/agent_program"]})
        assert _put(keys, GOOGLE_KEY).status_code == 200
        found = pinning.for_new_task(connection, wg, pinning.NONE, None, catalog, creator=creator, limited=True)
        assert found == (ALLOWED[0], None)


def _hosted(
    keys: Keys, requested: pinning.Requested = pinning.NONE, model: str | None = None, now: datetime | None = T0
) -> Any:
    """`(combination, model)` of a new hosted orchestrator of the scene's writer, asked for at `now`."""
    wg, catalog, creator = UUID(keys.bill.scene.wg), keys.hub.config.model_catalog, replace(_creator(keys), now=now)
    with keys.hub.pool.connection() as connection:
        return pinning.for_new_task(connection, wg, requested, model, catalog, creator=creator, orchestrator=True)


@BOTH
def test_the_hosted_orchestrator_takes_the_program_it_names_on_a_subscription(
    keys: Keys, named: dict[str, str]
) -> None:
    """Either program with the access kind `subscription`; another kind is refused at `/access_kind`, the third program
    at `/agent_program`."""
    assert _hosted(keys, _requested(named)) == (combinations.find(*named.values()), None)
    key = {**named, "access_kind": "api_key"}
    for refused, pointer in ((key, "/access_kind"), (GOOGLE_KEY, "/agent_program")):
        with pytest.raises(HubError) as error:
            _hosted(keys, _requested(refused))
        assert (error.value.code, error.value.detail) == ("request_invalid", {"pointers": [pointer]})


CHOSEN = {False: (None, None), True: (pinning.SECOND, None)}
"""What a hosted orchestrator the hub chose the program for gets, by whether that is the second one: the first program
needs no pin (`pinning._hosted`)."""
EITHER = pytest.mark.parametrize("second", [False, True], ids=["first", "second"])
USED_UP = window("five_hour", 100, format_time(LATER))


def _subscription(
    keys: Keys, second: bool, used: float | None = None, resets: datetime = LATER, *, forged: bool = False
) -> str:
    """A subscription of either program that serves the scene's organization on its device, its five-hour window `used`
    percent full until `resets` (None: never read); `forged`: signed with a stranger's key."""
    windows = [window("five_hour", used or 0, format_time(resets)), window("seven_day", 0, format_time(LATER))]
    if not second:
        return _further(keys, keys.bill.scene.writer.id, windows=None if used is None else windows, forged=forged)
    record = org_credential(keys, _desk(keys).org, "openai_subscription", primary=True, forged=forged)
    _obeying(keys, AGENT_CODEX, PROGRAM_SESSIONS)
    _holds_key(keys)
    if used is not None:
        _read(keys, record, keys.org, windows, T0)
    return record


@BOTH
def test_a_hosted_orchestrator_takes_a_default_of_either_program_and_the_program_of_its_model(
    keys: Keys, named: dict[str, str]
) -> None:
    """A workgroup default that is a subscription of either program holds whatever is free, with its model; another
    default says nothing here. A named model decides the program without such a default."""
    second = named is CODEX_LOGIN
    _subscription(keys, second, 90)
    _subscription(keys, not second, 10)
    for other in (CLAUDE_KEY, CODEX_KEY):
        assert _put(keys, other).status_code == 200
        assert _hosted(keys) == CHOSEN[not second]
    assert _hosted(keys, model=DEEPSEEK) == (None, DEEPSEEK)
    assert _hosted(keys, model=ASTRA) == (pinning.SECOND, ASTRA)
    model = ASTRA if second else None
    assert _put(keys, {**named, "model_id": model} if second else named).status_code == 200
    assert _hosted(keys) == (combinations.find(*named.values()), model)
    with pytest.raises(HubError) as error:
        _hosted(keys, model=DEEPSEEK if second else ASTRA)
    assert (error.value.code, error.value.detail) == ("request_invalid", {"pointers": ["/model_id"]})


@EITHER
def test_the_freer_program_serves_a_hosted_orchestrator_nobody_chose_one_for(keys: Keys, second: bool) -> None:
    """Without any subscription nothing is pinned; the only program with one serves, with a device for it or without;
    of both the one with the higher selection figure, and one that is used up yields."""
    assert _hosted(keys) == _hosted(keys, now=None) == (None, None)
    freer = _subscription(keys, second, 20)
    assert _hosted(keys) == CHOSEN[second]
    _subscription(keys, not second, 60)
    assert _hosted(keys) == CHOSEN[second]
    keys.execute(
        "UPDATE hub.subscription_quota SET windows = %s WHERE credential_id = %s",
        json.dumps([USED_UP]),
        freer,
    )
    assert _hosted(keys) == CHOSEN[not second]


@EITHER
def test_while_no_subscription_is_free_the_one_released_first_serves_a_hosted_orchestrator(
    keys: Keys, second: bool
) -> None:
    """The release is the one the platform names for a subscription (`quotas.subscription_state`): the last of its
    used-up windows and of its limit, also while the runner of every device refused it. An unknown one comes after every
    known one; with equal ones, and with nothing to wait for, the first program stays."""
    sooner = _subscription(keys, second, 100, T0 + timedelta(hours=1))
    later = _subscription(keys, not second, 100, T0 + timedelta(hours=2))
    assert _hosted(keys) == CHOSEN[second]
    session = _session(keys)
    _limit(keys, sooner, "exhausted", session, until=T0 + timedelta(hours=3))
    assert _hosted(keys) == CHOSEN[not second]
    keys.execute("UPDATE hub.access_limit SET ended_at = at")
    assert _hosted(keys) == CHOSEN[second]
    for device in (keys.device, keys.issuer):
        _limit(keys, sooner, "runner_refused", session, until=LATER, device_id=device.id)
    assert _hosted(keys) == CHOSEN[second]
    keys.execute(
        "UPDATE hub.subscription_quota SET windows = %s WHERE credential_id = %s",
        json.dumps([window("five_hour", 100)]),
        sooner,
    )
    assert _hosted(keys) == CHOSEN[not second]
    keys.execute("UPDATE hub.subscription_quota SET windows = %s", json.dumps([USED_UP]))
    assert _hosted(keys) == CHOSEN[False]
    for record in (sooner, later):
        _limit(keys, record, "blocked", session)
    assert _hosted(keys) == CHOSEN[False]


@EITHER
@pytest.mark.parametrize("why", ["blocked", "exhausted", "deferred", "runner_refused", "login", "probation"])
def test_a_freer_subscription_that_cannot_serve_now_yields_to_the_other_program(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, second: bool, why: str
) -> None:
    freer, session = _subscription(keys, second, 0), _session(keys)
    _subscription(keys, not second, 60)
    assert _hosted(keys) == CHOSEN[second]
    if why == "login":
        keys.execute(
            "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
            " SELECT id, owner_id, 'token_refused', 'human_check', %s, %s, %s FROM hub.credential WHERE id = %s",
            T0, T0, keys.device.id, freer,
        )  # fmt: skip
    elif why == "probation":

        def placed(_connection: Any, _session: Any, asked: Sequence[str], _since: Any) -> dict[str, access.Live]:
            return {key: access.Live(1, T0 if key == freer else None) for key in asked}

        monkeypatch.setattr(access, "placements", placed)
    else:
        for device in (keys.device, keys.issuer) if why == "runner_refused" else (keys.device,):
            _limit(keys, freer, why, session, until=LATER, device_id=device.id)
    assert _hosted(keys) == CHOSEN[not second]


@EITHER
def test_a_subscription_the_hub_did_not_verify_never_brings_its_program(keys: Keys, second: bool) -> None:
    """The walk places no session on a record of either program that another key signed, so it does not count here."""
    _subscription(keys, second, 0, forged=True)
    assert _hosted(keys) == (None, None)
    _subscription(keys, not second, 60)
    assert _hosted(keys) == CHOSEN[not second]


@EITHER
def test_a_program_no_device_can_run_for_the_hosted_orchestrator_yields_to_the_other(keys: Keys, second: bool) -> None:
    """While no device of the workgroup can run either, the program with a subscription is taken all the same: the task
    waits for a device. The second program needs its runtime, its session types and the organization's key there, a
    further login of it one feature more, as the walk asks for. The grant of the operator's subscriptions alone is none:
    a token file of a platform device serves no session (ADR-538)."""
    free = _subscription(keys, second, 0)
    other = _subscription(keys, not second, 60)
    login = free if second else other
    _obeying(keys, AGENT_CODEX)
    assert _hosted(keys) == CHOSEN[False]
    keys.execute("UPDATE hub.credential SET is_primary = false WHERE id = %s", login)
    _obeying(keys, AGENT_CODEX, PROGRAM_SESSIONS)
    assert _hosted(keys) == CHOSEN[False]
    _obeying(keys, AGENT_CODEX, PROGRAM_SESSIONS, PROGRAM_RECORDS)
    assert _hosted(keys) == CHOSEN[second]
    _obeying(keys, AGENT_CODEX)
    keys.execute("DELETE FROM hub.subscription_use")
    assert _hosted(keys) == CHOSEN[True]
    keys.bill.platform(keys.device)
    _grant_operator_subscriptions(keys)
    assert _hosted(keys) == CHOSEN[True]


@BOTH
def test_the_hosted_orchestrator_walks_its_programs_subscriptions_of_an_organization_of_its_owner(
    keys: Keys, named: dict[str, str]
) -> None:
    """The subscriptions an organization of its owner holds serve the hosted orchestrator of either program, never the
    owner's own access; only the main session of the built-in profile in the owner's private organization takes them."""
    writer, second = keys.bill.scene.writer.id, named is CODEX_LOGIN
    device = keys.bill.platform(keys.device)
    private = _private_org(keys, device)
    _record(keys, writer, "openai_subscription" if second else "claude_subscription")
    profile = json.dumps(BUILTIN[ORCHESTRATOR].as_json())
    session = _session(keys, device, org_id=private)
    _task(keys, session, org_id=private, agent_profile=profile)
    [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", session)
    if second:
        with keys.hub.pool.connection() as connection:
            pinning.store(connection, task, pinning.SECOND, T0)
            assert session_types.types(connection, [task]) == {str(task): session_types.HOSTED}
    # no organization of the owner has a subscription of the program for the device: the walk of every session
    assert _decide(keys, session, T0) == Order("subscription", "own")
    if second:
        record = _org_record(keys)
        assert _decide(keys, session, T0) == Order("subscription", "own")  # the device does not hold its key
        _holds_key(keys)
    else:
        record = _further(keys, writer, 20)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    [row] = keys.rows(
        "SELECT org_id::text FROM hub.access_decision WHERE session_id = %s AND chosen = %s", session, record
    )
    assert row == (private,)  # the decision belongs to the session's own organization
    # the provider refuses the record: the own access is still never taken
    at = keys.hub.clock()
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, 'exhausted', %s, %s + interval '1 hour', %s, %s, %s, %s)",
        new_id(), record, at, at, _desk(keys).org, session, device.id, at,
    )  # fmt: skip
    waiting = _decide(keys, session, at)
    assert waiting is not None
    assert (waiting.source, waiting.wait_until is not None) == (SHARED, True)
    keys.execute("UPDATE hub.access_limit SET ended_at = at WHERE access_key = %s", record)
    # another profile of the same task is no hosted orchestrator
    other = json.dumps({**BUILTIN[ORCHESTRATOR].as_json(), "name": "review"})
    _task(keys, session, agent_profile=other)
    assert _decide(keys, session, T0) == Order("subscription", "own")


@BOTH
def test_a_hosted_orchestrator_without_an_access_counts_the_subscriptions_that_serve_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, named: dict[str, str]
) -> None:
    """The restart after a login and the platform's own attempt judge a failed hosted orchestrator by the rule of its
    access decision (`access.pool_org`): the subscriptions of the organization that serves it, never its owner's own
    access then; while none serves it, the own access as for every session."""
    settings.bind(keys.hub.config)
    writer, second = keys.bill.scene.writer.id, named is CODEX_LOGIN
    device, case = keys.bill.platform(keys.device), access_cases.SECOND if second else access_cases.FIRST_SUBSCRIPTION
    private = _private_org(keys, device)
    session = _session(keys, device, org_id=private, state="failed", state_reason=case.reason)
    _task(keys, session, org_id=private, agent_profile=json.dumps(BUILTIN[ORCHESTRATOR].as_json()))
    [(task, created)] = keys.rows("SELECT task_id, created_at FROM hub.session WHERE id = %s", session)
    if second:
        with keys.hub.pool.connection() as connection:
            pinning.store(connection, task, pinning.SECOND, T0)
    access_cases.lacking(_desk(keys), case, session)
    failed, attempt = UUID(session), object()
    monkeypatch.setattr(retry, "planned", lambda *_args: attempt)

    def judged() -> tuple[dict[UUID, bool], bool, bool, bool]:
        """`model_kinds.pooled`, the platform's own attempt, the one after the failure and the one after a login."""
        with keys.hub.pool.connection() as connection, connection.transaction():
            row = lock_task(connection, task)
            assert row is not None
            facts = dict(model_kinds.facts_of(connection, failed, case.reason))
            return (
                model_kinds.pooled(connection, {failed: facts}),
                recovery._model_credential(connection, row, failed, case.reason),
                model_retry.planned(connection, row, failed, case.reason, keys.hub.clock()) is attempt,
                model_retry._served(connection, failed, facts, frozenset({case.kind})),
            )

    def stored(record: str, minutes: int) -> None:
        at = created + timedelta(minutes=minutes)
        keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", at, record)

    assert judged() == ({}, False, False, True)
    _record(keys, writer, case.kind)
    [(own,)] = keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s AND is_primary", writer)
    stored(own, 1)
    assert judged() == ({}, True, True, True)
    record = _org_record(keys) if second else _further(keys, writer, 20)
    _holds_key(keys)
    stored(record, -1)
    assert judged() == ({failed: True}, True, False, False)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", own)
    stored(record, 1)
    assert judged() == ({failed: True}, True, True, True)
    # a record whose use names the organization no more serves it no more, whoever owns it (`shared.SERVES_OWNER`)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", record)
    assert judged() == ({}, False, False, True)


@BOTH
def test_the_row_of_a_hosted_orchestrator_without_an_access_names_the_organization_that_serves_it(
    keys: Keys, named: dict[str, str]
) -> None:
    """The access decision keeps the organization for the hub alone: the task row tells it while the task failed for
    want of an access, and the order of the runner never names it."""
    settings.bind(keys.hub.config)
    writer, second = keys.bill.scene.writer.id, named is CODEX_LOGIN
    device, case = keys.bill.platform(keys.device), access_cases.SECOND if second else access_cases.FIRST_SUBSCRIPTION
    private = _private_org(keys, device)
    session = _session(keys, device, org_id=private)
    _task(keys, session, org_id=private, agent_profile=json.dumps(BUILTIN[ORCHESTRATOR].as_json()))
    [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", session)
    if second:
        with keys.hub.pool.connection() as connection:
            pinning.store(connection, task, pinning.SECOND, T0)

    def told(state: str, reason: str | None) -> str | None:
        _task(keys, session, state=state, state_reason=reason)
        with keys.hub.pool.connection() as connection:
            [order] = access.orders(connection, [session]).values()
            assert access.POOL not in order["cause"]
            row = rows.task_json(connection, task)
        assert row is not None
        return row.get("serving_org_id")

    _decide(keys, session, T0)
    assert told("failed", case.reason) is None  # no organization serves it
    if second:
        _org_record(keys)
        _holds_key(keys)
    else:
        _further(keys, writer, 20)
    _decide(keys, session, T0)
    assert told("failed", case.reason) == _desk(keys).org
    assert told("failed", "oom") is None
    assert told("working", None) is None
    _task(keys, session, agent_profile=json.dumps({**BUILTIN[ORCHESTRATOR].as_json(), "name": "review"}))
    assert told("failed", case.reason) is None
