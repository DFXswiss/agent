"""U-HUB-models (ADR-1027 section 13, ADR-544 "Both agent programs", ADR-320 section 1): every session type runs on the
first and on the second agent program.

A window of the agent tool, a task handled by an orchestrator session and the hosted orchestrator are created with the
same requests for both programs, placed only on a device that runs the type on the program
(`agent_hub.agents.session_types`, `agent_hub.scheduler.load.with_type`), and the hosted orchestrator walks the
subscriptions of its program in an organization of its owner (`agent_hub.models.access`). The third program runs none of
the three."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import combinations, pinning, session_types
from agent_hub.agents.combinations import AGENT_CODEX, ALLOWED
from agent_hub.device.features import MODEL_ACCESS_ORDER, PROGRAM_SESSIONS
from agent_hub.errors import HubError
from agent_hub.models.access import SHARED, Order
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.scheduler import load, reschedule
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    DEEPSEEK,
    T0,
    _decide,
    _further,
    _grant_operator_subscriptions,
    _private_org,
    _session,
    _task,
)
from tests.platform.hub.models.test_pinned import (
    CLAUDE_KEY,
    CODEX_KEY,
    CODEX_LOGIN,
    GOOGLE_KEY,
    _creator,
    _desk,
    _obeying,
    _put,
    _record,
)
from tests.platform.hub.models.test_review_child import ASTRA
from tests.platform.hub.models.test_review_child_org import _holds_key, _org_record
from tests.platform.hub.orgs.support import new_id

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
        assert [item.device_id for item in found.candidates] == [keys.device.id]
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
        found = load.candidates(connection, desk.wg, keys.hub.clock(), 60)
        assert [item.device_id for item in found] == [keys.device.id]
        assert load.with_type(connection, [], AGENT_CODEX, new_id()) == ([], None)
        assert load.with_type(connection, found, AGENT_CODEX, new_id()) == ([], AGENT_CODEX)
        assert load.with_type(connection, found, None, new_id()) == (found, None)
        connection.execute(
            "UPDATE hub.device SET features = %s WHERE id = %s", ([MODEL_ACCESS_ORDER, AGENT_CODEX], keys.device.id)
        )
        assert load.with_type(connection, found, AGENT_CODEX, None) == (found, None)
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


def _hosted(keys: Keys, requested: pinning.Requested = pinning.NONE, model: str | None = None) -> Any:
    """`(combination, model)` of a new hosted orchestrator of the scene's writer."""
    wg, catalog = UUID(keys.bill.scene.wg), keys.hub.config.model_catalog
    with keys.hub.pool.connection() as connection:
        return pinning.for_new_task(
            connection, wg, requested, model, catalog, creator=_creator(keys), orchestrator=True
        )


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


def test_the_program_of_a_hosted_orchestrator_that_names_none(keys: Keys) -> None:
    """A workgroup default that is a subscription of the second program, then the only program with a subscription in an
    organization of its owner, else no pin: the first program's subscriptions."""
    writer = keys.bill.scene.writer.id
    assert _hosted(keys) == (None, None)
    assert _hosted(keys, model=DEEPSEEK) == (None, DEEPSEEK)
    for other in (CLAUDE_KEY, CODEX_KEY):  # no subscription of the second program: the default says nothing here
        assert _put(keys, other).status_code == 200
        assert _hosted(keys) == (None, None)
    assert _put(keys, {**CODEX_LOGIN, "model_id": ASTRA}).status_code == 200
    assert _hosted(keys) == (pinning.SECOND, ASTRA)
    with pytest.raises(HubError) as error:
        _hosted(keys, model=DEEPSEEK)
    assert (error.value.code, error.value.detail) == ("request_invalid", {"pointers": ["/model_id"]})
    assert _put(keys, CLAUDE_KEY).status_code == 200
    # only the second program has a subscription in the owner's organization
    _org_record(keys)
    assert _hosted(keys) == (pinning.SECOND, None)
    # ... a released one of the first program as well: its walk, as without the second program
    pooled = _further(keys, writer, 20)
    assert _hosted(keys) == (None, None)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", pooled)
    assert _hosted(keys) == (pinning.SECOND, None)
    # ... and so do the operator's by the verified platform log
    _grant_operator_subscriptions(keys)
    assert _hosted(keys) == (None, None)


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
    keys.execute("DELETE FROM hub.access_limit WHERE access_key = %s", record)
    # another profile of the same task is no hosted orchestrator
    other = json.dumps({**BUILTIN[ORCHESTRATOR].as_json(), "name": "review"})
    _task(keys, session, agent_profile=other)
    assert _decide(keys, session, T0) == Order("subscription", "own")
