"""U-HUB-models (ADR-1027 section 13, ADR-544 "Both agent programs", ADR-320 section 1): every session type runs on the
first and on the second agent program.

A window of the agent tool, a task handled by an orchestrator session and the hosted orchestrator are created with the
same requests for both programs, placed only on a device that runs the type on the program
(`agent_hub.agents.session_types`, `agent_hub.scheduler.load.with_type`), and the hosted orchestrator walks the
subscriptions of its program in an organization of its owner (`agent_hub.models.access`). The third program runs none of
the three."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import choice, combinations, hosted_choice, pinning, session_types
from agent_hub.agents.combinations import ALLOWED
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import (
    AGENT_CODEX,
    MODEL_ACCESS_ORDER,
    PROGRAM_PERSONAL,
    PROGRAM_RECORDS,
    PROGRAM_SESSIONS,
)
from agent_hub.errors import HubError
from agent_hub.models import access, assigned, limits
from agent_hub.models.access import SHARED, Order
from agent_hub.operations import placement
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.scheduler import load, reach, reschedule, settings
from agent_hub.sessions import child_retry, model_kinds, model_retry, recovery, retry, rows
from agent_hub.sessions.taskstate import lock_task
from tests.platform.hub.models.support import Keys, verified_only
from tests.platform.hub.models.test_access import (
    CATALOG,
    DEEPSEEK,
    LATER,
    T0,
    _child,
    _decide,
    _further,
    _kind,
    _limit,
    _private_org,
    _read,
    _session,
    _settings,
    _task,
    org_credential,
)
from tests.platform.hub.models.test_access_placed import _order as _placed_on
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
from tests.platform.hub.models.test_review_child_org import _holds_key, _org_record, _wrap
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.scheduler import access_cases
from tests.platform.hub.scheduler.test_core import dev
from tests.platform.hub.usage.support import window

CLAUDE_LOGIN = {"agent_program": "claude-code", "provider_family": "claude", "access_kind": "subscription"}
BOTH = pytest.mark.parametrize("named", [CLAUDE_LOGIN, CODEX_LOGIN], ids=["first", "second"])
CLAUDE_MODEL = CATALOG["access"]["subscription"]["allowed"][0]
"""A model of the first program that a subscription runs."""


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
    program `400` at `/agent_program` -, and a default of the third program gives it the creator's
    current access: without any, the first program."""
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


@BOTH
def test_a_subagent_of_a_window_goes_wherever_its_program_runs(keys: Keys, bound: None, named: dict[str, str]) -> None:
    """A subagent is of no session type: its first placement and its next attempt take a device that runs the program
    of its task without the terminal the main session of the window needs, for either program."""
    desk, second = _desk(keys), named is CODEX_LOGIN
    _obeying(keys, AGENT_CODEX)
    desk.offline(keys.issuer)
    assert _put(keys, named).status_code == 200
    _record(keys, keys.bill.scene.writer.id, "openai_subscription" if second else "claude_subscription")
    task, now = _window(keys).json()["task"]["task_id"], keys.hub.clock()

    def online(found: list[Any]) -> list[str]:
        return [item.device_id for item in found if item.online]

    with keys.hub.pool.connection() as connection, connection.transaction():
        row = lock_task(connection, UUID(task))
        assert row is not None
        window_goes = online(load.inputs(connection, desk.wg, now, 60, task=task).candidates)
        assert window_goes == ([] if second else [keys.device.id])
        assert online(placement._inputs(connection, row, now, 60).candidates) == [keys.device.id]
        assert online(child_retry.of_task(connection, row, now)) == [keys.device.id]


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
    # a model of the other program decides the program also against such a default, in both directions
    # (`pinning.of_model`, ADR-1027 amendment of 2026-12-28)
    crossed, other = (CLAUDE_MODEL, CLAUDE_LOGIN) if second else (ASTRA, CODEX_LOGIN)
    assert _hosted(keys, model=crossed) == (combinations.find(*other.values()), crossed)
    # a model no subscription runs is still refused
    with pytest.raises(HubError) as error:
        _hosted(keys, model=DEEPSEEK)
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
def test_the_owners_own_login_decides_the_program_of_a_hosted_orchestrator_no_organization_serves(
    keys: Keys, bound: None, second: bool
) -> None:
    """It walks its owner's own accesses then, so an own login of the second program is never left out for the first
    one. A subscription of the organization goes before it, whichever program it is of."""
    _obeying(keys, AGENT_CODEX, PROGRAM_SESSIONS)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription" if second else "claude_subscription")
    found = _hosted(keys)
    assert found == CHOSEN[second]
    assert found[0] is None or found[0].by_hub
    _subscription(keys, not second, 90)
    assert _hosted(keys) == CHOSEN[not second]


@EITHER
def test_while_no_subscription_is_free_the_one_released_first_serves_a_hosted_orchestrator(
    keys: Keys, second: bool
) -> None:
    """The release is the one the platform names for a subscription (`quotas.subscription_state`): the last of its
    used-up windows and of its limit, also while the runner of every device refused it. An unknown one comes after every
    known one, and a subscription that waits for no release after that."""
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
    _limit(keys, later, "blocked", session)
    assert _hosted(keys) == CHOSEN[second]


@EITHER
@pytest.mark.parametrize("state", ["free", "used up", "blocked"])
def test_a_tie_between_the_programs_favours_neither(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, second: bool, state: str
) -> None:
    """Equal subscriptions of the two programs go to the one with the fewest placements, then to the smallest ID of the
    record, whether they are free, released at the same time or both refused. The IDs grow with their time, so the
    program whose subscription is older differs between the two cases."""
    of = {_subscription(keys, kind, 100 if state == "used up" else None): kind for kind in (second, not second)}
    if state == "blocked":
        session = _session(keys)
        for record in of:
            _limit(keys, record, "blocked", session)
    placed = dict.fromkeys(of, 0)

    def sessions(
        _connection: Any, _session: Any, asked: Sequence[str], _since: Any, _now: Any
    ) -> dict[str, assigned.Used]:
        return {key: assigned.Used(placed[key]) for key in asked}

    monkeypatch.setattr(assigned, "sessions", sessions)  # equal counts, whatever orders exist
    smaller, larger = sorted(of)
    assert _hosted(keys) == CHOSEN[of[smaller]]
    placed[smaller] = 1
    assert _hosted(keys) == CHOSEN[of[larger]]
    placed[larger] = 2
    assert _hosted(keys) == CHOSEN[of[smaller]]


@EITHER
def test_the_sessions_on_a_subscription_count_in_the_choice_of_a_hosted_orchestrator(keys: Keys, second: bool) -> None:
    """KONZEPT E-73 as for every other choice (`assigned.sessions`); an idle session counts no more."""
    freer, other = _subscription(keys, second, 10), _subscription(keys, not second, 30)
    assert _hosted(keys) == CHOSEN[second]
    session = _session(keys)
    _placed_on(keys, session, freer)
    assert _hosted(keys) == CHOSEN[not second]
    keys.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", session)
    assert _hosted(keys) == CHOSEN[second]
    keys.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", session)
    _placed_on(keys, _session(keys), other)
    assert _hosted(keys) == CHOSEN[second]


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

        def placed(
            _connection: Any, _session: Any, asked: Sequence[str], _since: Any, _now: Any
        ) -> dict[str, assigned.Used]:
            return {key: assigned.Used(1, T0 if key == freer else None) for key in asked}

        monkeypatch.setattr(assigned, "sessions", placed)
    else:
        for device in (keys.device, keys.issuer) if why == "runner_refused" else (keys.device,):
            _limit(keys, freer, why, session, until=LATER, device_id=device.id)
    assert _hosted(keys) == CHOSEN[not second]


@EITHER
def test_a_subscription_counts_only_while_its_use_names_the_organization(keys: Keys, second: bool) -> None:
    """The one rule that releases a subscription of either program to the walk (`shared.released_in`): the freer one
    whose use names another organization or nobody brings its program no more, nor does a further login of the second
    program."""
    freer, org = _subscription(keys, second, 0), _desk(keys).org
    _subscription(keys, not second, 60)
    _obeying(keys, AGENT_CODEX, PROGRAM_SESSIONS, PROGRAM_RECORDS)
    use = "UPDATE hub.subscription_use SET orgs = %s WHERE credential_id = %s"
    for primary in (True, False) if second else (False,):
        keys.execute("UPDATE hub.credential SET is_primary = %s WHERE id = %s", primary, freer)
        assert _hosted(keys) == CHOSEN[second]
        keys.execute(use, json.dumps([new_id()]), freer)
        assert _hosted(keys) == CHOSEN[not second]
        keys.execute(use, json.dumps([org]), freer)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", freer)
    assert _hosted(keys) == CHOSEN[not second]


@EITHER
def test_a_subscription_the_hub_did_not_verify_never_brings_its_program(keys: Keys, second: bool) -> None:
    """The walk places no session on a record of either program that another key signed, so it does not count here."""
    _subscription(keys, second, 0, forged=True)
    assert _hosted(keys) == (None, None)
    _subscription(keys, not second, 60)
    assert _hosted(keys) == CHOSEN[not second]


@EITHER
def test_a_logged_out_subscription_never_brings_its_program(keys: Keys, bound: None, second: bool) -> None:
    """A record its owner logged out of (`records.LOGGED_IN`) is no candidate for a new hosted orchestrator, of either
    program: the fuller one with a login wins, and with none left the owner's own login decides. Beside a logged-out one
    of the second program the first one is pinned, whose walk does not read that record (`Combination.gated`)."""
    pinned = {False: (pinning.FIRST, None), True: (pinning.SECOND, None)}
    free, other = _subscription(keys, second, 0), _subscription(keys, not second, 60)
    assert _hosted(keys) == CHOSEN[second]
    logout = "UPDATE hub.credential SET ended_version = version WHERE id = %s"
    keys.execute(logout, free)
    assert _hosted(keys) == pinned[not second]
    keys.execute(logout, other)
    assert _hosted(keys) == pinned[False]
    _record(keys, keys.bill.scene.writer.id, "openai_subscription" if second else "claude_subscription")
    assert _hosted(keys) == pinned[second]


@EITHER
@pytest.mark.parametrize("there", [True, False], ids=["with-the-platform-state", "without-it"])
def test_a_subscription_brings_its_program_only_for_a_device_whose_verdict_verifies_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, second: bool, there: bool
) -> None:
    """The walk judges with the verified platform state on a platform device and without it on every other one, and so
    does this choice, for either program. Red before: it judged with the platform state alone."""
    free = _subscription(keys, second, 0)
    _subscription(keys, not second, 60)
    keys.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", keys.org)
    _grant_operator_subscriptions(keys)
    assert _hosted(keys) == CHOSEN[second]
    verified_only(monkeypatch, free, there=there)
    for on_platform in (True, False):
        for device in (keys.device, keys.issuer):
            _kind(keys, device, "platform" if on_platform else "org")
        assert _hosted(keys) == CHOSEN[second if on_platform is there else not second]


@EITHER
def test_a_program_no_device_can_run_for_the_hosted_orchestrator_yields_to_the_other(keys: Keys, second: bool) -> None:
    """While no device of the workgroup can run either, the program with a subscription is taken all the same: the task
    waits for a device. The second program needs its runtime, its session types and the organization's key there, a
    further login of it one feature more, as the walk asks for. The grant of the operator's subscriptions alone is none:
    a token file of a platform device serves no session (ADR-538)."""
    free = _subscription(keys, second, 0)
    other = _subscription(keys, not second, 60)
    login, first = (free, other) if second else (other, free)
    _obeying(keys, AGENT_CODEX)
    assert _hosted(keys) == CHOSEN[False]
    keys.execute("UPDATE hub.credential SET is_primary = false WHERE id = %s", login)
    _obeying(keys, AGENT_CODEX, PROGRAM_SESSIONS)
    assert _hosted(keys) == CHOSEN[False]
    _obeying(keys, AGENT_CODEX, PROGRAM_SESSIONS, PROGRAM_RECORDS)
    assert _hosted(keys) == CHOSEN[second]
    _obeying(keys, AGENT_CODEX)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", first)
    assert _hosted(keys) == CHOSEN[True]
    keys.bill.platform(keys.device)
    _grant_operator_subscriptions(keys)
    assert _hosted(keys) == CHOSEN[True]


@EITHER
def test_the_operators_pool_brings_its_program_only_with_a_platform_device(keys: Keys, second: bool) -> None:
    """The walk reads the pool on a platform device alone, for either program: without one an unused pooled record
    neither beats a fuller one of the other program nor brings its own while it is all there is."""
    writer = keys.bill.scene.writer.id
    keys.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", keys.org)
    kind = "openai_subscription" if second else "claude_subscription"
    _further(keys, writer, 0, orgs=[], pool=True, kind=kind)
    _grant_operator_subscriptions(keys, writer)
    _obeying(keys, AGENT_CODEX, PROGRAM_SESSIONS, PROGRAM_PERSONAL)
    assert _hosted(keys) == (None, None)
    _subscription(keys, not second, 60)
    _obeying(keys, AGENT_CODEX, PROGRAM_SESSIONS, PROGRAM_PERSONAL)
    assert _hosted(keys) == CHOSEN[not second]
    keys.bill.platform(keys.device)
    assert _hosted(keys) == CHOSEN[second]


@EITHER
def test_an_organization_brings_its_program_only_on_the_devices_that_act_in_it(keys: Keys, second: bool) -> None:
    """The freer subscription is of an organization only the first device acts in, as the walk asks for
    (`access.acting_orgs`). While that device is away, the other one opens the record's key and still serves nothing
    of that organization, so the other program's subscription, of the organization it acts in, decides."""
    host = _Orchestrator(keys, CLAUDE_LOGIN)
    keys.execute("UPDATE hub.org SET private = false WHERE id = %s", host.later)
    _subscription(keys, not second, 60)
    windows = [window("five_hour", 0, format_time(LATER)), window("seven_day", 0, format_time(LATER))]
    if second:
        record = org_credential(keys, host.later, "openai_subscription", primary=True)
        _read(keys, record, host.later, windows, T0)
        _wrap(keys, keys.issuer, org=host.later)
    else:
        _further(keys, host.writer, windows=windows, orgs=[host.later])
    announced = [MODEL_ACCESS_ORDER, AGENT_CODEX, PROGRAM_SESSIONS]
    for device in host.devices:
        keys.execute("UPDATE hub.device SET features = %s WHERE id = %s", announced, device.id)
        _desk(keys).online(device, seen=T0)
    assert _hosted(keys) == CHOSEN[second]
    _desk(keys).offline(keys.device)
    assert _hosted(keys) == CHOSEN[not second]


@BOTH
def test_the_hosted_orchestrator_walks_its_programs_subscriptions_of_an_organization_of_its_owner(
    keys: Keys, bound: None, named: dict[str, str]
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
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch, named: dict[str, str]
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
    _obeying(keys, AGENT_CODEX, PROGRAM_SESSIONS)  # only a device that runs its program counts
    failed, attempt = UUID(session), object()
    serves = {failed: model_kinds.Served(True)}
    monkeypatch.setattr(retry, "planned", lambda *_args: attempt)

    def judged() -> tuple[dict[UUID, model_kinds.Served], bool, bool, bool]:
        """`model_kinds.pooled`, the platform's own attempt, the one after the failure and the one after a login."""
        with keys.hub.pool.connection() as connection, connection.transaction():
            row = lock_task(connection, task)
            assert row is not None
            facts, now = dict(model_kinds.facts_of(connection, failed, case.reason)), keys.hub.clock()
            kinds = frozenset({case.kind})
            return (
                model_kinds.pooled(connection, {failed: facts}),
                recovery._model_credential(connection, row, failed, case.reason, now),
                model_retry.planned(connection, row, failed, case.reason, now) is attempt,
                model_retry._served(connection, row, session_id=failed, facts=facts, kinds=kinds, now=now),
            )

    def stored(record: str, minutes: int) -> None:
        at = created + timedelta(minutes=minutes)
        keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", at, record)

    assert judged() == ({}, False, False, False)
    _record(keys, writer, case.kind)
    [(own,)] = keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s AND is_primary", writer)
    stored(own, 1)
    assert judged() == ({}, True, True, True)
    record = _org_record(keys) if second else _further(keys, writer, 20)
    _holds_key(keys)
    stored(record, -1)
    assert judged() == (serves, True, False, False)
    # a newer one a stranger signed serves nothing, though the device opens it (`access.pool_org`)
    _obeying(keys, AGENT_CODEX, PROGRAM_SESSIONS, PROGRAM_RECORDS)
    stranger = (
        org_credential(keys, _desk(keys).org, case.kind, forged=True)
        if second
        else _further(keys, writer, 20, forged=True)
    )
    stored(stranger, 1)
    assert judged() == (serves, True, False, False)
    keys.execute("DELETE FROM hub.credential WHERE id = ANY(%s::uuid[])", [stranger, own])
    stored(record, 1)
    assert judged() == (serves, True, True, True)
    # a record whose use names the organization no more serves it no more, whoever owns it (`shared.SERVES_OWNER`)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", record)
    assert judged() == ({}, False, False, False)
    # one a person released for the organization serves it by the same rule on a device that opens it (`shared.lent`)
    lent = _further(keys, writer, 20, kind=case.kind)
    stored(lent, 1)
    _obeying(keys, AGENT_CODEX, PROGRAM_SESSIONS, PROGRAM_RECORDS, PROGRAM_PERSONAL)
    assert judged() == (serves, True, True, True)
    stored(lent, -1)
    assert judged() == (serves, True, False, False)


@BOTH
def test_what_counts_for_a_hosted_orchestrator_is_read_without_a_write(
    keys: Keys, bound: None, named: dict[str, str]
) -> None:
    """`model_kinds.pooled` runs before its caller holds the audit lock, under which a decision writes the prepared
    candidate rows: it writes none of them, or the two could wait for each other. The decision's own read of the same
    question writes those of the first program; the second has none."""
    writer, second = keys.bill.scene.writer.id, named is CODEX_LOGIN
    case = access_cases.SECOND if second else access_cases.FIRST_SUBSCRIPTION
    device = keys.bill.platform(keys.device)
    private = _private_org(keys, device)
    session = _session(keys, device, org_id=private, state="failed", state_reason=case.reason)
    _task(keys, session, org_id=private, agent_profile=json.dumps(BUILTIN[ORCHESTRATOR].as_json()))
    if second:
        [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", session)
        with keys.hub.pool.connection() as connection:
            pinning.store(connection, task, pinning.SECOND, T0)
        _org_record(keys)
    else:
        _further(keys, writer, 20)
    access_cases.lacking(_desk(keys), case, session)
    _obeying(keys, AGENT_CODEX, PROGRAM_SESSIONS)  # only a device that runs its program counts
    _holds_key(keys)
    failed = UUID(session)
    written = "SELECT (SELECT count(*) FROM hub.access_candidate) + (SELECT count(*) FROM hub.access_candidate_list)"
    known = settings.access()
    assert known is not None
    with keys.hub.pool.connection() as connection, connection.transaction():
        facts = dict(model_kinds.facts_of(connection, failed, case.reason))
        for since_start in (False, True):
            assert failed in model_kinds.pooled(connection, {failed: facts}, since_start=since_start)
        assert connection.execute(written).fetchone() == (0,)
        asked = access.facts_of(connection, failed, keys.hub.clock(), known.root_key)
        assert asked is not None
        assert str(access.pool_org(connection, asked)) == keys.org
        row = connection.execute(written).fetchone()
        assert row is not None
        assert (row[0] > 0) is not second


@BOTH
def test_the_hosted_orchestrator_takes_the_first_organization_with_a_verified_subscription(
    keys: Keys, bound: None, named: dict[str, str]
) -> None:
    """Of two organizations of its owner, in the order of their IDs, the first one holds only a record a stranger
    signed: it serves nothing, so the later one's verified record does, for either program. Without a verified record
    anywhere the session walks like every other one; with one in the first organization that one serves again."""
    writer, second = keys.bill.scene.writer.id, named is CODEX_LOGIN
    kind = "openai_subscription" if second else "claude_subscription"
    device = keys.bill.platform(keys.device)
    later, private = _private_org(keys, device), _private_org(keys, device)
    assert keys.org < later
    _record(keys, writer, kind)
    session = _session(keys, device, org_id=private)
    _task(keys, session, org_id=private, agent_profile=json.dumps(BUILTIN[ORCHESTRATOR].as_json()))
    if second:
        [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", session)
        with keys.hub.pool.connection() as connection:
            pinning.store(connection, task, pinning.SECOND, T0)
        _holds_key(keys)
        _wrap(keys, device, org=later)

    def held(org: str, *, forged: bool = False) -> str:
        if second:
            return org_credential(keys, org, kind, primary=True, forged=forged)
        return _further(keys, writer, 20, orgs=[org], forged=forged)

    stranger = held(keys.org, forged=True)
    assert _decide(keys, session, T0) == Order("subscription", "own")
    record = held(later)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", stranger)
    first = held(keys.org)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, first)


# --- the placement of the hosted orchestrator asks what its decision asks, per device ---


@pytest.fixture
def bound(keys: Keys) -> Iterator[None]:
    """The placement reads the pin and the platform state by the configuration it is bound to."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


class _Orchestrator:
    """A hosted orchestrator of the writer, of one program, in their private organization. Both scene devices act in
    that one and in the scene's organization, only the first one in the writer's further organization `later`, whose ID
    comes after the scene's; the writer holds an own subscription, which both devices open."""

    def __init__(self, keys: Keys, named: dict[str, str]) -> None:
        self.keys, self.second, self.devices = keys, named is CODEX_LOGIN, (keys.device, keys.issuer)
        self.kind = "openai_subscription" if self.second else "claude_subscription"
        self.writer, self.now = keys.bill.scene.writer.id, max(keys.hub.clock(), T0)
        self.later, self.private = _private_org(keys, keys.device), _private_org(keys, keys.device)
        assert keys.org < self.later
        [(self.wg,)] = keys.rows("SELECT default_wg::text FROM hub.org WHERE id = %s", self.private)
        keys.execute(
            "INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", self.wg, keys.issuer.id
        )
        keys.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
            " VALUES (%s, %s, 'device', 'device', 0)",
            self.private,
            keys.issuer.id,
        )
        for device in self.devices:
            _desk(keys).online(device)
        _record(keys, self.writer, self.kind)
        _holds_key(keys)
        _wrap(keys, keys.device, org=self.later)
        self.sessions = {device.id: self.session(device) for device in self.devices}

    def session(self, device: Actor) -> str:
        session = _session(self.keys, device, org_id=self.private)
        _task(self.keys, session, org_id=self.private, agent_profile=json.dumps(BUILTIN[ORCHESTRATOR].as_json()))
        if self.second:
            with self.keys.hub.pool.connection() as connection:
                pinning.store(connection, UUID(self.task(session)), pinning.SECOND, T0)
        return session

    def task(self, session: str) -> str:
        [(task,)] = self.keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)
        return str(task)

    def held(self, org: str, *, forged: bool = False) -> str:
        """A subscription of the program that `org` offers its members' sessions; its record ID."""
        if self.second:
            return org_credential(self.keys, org, self.kind, primary=True, forged=forged)
        return _further(self.keys, self.writer, 20, orgs=[org], forged=forged)

    def refuse(self, device: Actor, key: str, version: str | None = None) -> None:
        """The runner of `device` could not read the record of `key`."""
        self.keys.execute(
            "INSERT INTO hub.access_limit (id, access_key, kind, reason, identity, at, until, org_id, session_id,"
            " device_id, created_at) VALUES (%s, %s, 'runner_refused', 'unreadable', %s, %s, %s, %s, %s, %s, %s)",
            new_id(), key, version, self.now, self.now + limits.RUNNER_REFUSED_TIME, self.keys.org, new_id(),
            device.id, self.now,
        )  # fmt: skip

    def decided(self, device: Actor) -> Order | None:
        return _decide(self.keys, self.sessions[device.id], self.now)

    def placed(self) -> tuple[reach.Subscriptions, set[str]]:
        """What the placement reads for the session over both devices, and the devices that lack a subscription."""
        ids = [device.id for device in self.devices]
        task = self.task(self.sessions[self.keys.device.id])
        with self.keys.hub.pool.connection() as connection:
            walk = reach.walked(connection, task, self.writer)
            assert walk.hosted
            assert walk.reaches()
            found = reach.subscriptions(connection, self.private, self.writer, walk, ids, now=self.now, task=task)
            return found, reach.lacking(connection, ids, found, self.now)

    def left_out(self) -> set[str]:
        """The candidates the scheduler leaves out for the session (`load.with_reach`)."""
        task = self.task(self.sessions[self.keys.device.id])
        candidates = [dev(device.id) for device in self.devices]
        with self.keys.hub.pool.connection() as connection:
            found = load.with_reach(connection, candidates, self.wg, self.writer, task=task, now=self.now)
        return {item.device_id for item in found if not item.reaches}


@BOTH
def test_the_placement_of_the_hosted_orchestrator_takes_what_its_decision_takes_on_each_device(
    keys: Keys, bound: None, named: dict[str, str]
) -> None:
    """On each device the first organization of the owner with a verified subscription the device may open serves the
    hosted orchestrator alone, and the owner's own subscription only a device where none does - at the placement as in
    the decision, for either program. A record a stranger signed serves on no device."""
    host = _Orchestrator(keys, named)
    device, other = host.devices
    own = Order("subscription", "own")
    stranger = host.held(keys.org, forged=True)
    assert [host.decided(device), host.decided(other)] == [own, own]
    found, lacking = host.placed()
    assert (found.hosted, lacking) == (frozenset(), set())
    # only the first device acts in the organization with a subscription
    record = host.held(host.later)
    assert [host.decided(device), host.decided(other)] == [Order("subscription", SHARED, record), own]
    found, lacking = host.placed()
    assert (found.hosted, found.own, lacking) == (frozenset({device.id}), host.writer, set())
    assert found.served == {device.id: frozenset({record}), other.id: frozenset()}
    assert host.left_out() == set()
    # the own subscription its runner refused leaves the other device without one
    host.refuse(other, limits.own_key(host.writer, "openai" if host.second else None))
    assert host.placed()[1] == {other.id}
    assert host.left_out() == {other.id}
    # the scene's organization comes first and serves both devices, whatever the own subscription is there
    keys.execute("DELETE FROM hub.credential WHERE id = %s", stranger)
    first = host.held(keys.org)
    shared = Order("subscription", SHARED, first)
    assert [host.decided(device), host.decided(other)] == [shared, shared]
    found, lacking = host.placed()
    assert found.served == {device.id: frozenset({first}), other.id: frozenset({first})}
    assert (found.hosted, found.own, lacking) == (frozenset({device.id, other.id}), None, set())


@BOTH
def test_a_logged_out_subscription_of_the_first_organization_hides_no_login_of_the_second(
    keys: Keys, bound: None, named: dict[str, str]
) -> None:
    """The choice of the program, the placement and the decision take the first organization by ID with a login, for
    either program. Red before: all three stopped at the first one with a subscription. With both logged out the session
    waits for a login, on the first one, never on its owner's own subscription."""
    host = _Orchestrator(keys, named)
    # a person has one private organization, and the choice asks only the others (`hosted_choice.OWNER_ORGS`)
    keys.execute("UPDATE hub.org SET private = false WHERE id = %s", host.later)
    device, other = host.devices
    if host.second:
        _obeying(keys, AGENT_CODEX, PROGRAM_SESSIONS)
    program = named["agent_program"]

    def ends(record: str) -> None:
        keys.execute("UPDATE hub.credential SET ended_version = version WHERE id = %s", record)

    def chosen() -> tuple[str | None, frozenset[str]]:
        root, now = keys.hub.config.platform_root_key, keys.hub.clock()
        asked = choice.Asked(UUID(host.writer), UUID(keys.org), UUID(host.wg), root, now)
        with keys.hub.pool.connection() as connection:
            found, _key, ended = hosted_choice.program(connection, asked)
        return found, ended

    def counted() -> dict[str, frozenset[str]]:
        """What the login of a failed one is judged by (`model_kinds.pooled`)."""
        ids = [device.id, other.id]
        with keys.hub.pool.connection() as connection:
            walk = reach.walked(connection, host.task(host.sessions[device.id]), host.writer)
            return reach.hosted_records(connection, host.private, host.writer, walk, ids, platform=None)

    first, later = host.held(keys.org), host.held(host.later)
    ends(first)
    assert chosen() == (program, frozenset({program}))
    assert host.decided(device) == Order("subscription", SHARED, later)
    assert counted() == {device.id: frozenset({later}), other.id: frozenset({first})}
    # the other device acts in the first organization alone: it is left out while a login serves elsewhere
    waiting = host.decided(other)
    assert waiting is not None
    assert waiting.kind is None
    found, lacking = host.placed()
    assert found.served == {device.id: frozenset({later}), other.id: frozenset()}
    assert (found.hosted, lacking) == (frozenset({device.id, other.id}), {other.id})
    assert host.left_out() == {other.id}

    ends(later)
    assert chosen() == (None, frozenset({program}))
    for each in host.devices:
        waiting = host.decided(each)
        assert waiting is not None
        assert waiting.kind is None
    assert counted() == dict.fromkeys((device.id, other.id), frozenset({first}))
    found, lacking = host.placed()
    assert (found.served, lacking) == (dict.fromkeys((device.id, other.id), frozenset({first})), set())
    assert host.left_out() == set()


@BOTH
def test_an_ordinary_session_is_placed_by_the_verified_records_of_its_organization(
    keys: Keys, bound: None, named: dict[str, str]
) -> None:
    """The decision excludes a record another key signed (`access.NOT_ELIGIBLE`), so no device counts as one that opens
    a subscription because of it; one the hub verifies counts, for either program."""
    second, writer = named is CODEX_LOGIN, keys.bill.scene.writer.id
    pinned = combinations.find(*named.values())
    assert pinned is not None
    walk, devices = reach.Walk(pinned.kind, pinned), [keys.device.id, keys.issuer.id]
    _holds_key(keys)

    def held(*, forged: bool) -> str:
        if second:
            return org_credential(keys, keys.org, "openai_subscription", primary=not forged, forged=forged)
        return _further(keys, writer, 20, forged=forged)

    def found() -> tuple[list[str], list[str]]:
        """The records that count for the candidates, and for a view that knows no device."""
        now = keys.hub.clock()
        with keys.hub.pool.connection() as connection:
            placed = reach.subscriptions(connection, keys.org, writer, walk, devices, now=now)
            viewed = reach.subscriptions(connection, keys.org, writer, walk, now=now)
        return [record for record, _owner in placed.released], [record for record, _owner in viewed.released]

    keys.execute("UPDATE hub.device SET features = features || %s::text[]", [PROGRAM_RECORDS])
    held(forged=True)
    assert found() == ([], [])
    record = held(forged=False)
    assert found() == ([record], [record])


@BOTH
def test_a_hosted_orchestrator_goes_to_no_device_whose_runner_refused_the_organizations_subscription(
    keys: Keys, bound: None, named: dict[str, str]
) -> None:
    """The own subscription opens there, but the decision never takes it where an organization serves: the device lacks
    one, and the other device, where none serves, takes the session on the own one."""
    host = _Orchestrator(keys, named)
    device, other = host.devices
    record = host.held(host.later)
    host.refuse(device, record, "1")
    refused = host.decided(device)
    assert refused is not None
    assert refused.source != "own"
    assert host.decided(other) == Order("subscription", "own")
    assert host.placed()[1] == {device.id}
    assert host.left_out() == {device.id}


@BOTH
def test_the_placement_of_the_hosted_orchestrator_asks_no_preferred_kind(
    keys: Keys, bound: None, named: dict[str, str]
) -> None:
    """The organization's subscription serves whatever access kind its owner prefers or its task is pinned to; a device
    where none serves needs no subscription then. A child session of the orchestrator is judged like every other."""
    host = _Orchestrator(keys, named)
    device, other = host.devices
    session = host.sessions[device.id]
    task = host.task(session)
    _settings(keys, "api_key")
    if host.second:  # a pin never changes, so the task gets another one
        access_cases.unpinned(_desk(keys), task)
        with keys.hub.pool.connection() as connection:
            pinning.store(connection, UUID(task), replace(pinning.SECOND, kind=combinations.API_KEY), T0)
    assert host.placed() == (reach.Subscriptions((), None), set())
    record = host.held(host.later)
    assert host.decided(device) == Order("subscription", SHARED, record)
    found, lacking = host.placed()
    assert (found.hosted, found.unneeded, lacking) == (frozenset({device.id}), frozenset({other.id}), set())
    host.refuse(device, record, "1")
    assert host.left_out() == {device.id}
    child = _child(keys, session, task_id=task, org_id=host.private)
    with keys.hub.pool.connection() as connection:
        assert not reach.walked(connection, task, host.writer, child).hosted
        assert reach.walked(connection, task, host.writer, session).hosted


@BOTH
def test_the_row_of_a_hosted_orchestrator_without_an_access_names_the_organization_that_serves_it(
    keys: Keys, bound: None, named: dict[str, str]
) -> None:
    """The access decision keeps the organization for the hub alone: the task row tells it while the task failed for
    want of an access, and the order of the runner never names it."""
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
