"""U-HUB-models (ADR-1027): the combination a task is pinned to.

A new task takes its workgroup's default combination (`agent_hub.agents.defaults`) or the one its request names and
keeps it for its whole life (`agent_hub.agents.pinning`): every session of the task - its first start, the successor
after a device failure, a subagent, the next main session - runs exactly the pinned access kind and family, whatever
the owner's preference, fallback settings and the task's consent say (`agent_hub.models.access`); a combination that
cannot run fails visibly with `combination_unavailable` and a detail, and a relayed family never gets an order a runner
could open. A program not every runner runs is placed only on a device that announces its runtime
(`agent_hub.scheduler.load`). The default is the admins' (`PUT /v1/workgroups/{wg}/agent-default`, audited).
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable
from datetime import timedelta
from importlib.resources import files
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.agents import combinations, defaults, orchestrator, pinning, relay, retirement
from agent_hub.agents.combinations import ALLOWED, Combination
from agent_hub.capacity import room as capacity_room
from agent_hub.central import relay as central_relay
from agent_hub.device.features import MODEL_ACCESS_ORDER, TASK_MODEL
from agent_hub.errors import HubError
from agent_hub.failover import sweep as sweep_module
from agent_hub.features import MULTI_AGENT, OFF, Switches
from agent_hub.handling import settings as handling_settings
from agent_hub.model_credentials import store as credential_store
from agent_hub.models import access as access_module
from agent_hub.models import limits
from agent_hub.models.access import RECHECK, SHARED, UNAVAILABLE, Order, relay_online
from agent_hub.operations import placement as child_placement
from agent_hub.scheduler import load, reschedule, settings
from agent_hub.scheduler.core import Fit
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import lock_task
from tests.platform.hub.failover.test_sweep import fail, mains, sweep
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    CATALOG,
    DEEPSEEK,
    T0,
    _current,
    _decide,
    _further,
    _limit,
    _log,
    _settings,
)
from tests.platform.hub.models.test_binding import _dfx
from tests.platform.hub.models.test_logs_kept import _read
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk, audit_rows

SUBSCRIPTION_MODEL = CATALOG["access"]["subscription"]["allowed"][0]
ROLE_MODEL = handling_settings.DEFAULTS["session_model"]
"""The organization's role model of a task handled by one session while it has no setting of its own (DFX's
`session_model`, ADR-1012 section 4)."""
DFX_MODELS = CATALOG["access"]["platform"]["allowed"]
"""Every model the catalog allows for DFX access; the first one is its default (`DEEPSEEK`)."""
FLASH_1214 = "deepseek/deepseek-v4.1-flash-1214"
"""The further model of DFX access added on 2026-12-31."""
DFX = Combination("claude-code", "openrouter", "platform")
CODEX_KEY = {"agent_program": "codex-app-server", "provider_family": "openai", "access_kind": "api_key"}
CODEX_LOGIN = {"agent_program": "codex-app-server", "provider_family": "openai", "access_kind": "subscription"}
GOOGLE_KEY = {"agent_program": "antigravity-cli", "provider_family": "google", "access_kind": "api_key"}
CLAUDE_KEY = {"agent_program": "claude-code", "provider_family": "claude", "access_kind": "api_key"}
CLAUDE_LOGIN = {"agent_program": "claude-code", "provider_family": "claude", "access_kind": "subscription"}
RELAY_FAILED = {"trigger": "start", "reason": "combination_unavailable", "detail": "relay"}


@pytest.fixture(autouse=True)
def day(monkeypatch: pytest.MonkeyPatch) -> None:
    """A day on which one access of the second program refused `gpt-5.2-codex` and the other still ran it: the rule per
    access kind; what holds once a model ended for both is `test_retired.py`."""
    monkeypatch.setattr(retirement, "today", lambda: "2026-06-01")


def _desk(keys: Keys) -> Desk:
    desk: Desk = keys.bill.meter.desk
    return desk


NO_CONTRACT = {"extensions": {"contract": False}}
"""A request the contract refuses already (the test client checks every other one)."""


def _put(
    keys: Keys, body: dict[str, Any], actor: Actor | None = None, wg: str | None = None, *, checked: bool = True
) -> Any:
    scene = keys.bill.scene
    who = actor or scene.admin
    options: dict[str, Any] = {} if checked else NO_CONTRACT
    return who.browser.put(f"/v1/workgroups/{wg or scene.wg}/agent-default", json=body, **options)


def _workgroup(keys: Keys) -> dict[str, Any]:
    response = keys.bill.scene.reader.browser.get(f"/v1/workgroups/{keys.bill.scene.wg}")
    assert response.status_code == 200, response.text
    return dict(response.json())


def _pinned(keys: Keys, task: str) -> list[tuple[Any, ...]]:
    return keys.rows(
        "SELECT agent_program, provider_family, access_kind FROM hub.task_combination WHERE task_id = %s", task
    )


def _order(keys: Keys, session: str) -> tuple[Any, ...]:
    """`(kind, source, key, cause)` of the session's current order."""
    row = _current(keys, session)
    return (row[1], row[2], row[3], row[5])


def _row(keys: Keys, session: str) -> dict[str, Any]:
    """The session row in its API form."""
    with keys.hub.pool.connection() as connection:
        found = rows.session_json(connection, session)
    assert found is not None
    return found


def _programs(keys: Keys) -> dict[str, str | None]:
    """`agent_program` of each session of `GET /v1/device/state` of the scene's org device (None: left out)."""
    return {item["session_id"]: item.get("agent_program") for item in keys.state(keys.device)["sessions"]}


def _obeying(keys: Keys, *features: str) -> None:
    """The scene's org device is online and carries the hub's orders out (and announces `features`)."""
    keys.execute("UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER, *features], keys.device.id)
    _desk(keys).online(keys.device)


def _pooled(keys: Keys) -> str:
    """A free subscription of the organization and DFX access on the scene's device: the walk of an unpinned task
    with the preference `platform` takes DFX access, one with `auto` the subscription."""
    pooled = _further(keys, keys.bill.scene.writer.id, 20)
    _dfx(keys)
    _obeying(keys)
    _desk(keys).offline(keys.issuer)  # it issued the DFX key; the sessions run on the org device
    return pooled


# --- the table and the default of a workgroup ---


def test_a_new_task_takes_the_workgroups_default_and_keeps_it(keys: Keys) -> None:
    desk, scene = _desk(keys), keys.bill.scene
    _obeying(keys)
    found = _workgroup(keys)
    # the migrated default (ADR-1027 section 5): the hub chooses the program with the creator's current access
    assert found["agent_default"] == {
        "agent_program": "auto",
        "provider_family": None,
        "access_kind": None,
        "model_id": None,
        "set_by": None,
        "set_at": None,
    }
    assert found["agent_combinations"] == combinations.published()
    assert found["agent_program_choice"] is True
    assert keys.rows("SELECT count(*) FROM hub.wg_agent_default") == [(0,)]  # the migration wrote no row
    first, _session = desk.started()
    # the creator holds no record and the organization no subscription nor DFX access: `auto` starts on `subscription`;
    # a default without a model leaves the task the organization's role model of its handling, which the combination
    # allows (ADR-1012 section 4 with the owner's decisions of 2026-12-13: DFX's single-session model)
    assert desk.task(first)["combination"] == {**ALLOWED[0].as_json(ROLE_MODEL)}
    # an admin changes the default: audited, and the task created before keeps its combination
    response = _put(keys, CODEX_KEY)
    assert response.status_code == 200, response.text
    changed = response.json()["agent_default"]
    assert (changed["agent_program"], changed["access_kind"], changed["set_by"]) == (
        "codex-app-server",
        "api_key",
        scene.admin.id,
    )
    assert _put(keys, CODEX_KEY).json() == response.json()  # the same values again change nothing
    assert audit_rows(desk, "workgroup.agent_default") == [
        ("user", UUID(scene.admin.id), scene.wg, {**CODEX_KEY, "model_id": None})
    ]
    assert _pinned(keys, first) == [("claude-code", "claude", "subscription")]
    assert desk.task(first)["combination"]["access_kind"] == "subscription"
    # the next task takes the new default
    second = desk.create(scene.writer)
    assert second.status_code == 200, second.text
    assert second.json()["task"]["combination"] == {**CODEX_KEY, "model_id": None}
    # an overwritten default stays in the row history (E-66)
    assert _put(keys, CLAUDE_KEY).status_code == 200
    kept = keys.rows(
        "SELECT op, old_values ->> 'agent_program' FROM hub.row_history WHERE table_name = 'wg_agent_default'"
    )
    assert kept == [("update", "codex-app-server")]


def test_only_an_admin_changes_the_default_and_only_to_an_allowed_combination(keys: Keys) -> None:
    scene = keys.bill.scene
    assert _put(keys, CODEX_KEY, scene.writer).status_code == 403
    assert _put(keys, CODEX_KEY, scene.reader).status_code == 403
    assert _put(keys, CODEX_KEY, scene.stranger).status_code in (403, 404)
    assert _put(keys, CODEX_KEY, wg=new_id()).status_code == 404
    for body, pointers in (
        ({**CODEX_KEY, "agent_program": "other"}, ["/agent_program"]),
        ({**CODEX_KEY, "access_kind": "platform"}, ["/access_kind"]),
        ({**CODEX_KEY, "provider_family": "claude"}, ["/provider_family", "/access_kind"]),
        ({**CODEX_KEY, "model_id": SUBSCRIPTION_MODEL}, ["/model_id"]),
        ({**CLAUDE_KEY, "model_id": DEEPSEEK}, ["/model_id"]),  # a model of another family
    ):
        response = _put(keys, body, checked=False)
        assert response.status_code == 400, body
        assert response.json()["detail"]["pointers"] == pointers
    # an admin of the organization who does not write in the workgroup (wg:write and org:admin, ADR-1027 section 4)
    revoke = "UPDATE hub.wg_access SET revoked_seq = %s WHERE wg_id = %s AND user_id = %s AND NOT inherited"
    keys.execute(revoke, 1, scene.wg, scene.admin.id)
    assert _put(keys, CODEX_KEY).status_code == 403
    keys.execute(revoke, None, scene.wg, scene.admin.id)
    keys.execute("UPDATE hub.wg SET archived_seq = 1 WHERE id = %s", scene.wg)
    assert _put(keys, CODEX_KEY).status_code == 403
    assert keys.rows("SELECT count(*) FROM hub.wg_agent_default") == [(0,)]


def _record(keys: Keys, owner: str, kind: str) -> None:
    keys.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, true)",
        new_id(),
        owner,
        kind,
        b"ct",
        bytes(64),
        T0,
        T0,
    )


RETIRED_DEFAULT = "20261228145812_wg_default_refused_model"
"""The migration that takes the second program's retired model out of the workgroup defaults of its subscription."""


def test_a_stored_default_of_a_subscription_loses_the_model_that_subscription_refuses(
    keys: Keys, owner: psycopg.Connection[Any]
) -> None:
    """The migration `20261228145812_wg_default_refused_model`, run as it is: a workgroup default of the second
    program's subscription that names `gpt-5.2-codex` - a model the provider refuses for that sign-in, so every new task
    inheriting it failed at its start, and is refused at `/model_id` once the hub reads the access kinds of the family's
    models - keeps its combination and loses its model, with the former value in the row history. A default of the API
    key with that model, one of the subscription with another model, and one of the first program stay as they are."""
    org = keys.org
    rows_before = [
        (new_id(), "codex-app-server", "openai", "subscription", "gpt-5.2-codex"),
        (new_id(), "codex-app-server", "openai", "api_key", "gpt-5.2-codex"),
        (new_id(), "codex-app-server", "openai", "subscription", "gpt-6.3-astra"),
        (new_id(), "codex-app-server", "openai", "subscription", None),
        (new_id(), "claude-code", "claude", "subscription", SUBSCRIPTION_MODEL),
    ]
    for wg, program, family, kind, model in rows_before:
        keys.execute(
            "INSERT INTO hub.wg_agent_default (wg_id, org_id, agent_program, provider_family, access_kind, model_id,"
            " set_by, set_at) VALUES (%s, %s, %s, %s, %s, %s, NULL, %s)",
            wg,
            org,
            program,
            family,
            kind,
            model,
            T0,
        )
    text = files("agent_hub.db").joinpath("migrations", f"{RETIRED_DEFAULT}.sql").read_text(encoding="utf-8")
    owner.execute(text[text.index("UPDATE hub.wg_agent_default") :])
    found = dict(keys.rows("SELECT wg_id::text, model_id FROM hub.wg_agent_default WHERE org_id = %s", org))
    assert found == {
        rows_before[0][0]: None,
        rows_before[1][0]: "gpt-5.2-codex",
        rows_before[2][0]: "gpt-6.3-astra",
        rows_before[3][0]: None,
        rows_before[4][0]: SUBSCRIPTION_MODEL,
    }
    # the combination stays, and the row history keeps the model the default named before (E-66)
    assert _pinned_default(keys, rows_before[0][0]) == ("codex-app-server", "openai", "subscription")
    kept = keys.rows(
        "SELECT old_values ->> 'model_id' FROM hub.row_history WHERE table_name = 'wg_agent_default' AND op = 'update'"
    )
    assert kept == [("gpt-5.2-codex",)]
    # run again, it changes nothing
    owner.execute(text[text.index("UPDATE hub.wg_agent_default") :])
    assert dict(keys.rows("SELECT wg_id::text, model_id FROM hub.wg_agent_default WHERE org_id = %s", org)) == found


def _pinned_default(keys: Keys, wg: str) -> tuple[Any, ...]:
    [row] = keys.rows(
        "SELECT agent_program, provider_family, access_kind FROM hub.wg_agent_default WHERE wg_id = %s", wg
    )
    return tuple(row)


def test_the_migrated_default_takes_the_creators_current_access(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1027 section 5 (the reading of owner requirement 7): no member loses the access they run on today - each
    new task stores its creator's current access by the rules of ADR-818 section 2, and keeps it."""
    desk, scene = _desk(keys), keys.bill.scene
    hub, wg, org = keys.hub, UUID(scene.wg), desk.org
    writer, reader = scene.writer, scene.reader

    def current(user: str) -> Combination:
        with hub.pool.connection() as connection:
            found, model = defaults.for_creator(connection, wg, UUID(user), hub.config.platform_root_key)
        assert model is None
        return found

    platform = Combination("claude-code", "openrouter", "platform")
    # nothing at all: `auto` starts on the subscription step
    assert current(writer.id) == ALLOWED[0]
    # the organization holds DFX access (a live DFX key) and no subscription: `auto` runs on DFX access
    _dfx(keys)
    assert current(writer.id) == platform
    # ... unless the organization's subscriptions serve it (the one rule releases one for it)
    released = _further(keys, reader.id, 20)
    assert current(writer.id) == ALLOWED[0]
    keys.execute("DELETE FROM hub.credential WHERE id = %s", released)
    assert current(writer.id) == platform

    class Granted:
        @staticmethod
        def operator_subscribed(found: str) -> bool:
            return found == org

    # the grant of the operator's pool alone serves nobody: no subscription in the pool, no release (ADR-538)
    monkeypatch.setattr(defaults, "platform_state", lambda *_args: Granted())
    assert current(writer.id) == platform
    monkeypatch.undo()
    assert current(writer.id) == platform
    # an own API key, then an own subscription come first (the walk of `auto`)
    _record(keys, writer.id, "anthropic_api_key")
    assert current(writer.id) == ALLOWED[1]
    _record(keys, writer.id, "claude_subscription")
    assert current(writer.id) == ALLOWED[0]
    # another member of the same workgroup keeps their own access: DFX access
    assert current(reader.id) == platform
    # an explicit preference is the kind itself
    for preference, expected in (("api_key", ALLOWED[1]), ("subscription", ALLOWED[0]), ("platform", platform)):
        _settings(keys, preference)
        assert current(writer.id) == expected, preference
    # a new task stores it at its creation and keeps it: the writer on DFX access by preference
    response = desk.create(writer)
    assert response.status_code == 200, response.text
    task = response.json()["task"]["task_id"]
    assert response.json()["task"]["combination"] == {**platform.as_json(None)}
    _settings(keys, "api_key")
    assert _pinned(keys, task) == [("claude-code", "openrouter", "platform")]
    with hub.pool.connection() as connection:
        assert defaults.for_creator(connection, wg, UUID(writer.id), hub.config.platform_root_key) == (ALLOWED[1], None)
        assert defaults.of(connection, wg) == (None, None)
    # an admin-set default names an explicit kind and wins over the creator's access
    assert _put(keys, CLAUDE_KEY).status_code == 200
    with hub.pool.connection() as connection:
        assert defaults.for_creator(connection, wg, UUID(reader.id), hub.config.platform_root_key) == (ALLOWED[1], None)


# --- the request of a task ---


def test_a_request_names_its_own_combination_or_is_refused(keys: Keys) -> None:
    desk, writer = _desk(keys), keys.bill.scene.writer
    _obeying(keys, "agent.codex-app-server")
    task = new_id()
    body = {**CODEX_KEY}
    response = writer.browser.post(
        "/v1/tasks", json={"task_id": task, "wg_id": desk.wg, "events": desk.task_events(writer, task), **body}
    )
    assert response.status_code == 200, response.text
    assert response.json()["task"]["combination"] == {**CODEX_KEY, "model_id": None}
    # a repetition names the same combination; another one is another request
    again = writer.browser.post(
        "/v1/tasks", json={"task_id": task, "wg_id": desk.wg, "events": desk.task_events(writer, task), **body}
    )
    assert again.status_code in (200, 409)
    other = writer.browser.post(
        "/v1/tasks",
        json={"task_id": task, "wg_id": desk.wg, "events": desk.task_events(writer, task), **CLAUDE_KEY},
    )
    assert other.status_code == 409
    for extra, pointers in (
        ({"agent_program": "codex-app-server"}, ["/provider_family", "/access_kind"]),
        ({**CODEX_KEY, "access_kind": "platform"}, ["/access_kind"]),
        ({**CODEX_KEY, "model_id": SUBSCRIPTION_MODEL}, ["/model_id"]),
    ):
        fresh = new_id()
        refused = writer.browser.post(
            "/v1/tasks",
            json={"task_id": fresh, "wg_id": desk.wg, "events": desk.task_events(writer, fresh), **extra},
            **NO_CONTRACT,
        )
        assert refused.status_code == 400, extra
        assert refused.json()["detail"]["pointers"] == pointers
    assert keys.rows("SELECT count(*) FROM hub.task_combination") == [(1,)]


@pytest.mark.parametrize(
    ("default", "model", "pinned"),
    [
        # a model of the second program under a default of the first one, and the other way round
        (CLAUDE_KEY, "gpt-5.2-codex", ("codex-app-server", "openai", "api_key")),
        (CODEX_LOGIN, SUBSCRIPTION_MODEL, ("claude-code", "claude", "subscription")),
        (CLAUDE_LOGIN, "gpt-6.2-sol", ("codex-app-server", "openai", "subscription")),
    ],
)
def test_a_model_of_the_other_program_decides_the_program_of_a_new_task_under_an_admin_default(
    keys: Keys, default: dict[str, str], model: str, pinned: tuple[str, str, str]
) -> None:
    """`pinning.of_model` (ADR-1027 section 5, amendment of 2026-12-28): a request that names only a model of the other
    program's family gets the row of that family with the default's access kind, as a request naming that combination
    does - the workgroup's default program is no reason to refuse it, for both programs alike."""
    desk, scene = _desk(keys), keys.bill.scene
    _obeying(keys, "agent.codex-app-server")
    assert _put(keys, default).status_code == 200
    task = new_id()
    response = scene.writer.browser.post(
        "/v1/tasks",
        json={"task_id": task, "wg_id": desk.wg, "events": desk.task_events(scene.writer, task), "model_id": model},
    )
    assert response.status_code == 200, response.text
    assert _pinned(keys, task) == [pinned]
    assert response.json()["task"]["combination"]["model_id"] == model


@pytest.mark.parametrize("default", [None, CLAUDE_LOGIN, CLAUDE_KEY, CODEX_LOGIN], ids=["own", "login", "key", "codex"])
def test_a_model_of_dfx_access_pins_a_new_task_to_dfx_access_whatever_the_default(
    keys: Keys, default: dict[str, str] | None
) -> None:
    """`pinning.of_model` (ADR-1027 section 5, amendment of 2026-12-31): the family `openrouter` has DFX access as its
    one access kind, so a request that names only a model of it is pinned to `claude-code`/`openrouter`/`platform` -
    for a creator whose current access is the own subscription and under an admin-set default of another family or
    access kind alike. Every model the catalog allows for DFX access does so, the default one and each further one."""
    desk, scene = _desk(keys), keys.bill.scene
    _obeying(keys, "agent.codex-app-server")
    if default is None:
        _record(keys, scene.writer.id, "claude_subscription")
    else:
        assert _put(keys, default).status_code == 200
    assert DFX_MODELS[0] == DEEPSEEK
    assert FLASH_1214 in DFX_MODELS
    for model in DFX_MODELS:
        task = new_id()
        response = scene.writer.browser.post(
            "/v1/tasks",
            json={"task_id": task, "wg_id": desk.wg, "events": desk.task_events(scene.writer, task), "model_id": model},
        )
        assert response.status_code == 200, response.text
        assert _pinned(keys, task) == [("claude-code", "openrouter", "platform")]
        assert response.json()["task"]["combination"] == DFX.as_json(model)


def test_only_a_family_with_one_access_kind_lets_its_model_decide_the_access_kind(keys: Keys) -> None:
    """The model of `openrouter` decides the whole row; a family with two access kinds keeps the default's kind, so a
    Claude model under a default of DFX access is refused at `/model_id`, and so is a model of `openrouter` for a
    caller that keeps the default's kind (`strict`: the hosted orchestrator, which runs on subscriptions only)."""
    catalog = keys.hub.config.model_catalog
    for default in (pinning.FIRST, pinning.SECOND, ALLOWED[1]):
        assert pinning.of_model(catalog, default, FLASH_1214, None) == DFX
        assert pinning.of_model(catalog, default, FLASH_1214, combinations.FULL_PROGRAMS) == DFX
        for among, strict in ((None, True), (frozenset({"codex-app-server"}), False)):
            with pytest.raises(HubError) as error:
                pinning.of_model(catalog, default, FLASH_1214, among, strict=strict)
            assert (error.value.code, error.value.detail) == ("request_invalid", {"pointers": ["/model_id"]})
    with pytest.raises(HubError) as error:
        pinning.of_model(catalog, DFX, SUBSCRIPTION_MODEL, None)
    assert (error.value.code, error.value.detail) == ("request_invalid", {"pointers": ["/model_id"]})


def test_a_task_pinned_by_a_model_of_dfx_access_keeps_its_sessions_and_subagents_on_dfx_access(keys: Keys) -> None:
    """A task created with nothing but the further model of DFX access, by a creator whose current access is a
    subscription: its main session is ordered DFX access and nothing else, whatever the settings say afterwards; its
    subagents may name every model of DFX access and none of another family (the task keeps its combination, ADR-791
    and ADR-1027); and once the task has read production logs it gets no access at all (`LOG_PROVIDERS`: DFX access
    over OpenRouter stays outside) - it never moves to a Claude or Codex access."""
    desk = _desk(keys)
    _pooled(keys)  # a free subscription of the organization and DFX access: without a model the task takes the former
    keys.execute("UPDATE hub.device SET features = %s", [MODEL_ACCESS_ORDER, TASK_MODEL])
    task, session = desk.started(program={"model_id": FLASH_1214})
    assert _pinned(keys, task) == [("claude-code", "openrouter", "platform")]
    assert _order(keys, session)[0] == "platform"
    assert _programs(keys)[session] == "claude-code"
    _settings(keys, "subscription")
    assert _decide(keys, session, T0, again=True) == Order("platform")
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    ops = keys.bill.meter.ops
    # a child that names no model inherits the task's model, the one the person chose, on DFX access
    child = ops.decide(session, "subagent.request")[1]["child_session_id"]
    assert _order(keys, child)[0] == "platform"
    assert keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", child) == [(None,)]
    entries = {item["session_id"]: item for item in keys.state(keys.device)["sessions"]}
    assert entries[child]["model_id_pref"] == FLASH_1214
    assert entries[session]["model_id_pref"] == FLASH_1214
    # the model changes only inside the pinned combination
    change = keys.bill.scene.writer.browser.put(f"/v1/tasks/{task}/model", json={"model_id": SUBSCRIPTION_MODEL})
    assert (change.status_code, change.json()["error"]) == (409, "combination_fixed")
    assert keys.bill.scene.writer.browser.put(f"/v1/tasks/{task}/model", json={"model_id": DEEPSEEK}).status_code == 200
    for model, answer in (
        (FLASH_1214, ("accepted", None)),
        (DEEPSEEK, ("accepted", None)),
        (SUBSCRIPTION_MODEL, ("rejected", "params_invalid")),
        ("gpt-6.3-astra", ("rejected", "params_invalid")),
    ):
        body = {**ops.request(session, "subagent.request"), "child_model": model}
        registered = ops.register(body)
        assert registered.status_code == 200, registered.text
        assert ops.operation(body["operation_id"])[:2] == answer, model
    _read(keys, session, "ok")
    decided = _decide(keys, session, keys.hub.clock(), trigger=access_module.TIMER)
    assert decided == Order(reason=access_module.QUOTA)
    assert _order(keys, session)[0] is None


def test_a_model_no_row_of_the_defaults_access_kind_runs_is_refused_at_the_model(keys: Keys) -> None:
    """The model decides the family, the default keeps the access kind: a model that kind of its family does not run - a
    retired model of the second program on a subscription - is `400 request_invalid` at `/model_id`, never a task
    pinned elsewhere."""
    desk, scene = _desk(keys), keys.bill.scene
    _obeying(keys, "agent.codex-app-server")
    for default in (CODEX_LOGIN, CLAUDE_LOGIN):
        assert _put(keys, default).status_code == 200
        fresh = new_id()
        refused = scene.writer.browser.post(
            "/v1/tasks",
            json={
                "task_id": fresh,
                "wg_id": desk.wg,
                "events": desk.task_events(scene.writer, fresh),
                "model_id": "gpt-5.2-codex",
            },
            **NO_CONTRACT,
        )
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid"), default
        assert refused.json()["detail"] == {"pointers": ["/model_id"]}
    assert keys.rows("SELECT count(*) FROM hub.task_combination") == [(0,)]


def test_the_combination_never_changes_and_the_model_stays_inside_it(keys: Keys) -> None:
    desk, writer = _desk(keys), keys.bill.scene.writer
    _obeying(keys, TASK_MODEL)
    keys.execute("UPDATE hub.device SET features = %s", [MODEL_ACCESS_ORDER, TASK_MODEL])
    task, _session = desk.started()
    with pytest.raises(psycopg.errors.RaiseException, match="never changes"):
        keys.execute("UPDATE hub.task_combination SET access_kind = 'api_key' WHERE task_id = %s", task)
    keys.execute("UPDATE hub.task_combination SET created_at = %s WHERE task_id = %s", T0, task)

    def model(value: str | None) -> Any:
        return writer.browser.put(f"/v1/tasks/{task}/model", json={"model_id": value})

    refused = model(DEEPSEEK)
    assert (refused.status_code, refused.json()["error"]) == (409, "combination_fixed")
    assert refused.json()["detail"] == {"pointers": ["/model_id"]}
    assert model(SUBSCRIPTION_MODEL).status_code == 200
    assert desk.task(task)["combination"]["model_id"] == SUBSCRIPTION_MODEL
    assert model(None).status_code == 200
    assert _pinned(keys, task) == [("claude-code", "claude", "subscription")]


# --- a model the catalog no longer offers (docs/platform/runbooks/model-removal.md) ---

REMOVED = "claude-retired-0-0"
"""A model a stored value may still name after the catalog dropped it (the removal of #2154)."""
SUBSCRIPTION = {name: value for name, value in ALLOWED[0].as_json(None).items() if name != "model_id"}


def test_a_pinned_task_refuses_a_model_the_catalog_no_longer_offers_before_its_pin(keys: Keys) -> None:
    """The general check of a task's model (`agent_hub.models.allowed.check_task`) runs before the pin's
    (`pinning.check_model`): a model no catalog offers is `400 params_invalid`, not `409 combination_fixed`, which is
    for a known model outside the combination (`test_the_combination_never_changes_and_the_model_stays_inside_it`)."""
    desk, writer = _desk(keys), keys.bill.scene.writer
    _obeying(keys, TASK_MODEL)
    assert not keys.hub.config.model_catalog.offered(REMOVED)
    task, _session = desk.started()
    assert _pinned(keys, task) == [("claude-code", "claude", "subscription")]
    refused = writer.browser.put(f"/v1/tasks/{task}/model", json={"model_id": REMOVED})
    assert (refused.status_code, refused.json()["error"]) == (400, "params_invalid")
    assert refused.json()["detail"] == {"pointers": ["/model_id"]}


def test_a_default_whose_model_left_the_catalog_refuses_new_tasks_until_an_admin_resets_it(keys: Keys) -> None:
    """A workgroup default is checked when it is set, never again: once the catalog no longer offers its model, every
    new task that inherits it is `400 request_invalid` at `/model_id` (`pinning.for_new_task`), a request that names
    its own model is not, and an admin's new default without a model lets the next task be created."""
    desk, scene = _desk(keys), keys.bill.scene
    _obeying(keys)
    assert _put(keys, {**SUBSCRIPTION, "model_id": SUBSCRIPTION_MODEL}).status_code == 200
    # what a catalog without the stored model leaves behind: the row names a model no catalog offers
    keys.execute("UPDATE hub.wg_agent_default SET model_id = %s WHERE wg_id = %s", REMOVED, scene.wg)
    assert not keys.hub.config.model_catalog.offered(REMOVED)
    assert _workgroup(keys)["agent_default"]["model_id"] == REMOVED
    fresh = new_id()
    refused = desk.create(scene.writer, fresh)
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert refused.json()["detail"] == {"pointers": ["/model_id"]}
    assert keys.rows("SELECT count(*) FROM hub.task WHERE id = %s", fresh) == [(0,)]
    # a request that names its own model replaces the default's model and passes
    named = new_id()
    response = scene.writer.browser.post(
        "/v1/tasks",
        json={
            "task_id": named,
            "wg_id": desk.wg,
            "events": desk.task_events(scene.writer, named),
            "model_id": SUBSCRIPTION_MODEL,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["task"]["combination"] == ALLOWED[0].as_json(SUBSCRIPTION_MODEL)
    # the reset: the admin sets the default again without a model
    reset = _put(keys, {**SUBSCRIPTION, "model_id": None})
    assert reset.status_code == 200, reset.text
    assert reset.json()["agent_default"]["model_id"] is None
    created = desk.create(scene.writer)
    assert created.status_code == 200, created.text
    # a task that starts now takes the role model of its handling, stored as the hub's preference (ADR-1012 section 4)
    task = created.json()["task"]["task_id"]
    [(handling,)] = keys.rows("SELECT handling FROM hub.task WHERE id = %s", task)
    with keys.hub.pool.connection() as connection:
        role = handling_settings.role_model(connection, UUID(desk.org), handling)
    assert role is not None
    assert created.json()["task"]["combination"] == ALLOWED[0].as_json(role)
    assert keys.rows("SELECT model_id, model_by_role FROM hub.task WHERE id = %s", task) == [(role, True)]


# --- the access of every session of a pinned task ---


def test_the_pinned_access_kind_holds_whatever_the_settings_and_the_consent_say(keys: Keys) -> None:
    desk = _desk(keys)
    pooled = _pooled(keys)
    task, session = desk.started()  # pinned to the creator's current access at its creation: the subscriptions
    _settings(keys, "platform", own_to_dfx=True)
    assert _order(keys, session)[:3] == ("subscription", SHARED, pooled)
    keys.execute("UPDATE hub.task SET model_consent = true WHERE id = %s", task)
    assert _decide(keys, session, T0, again=True) == Order("subscription", SHARED, pooled)
    # the same owner's task without a pin walks the preference as before
    unpinned = keys.bill.scene.start_session()[1]
    keys.execute("UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER], keys.device.id)
    assert _decide(keys, str(unpinned), T0) == Order("platform")
    assert _programs(keys).get(str(unpinned)) is None  # a task without a pin names no program


def test_the_pin_holds_for_the_successor_a_subagent_and_the_next_main_session(keys: Keys) -> None:
    desk = _desk(keys)
    pooled = _pooled(keys)
    task, first = desk.started()
    _settings(keys, "platform", own_to_dfx=True)  # after the creation: the pin holds whatever the settings say
    assert _programs(keys)[first] == "claude-code"  # the device state names the pinned program (ADR-1027)
    # the next main session after the first one ended
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle")
    desk.transition(first, "stopped")
    assert desk.prompt(keys.bill.scene.writer, task).status_code == 200
    session = mains(desk, task)[-1][0]
    assert session != first
    assert _order(keys, session)[:3] == ("subscription", SHARED, pooled)
    assert _programs(keys)[session] == "claude-code"
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    # a subagent on the same task
    keys.bill.scene.sessions[session] = (task, desk.wg)
    ops = keys.bill.meter.ops
    child = ops.decide(session, "subagent.request")[1]["child_session_id"]
    assert _order(keys, child)[:3] == ("subscription", SHARED, pooled)
    assert _programs(keys)[child] == "claude-code"
    # a subagent may name a model of the pinned combination, never one of another family (H4b)
    # a model of the second program's family stays outside the pin for an ordinary subagent; only a review subagent of
    # an accepted program gets its own combination (ADR-1882, tests/platform/hub/models/test_review_child.py)
    for model, answer in (
        (DEEPSEEK, ("rejected", "params_invalid")),
        ("gpt-6.3-astra", ("rejected", "params_invalid")),
        ("claude-fable-5-2", ("accepted", None)),
        (SUBSCRIPTION_MODEL, ("accepted", None)),
    ):
        body = {**ops.request(session, "subagent.request"), "child_model": model}
        registered = ops.register(body)
        assert registered.status_code == 200, registered.text
        assert ops.operation(body["operation_id"])[:2] == answer, model
    # the successor after a device failure
    fail(desk, keys.device)
    sweep(desk)
    desk.online(keys.device)
    desk.transition(session, "failed", "device_shutdown")
    successor = mains(desk, task)[-1][0]
    assert successor not in (first, session)
    assert _order(keys, successor)[:3] == ("subscription", SHARED, pooled)
    assert _programs(keys)[successor] == "claude-code"  # the failover successor names it too
    assert all(row[2] == "subscription" for row in _log(keys, successor))


def test_an_access_kind_without_a_record_fails_with_credential(keys: Keys) -> None:
    desk = _desk(keys)
    _pooled(keys)  # a subscription of the organization and DFX access would serve an unpinned task
    assert _put(keys, CLAUDE_KEY).status_code == 200
    _task, session = desk.started()
    assert _order(keys, session) == (
        None,
        None,
        None,
        {"trigger": "start", "reason": "combination_unavailable", "detail": "credential"},
    )
    assert _log(keys, session)[-1][6] == "combination_unavailable"


def test_a_relayed_family_fails_with_relay_and_its_order_holds_nothing_a_runner_could_open(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = _desk(keys)
    _pooled(keys)  # a Claude record of the organization and DFX access would serve an unpinned task
    _obeying(keys, "agent.antigravity-cli")
    assert _put(keys, GOOGLE_KEY).status_code == 200
    asked: list[tuple[str, str]] = []

    def usable(_connection: Any, owner: UUID, kind: str, _root: bytes) -> bool:
        asked.append((str(owner), kind))
        return True

    # the owner's record of exactly the pinned kind (its storage and sealing: tests/platform/hub/agents/test_relay.py)
    monkeypatch.setattr(credential_store, "has_usable", usable)
    _task, session = desk.started()
    assert _order(keys, session) == (None, None, None, RELAY_FAILED)
    assert set(asked) == {(keys.bill.scene.writer.id, "google_api_key")}
    # the session row names the missing part once the runner failed it with the order's reason (task page, CLI)
    assert "combination_detail" not in _row(keys, session)
    keys.execute("UPDATE hub.session SET state_reason = 'combination_unavailable' WHERE id = %s", session)
    assert _row(keys, session)["combination_detail"] == "relay"
    # no step was walked: no candidate was read for it
    assert _log(keys, session)[-1][8] == []
    found = keys.state(keys.device)
    [entry] = [item for item in found["sessions"] if item["session_id"] == session]
    assert entry["access"] == {"seq": 1, "kind": None, "wait": None, "cause": RELAY_FAILED}
    assert entry["agent_program"] == "antigravity-cli"  # the runner names it to the guest (ADR-1027)
    assert "relay" not in entry  # no sealed grant of the relay either: none is deployed
    assert ALLOWED[6] == Combination("antigravity-cli", "google", "api_key")


def _relay_ready(keys: Keys, monkeypatch: pytest.MonkeyPatch, *features: str) -> list[tuple[str, str]]:
    """The owner's record of the pinned kind is usable and a central executor serves the relay (#1030's `serves`); the
    scene's device announces `features`. The owner and kind each record question asked."""
    asked: list[tuple[str, str]] = []

    def usable(_connection: Any, owner: UUID, kind: str, _root: bytes) -> bool:
        asked.append((str(owner), kind))
        return True

    monkeypatch.setattr(credential_store, "has_usable", usable)
    monkeypatch.setattr(relay, "serving", lambda _connection, _root, _online: True)
    _obeying(keys, *features)
    return asked


def _platform(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scene's organization device stands in for a platform device, whose sessions alone reach the relay
    (D-538-1, `relay.runs_relay`): the announcement of `model.relay` is still read from the device's row."""

    def runs(connection: Any, device: UUID) -> bool:
        row = connection.execute(
            "SELECT %s = ANY(features) FROM hub.device WHERE id = %s", (relay.RUNNER_FEATURE, device)
        )
        found = row.fetchone()
        return found is not None and bool(found[0])

    monkeypatch.setattr(relay, "runs_relay", runs)


def test_a_relayed_api_key_gets_the_relay_order_and_binds_its_family(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The relay serves the session: its order is the pinned kind from the owner's own record - which only the
    central executor opens - and the session is bound to the pinned family, never a Claude access."""
    desk = _desk(keys)
    _pooled(keys)  # a Claude record of the organization and DFX access would serve an unpinned task
    assert _put(keys, GOOGLE_KEY).status_code == 200
    asked = _relay_ready(keys, monkeypatch, "agent.antigravity-cli", relay.RUNNER_FEATURE)
    _platform(monkeypatch)
    _task, session = desk.started()
    kind, source, key, cause = _order(keys, session)
    assert (kind, source, key) == ("api_key", "own", None)
    assert cause.get("reason") is None
    assert "detail" not in cause
    assert set(asked) == {(keys.bill.scene.writer.id, "google_api_key")}
    assert _log(keys, session)[-1][8] == []  # no step of the walk was read
    with keys.hub.pool.connection() as connection:
        row = connection.execute("SELECT bound_family FROM hub.session WHERE id = %s", (session,)).fetchone()
    assert row is not None
    assert row[0] is None  # never bound to a Claude family: the pin is its binding
    # the relay lists it with the pinned family (#1030's `listed`, `_family`), never the family of its order's kind
    assert central_relay._family(row[0], "api_key", "google") == "google"
    # the second program's family too, although it is no relayed family any more (the relay serves it while online)
    assert central_relay._family(None, "api_key", "openai") == "openai"
    assert central_relay._family("claude", "api_key", "claude") == "claude"
    assert central_relay._family(None, "api_key", None) == "claude"
    [entry] = [item for item in keys.state(keys.device)["sessions"] if item["session_id"] == session]
    assert entry["access"]["kind"] == "api_key"
    assert entry["agent_program"] == "antigravity-cli"


def test_a_served_relayed_pin_gets_no_access_once_the_task_read_production_logs(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-775 section 3 as amended on 2026-12-23: the relayed family is outside the permitted provider families
    (`combinations.LOG_PROVIDERS`). With a usable record and a relay that serves it, the session gets the relay order;
    once its task read production logs the hub's own decision gives it no access with `model_quota_exhausted` -
    whatever record and relay - before any record is asked, and never leaves that to a runner's check."""
    desk = _desk(keys)
    _pooled(keys)
    assert _put(keys, GOOGLE_KEY).status_code == 200
    asked = _relay_ready(keys, monkeypatch, "agent.antigravity-cli", relay.RUNNER_FEATURE)
    _platform(monkeypatch)
    _task, session = desk.started()
    assert _order(keys, session)[:3] == ("api_key", "own", None)
    _read(keys, session, "ok")
    asked.clear()
    decided = _decide(keys, session, keys.hub.clock(), trigger=access_module.TIMER)
    assert decided == Order(reason=access_module.QUOTA)
    kind, _source, _key, cause = _order(keys, session)
    assert kind is None
    assert cause.get("reason") == access_module.QUOTA
    assert asked == []  # failed closed before any record was asked


@pytest.mark.parametrize(
    ("logs", "profile", "asks", "order"),
    [
        (False, False, ["record", "relay"], Order("api_key", "own")),
        (True, False, [], Order(reason=access_module.QUOTA)),
        (True, True, [], Order(reason=combinations.UNAVAILABLE, detail=combinations.PROFILE)),
    ],
    ids=["no-logs-read", "logs-read", "logs-read-and-unavailable"],
)
def test_a_relayed_family_the_logs_bar_is_asked_for_no_record_and_no_relay(
    monkeypatch: pytest.MonkeyPatch, logs: bool, profile: bool, asks: list[str], order: Order
) -> None:
    """The rule of the test above on the facts alone (`access.facts_of`): it needs no database and runs with its file in
    the heavy suite. Once production logs bar the pinned family, neither the owner's record nor the relay is asked while
    the facts are read, and the order is no access although both would serve the session; before the read both are
    asked. A barred session its program cannot run at all (`Facts.unavailable`, here for its rights profile) fails
    with that reason, `combination_unavailable`, never with `model_quota_exhausted`."""
    asked: list[str] = []

    def answers(name: str) -> Callable[..., bool]:
        def answer(*_args: object) -> bool:
            asked.append(name)
            return True

        return answer

    monkeypatch.setattr(relay, "has_record", answers("record"))
    monkeypatch.setattr(relay, "deployed", answers("relay"))
    switches = Switches("dev", frozenset({MULTI_AGENT}))
    monkeypatch.setattr(settings, "access", lambda: SimpleNamespace(features=switches, catalog=None))
    session, org, owner, device, task = (new_id() for _ in range(5))
    pin = tuple(GOOGLE_KEY.values())
    # the columns of `access.SESSION` in their order
    row = (
        *(org, owner, device, 0, "auto", None, False, False, True, None, False, True, task, None, None, False, None),
        *(logs, *pin, profile, False, "normal", False, False, [None, None, None], False),
    )
    connection: Any = SimpleNamespace(execute=lambda *_args: SimpleNamespace(fetchone=lambda: row))
    facts = access_module.facts_of(connection, session, T0, b"")
    assert facts is not None
    assert facts.pinned is not None
    assert (facts.pinned.program, facts.pinned.family, facts.pinned.kind) == pin
    assert facts.logs is logs
    assert facts.unavailable == (combinations.PROFILE if profile else None)
    assert (facts.relay_record, facts.relay_served) == (not logs, not logs)
    assert asked == asks
    assert access_module._fixed(facts) == order


@pytest.mark.parametrize(
    "features",
    [("agent.antigravity-cli",), ("agent.antigravity-cli", "model.relay")],
    ids=["platform-without-model-relay", "org-device-with-model-relay"],
)
def test_a_device_that_does_not_reach_the_relay_gets_no_relay_order(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, features: tuple[str, ...]
) -> None:
    """A serving executor is not enough: the session's device must reach the relay - a platform device whose runner
    announced `model.relay`; a device of an organization never does (D-538-1) - else nothing a runner could open is
    ordered and the session fails visibly."""
    desk = _desk(keys)
    _pooled(keys)
    assert _put(keys, GOOGLE_KEY).status_code == 200
    _relay_ready(keys, monkeypatch, *features)
    if "model.relay" not in features:
        _platform(monkeypatch)  # the platform device's own rule, without the announcement
    _task, session = desk.started()
    assert _order(keys, session) == (None, None, None, RELAY_FAILED)


def test_a_relayed_subscription_gets_no_relay_order_even_with_the_relay(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's open point (ADR-1027 section 12 b and c): a subscription kind is never served by the relay, also
    while an executor serves it and the device reaches it - the order names no access, never a record a runner
    could open."""
    _relay_ready(keys, monkeypatch, "agent.antigravity-cli", relay.RUNNER_FEATURE)
    _platform(monkeypatch)
    login = Combination("antigravity-cli", "google", "subscription")
    assert login in ALLOWED
    with keys.hub.pool.connection() as connection:
        assert not relay.deployed(connection, login, UUID(keys.device.id), b"root", relay_online(T0))
        assert relay.deployed(connection, ALLOWED[6], UUID(keys.device.id), b"root", relay_online(T0))
        # the second program's family is never "deployed": its access is its own record under `CK`
        assert not relay.deployed(connection, ALLOWED[4], UUID(keys.device.id), b"root", relay_online(T0))
    # the workgroup default cannot even name it while the owner has not decided
    answer = _put(
        keys, {"agent_program": "antigravity-cli", "provider_family": "google", "access_kind": "subscription"}
    )
    assert answer.status_code == 409


def test_a_relayed_family_without_a_record_of_its_kind_fails_with_credential(keys: Keys) -> None:
    """No record of the pinned kind: `credential` - never a Claude record, DFX access or the organization's
    subscription, which an unpinned task of the same owner would get."""
    desk = _desk(keys)
    pooled = _pooled(keys)
    _obeying(keys, "agent.antigravity-cli")
    google = {"agent_program": "antigravity-cli", "provider_family": "google", "access_kind": "api_key"}
    assert _put(keys, google).status_code == 200
    _task, session = desk.started()
    failed = {"trigger": "start", "reason": "combination_unavailable", "detail": "credential"}
    assert _order(keys, session) == (None, None, None, failed)
    assert _log(keys, session)[-1][8] == []  # no step of the walk was read
    found = keys.state(keys.device)
    [entry] = [item for item in found["sessions"] if item["session_id"] == session]
    assert entry["access"] == {"seq": 1, "kind": None, "wait": None, "cause": failed}
    assert entry.get("binding") is None  # nothing bound, nothing a runner could open
    # the same owner's unpinned task takes the organization's subscription
    unpinned = keys.bill.scene.start_session()[1]
    assert _decide(keys, str(unpinned), T0) == Order("subscription", SHARED, pooled)


# --- the second agent program: its own record under `CK`, like the first program's (owner decision of 2026-12-14) ---


@pytest.mark.parametrize(("body", "kind"), [(CODEX_KEY, "api_key"), (CODEX_LOGIN, "subscription")])
def test_the_second_program_walks_its_own_record_under_ck_like_the_first(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, body: dict[str, str], kind: str
) -> None:
    """A task pinned to the second program's family walks the one own step of its pinned kind (`own_step`): the
    owner's record `openai_<kind>` in `hub.credential`, which every device holding the owner's `CK` opens. Without it
    `credential`; with it the order names the pinned kind from the own record - no central executor, no relay, no
    record of the central store is asked, and nothing else (a Claude record, the organization's subscription, DFX
    access) stands in. The session is bound by its pin, never to a Claude family."""
    desk = _desk(keys)
    _pooled(keys)  # a subscription of the organization and DFX access would serve an unpinned task
    _obeying(keys, "agent.codex-app-server")
    asked: list[str] = []

    def central(*_args: Any) -> bool:
        asked.append("central")
        return True

    # neither the central store nor the relay decides this family's access any more
    monkeypatch.setattr(credential_store, "has_usable", central)
    monkeypatch.setattr(relay, "serving", central)
    assert _put(keys, body).status_code == 200
    writer = keys.bill.scene.writer.id
    _record(keys, writer, "anthropic_api_key")  # a Claude record never stands in
    _record(keys, writer, "claude_subscription")
    _task, session = desk.started()
    failed = {"trigger": "start", "reason": "combination_unavailable", "detail": "credential"}
    assert _order(keys, session) == (None, None, None, failed)
    # the record of the pinned kind under `CK`: the order names it from the own record
    _record(keys, writer, f"openai_{kind}")
    assert _decide(keys, session, T0, trigger="credential") == Order(kind, "own")
    assert _log(keys, session)[-1][8] == []  # no candidate of the organization was read
    assert asked == []
    with keys.hub.pool.connection() as connection:
        row = connection.execute("SELECT bound_family FROM hub.session WHERE id = %s", (session,)).fetchone()
    assert row is not None
    assert row[0] is None  # the pin is its binding, never a Claude family
    [entry] = [item for item in keys.state(keys.device)["sessions"] if item["session_id"] == session]
    assert (entry["access"]["kind"], entry["agent_program"]) == (kind, "codex-app-server")


@pytest.mark.parametrize("body", [CODEX_KEY, CODEX_LOGIN], ids=["api_key", "subscription"])
def test_the_second_programs_family_keeps_its_access_once_the_task_read_production_logs(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, body: dict[str, str]
) -> None:
    """ADR-775 section 3 as amended on 2026-12-23 (the two programs are treated alike):
    once the task has read production logs the second program's family keeps its access - the same order as before the
    read. A pinned family outside the permitted provider families (here: the list without `openai`) is left out before
    any record is read (fail closed), and the session gets no access with `model_quota_exhausted` - with a usable
    record too, never a fallback."""
    desk = _desk(keys)
    _obeying(keys, "agent.codex-app-server")
    assert _put(keys, body).status_code == 200
    _record(keys, keys.bill.scene.writer.id, f"openai_{body['access_kind']}")
    _task, session = desk.started()
    assert _order(keys, session)[:2] == (body["access_kind"], "own")
    hub = keys.hub
    with hub.pool.connection() as connection:
        facts = access_module.facts_of(connection, session, T0, hub.config.platform_root_key)
        assert facts is not None
        assert not facts.logs

        read = dataclasses.replace(facts, logs=True)
        reader = access_module.Reader(connection, read, hub.config.model_catalog, read.org)
        kept = access_module._walked(connection, read, reader, None, None)
        assert (kept.kind, kept.source) == (body["access_kind"], "own")
        assert not access_module._logs_bar(read)

        def never(*_args: Any, **_names: Any) -> Any:
            raise AssertionError("no record is read once the task has read production logs")

        # a family outside the closed list fails closed exactly as before the amendment, also for the hosted
        # orchestrator, whose walk takes the organization's subscriptions alone (`pooled`)
        monkeypatch.setattr(combinations, "LOG_PROVIDERS", frozenset({"claude"}))
        monkeypatch.setattr(access_module, "own_step", never)
        monkeypatch.setattr(access_module, "_program_reads", never)
        reader = access_module.Reader(connection, read, hub.config.model_catalog, read.org)
        assert access_module._logs_bar(read)
        for hosted in (None, read.org):
            assert access_module._walked(connection, read, reader, hosted, None) == Order(reason=access_module.QUOTA)
        assert reader.seen == {}  # no step was read


def test_the_second_programs_record_of_the_other_kind_never_counts(keys: Keys) -> None:
    """Only the record of exactly the pinned kind: the second program's API key does not serve a task pinned to its
    subscription, nor the subscription one pinned to the API key."""
    desk = _desk(keys)
    _obeying(keys, "agent.codex-app-server")
    assert _put(keys, CODEX_LOGIN).status_code == 200
    _record(keys, keys.bill.scene.writer.id, "openai_api_key")
    _task, session = desk.started()
    assert _order(keys, session)[3] == {"trigger": "start", "reason": "combination_unavailable", "detail": "credential"}


def test_the_second_programs_record_the_device_cannot_open_waits_like_the_first(keys: Keys) -> None:
    """An own record the session's device cannot open (it holds no `CK` of the owner): not usable now, tried again
    after `RECHECK` - exactly the first program's rule (`_shut_until`)."""
    desk = _desk(keys)
    _obeying(keys, "agent.codex-app-server")
    assert _put(keys, CODEX_KEY).status_code == 200
    writer = keys.bill.scene.writer.id
    _record(keys, writer, "openai_api_key")
    _task, session = desk.started()
    assert _order(keys, session)[:3] == ("api_key", "own", None)
    keys.execute("UPDATE hub.org_member SET consented = false WHERE principal_id = %s", writer)
    assert _decide(keys, session, T0) == Order(wait_until=T0 + RECHECK, reason=UNAVAILABLE)
    # the same rule as the first program's own API key on that device (the walk of an unpinned session)
    keys.execute("UPDATE hub.org_member SET consented = true WHERE principal_id = %s", writer)
    assert _decide(keys, session, T0) == Order("api_key", "own")


def test_a_refused_claude_subscription_keeps_no_session_of_the_second_program(keys: Keys) -> None:
    """The hold of ADR-081 section 4 point 7 (`_holds`: a session on the own subscription keeps its order while the
    provider refuses that subscription and nothing else is allowed) is the first program's alone: a session pinned to
    the second program's subscription whose record is gone gets no access with `credential`, also while the owner's
    Claude subscription is refused - the refused Claude record never keeps its order."""
    desk = _desk(keys)
    _obeying(keys, "agent.codex-app-server")
    assert _put(keys, CODEX_LOGIN).status_code == 200
    writer = keys.bill.scene.writer.id
    _record(keys, writer, "claude_subscription")
    _record(keys, writer, "openai_subscription")
    _task, session = desk.started()
    assert _order(keys, session)[:2] == ("subscription", "own")
    # the provider refused the owner's Claude subscription, and the second program's record is removed
    _limit(keys, limits.own_key(writer), "blocked", session, at=T0 - timedelta(seconds=1))
    keys.execute("DELETE FROM hub.credential WHERE owner_id = %s AND kind = 'openai_subscription'", writer)
    # decided again against its current order (`decide_again`, the path `_holds` judges)
    with keys.hub.pool.connection() as connection, connection.transaction():
        access_module.decide_again(
            connection, [UUID(session)], T0, trigger=access_module.STORED, effects=Effects(), notices=[]
        )
    assert _order(keys, session)[:3] == (None, None, None)
    assert _order(keys, session)[3]["detail"] == "credential"


OPEN_BODIES = ({"agent_program": "antigravity-cli", "provider_family": "google", "access_kind": "subscription"},)
OWNER_DECISION_OPEN = {"reason": "owner_decision_open"}


def test_a_subscription_of_the_relayed_family_waits_for_the_owner(keys: Keys) -> None:
    """ADR-1027 section 12 b and c: a task pin and a workgroup default with access kind `subscription` of `google` are
    `409 combination_unavailable` with the reason `owner_decision_open` (the one key of the detail). The subscription
    of `openai` is no longer held (the owner decision of 2026-12-14): its default is taken."""
    desk, writer, hub = _desk(keys), keys.bill.scene.writer, keys.hub
    assert {ALLOWED[5]} == combinations.OPEN
    for body in OPEN_BODIES:
        refused = _put(keys, body)
        assert (refused.status_code, refused.json()) == (
            409,
            {"error": "combination_unavailable", "detail": OWNER_DECISION_OPEN},
        )
        task = new_id()
        named = writer.browser.post(
            "/v1/tasks", json={"task_id": task, "wg_id": desk.wg, "events": desk.task_events(writer, task), **body}
        )
        assert (named.status_code, named.json()["detail"]) == (409, OWNER_DECISION_OPEN)
    assert keys.rows("SELECT count(*) FROM hub.wg_agent_default") == [(0,)]
    assert keys.rows("SELECT count(*) FROM hub.task_combination") == [(0,)]
    # a default stored before (the table admits the row) gives a new task the same refusal
    keys.execute(
        "INSERT INTO hub.wg_agent_default (wg_id, org_id, agent_program, provider_family, access_kind, set_by, set_at)"
        " VALUES (%s, %s, 'antigravity-cli', 'google', 'subscription', %s, %s)",
        desk.wg,
        desk.org,
        keys.bill.scene.admin.id,
        T0,
    )
    response = desk.create(writer)
    assert (response.status_code, response.json()["detail"]) == (409, OWNER_DECISION_OPEN)
    with hub.pool.connection() as connection:
        combinations.refuse_open(ALLOWED[6])  # the API key of the same family is the path of the first relay
        combinations.refuse_open(ALLOWED[3])  # the second program's subscription: no longer held
        catalog = hub.config.model_catalog
        with pytest.raises(HubError) as error:
            pinning.for_new_task(connection, UUID(desk.wg), pinning.NONE, None, catalog, creator=_creator(keys))
    assert (error.value.code, error.value.detail) == ("combination_unavailable", OWNER_DECISION_OPEN)


def _creator(keys: Keys) -> pinning.Creator:
    return pinning.Creator(UUID(keys.bill.scene.writer.id), keys.hub.config.platform_root_key)


def test_while_the_feature_is_off_a_pin_to_another_program_fails_and_the_first_program_runs_as_before(
    keys: Keys,
) -> None:
    hub = keys.hub
    pooled = _pooled(keys)

    def pinned_session(program: str, family: str, kind: str) -> str:
        session = str(keys.bill.scene.start_session()[1])
        keys.execute(
            "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
            " SELECT task_id, %s, %s, %s, %s FROM hub.session WHERE id = %s",
            program,
            family,
            kind,
            T0,
            session,
        )
        return session

    first = pinned_session("claude-code", "claude", "api_key")
    other = pinned_session("antigravity-cli", "google", "subscription")
    keys.execute("UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER], keys.device.id)
    settings.bind(dataclasses.replace(hub.config, features=Switches("stg")))
    try:
        # the first program's pin is not read while the feature is off: the walk of the owner's preference
        assert _decide(keys, first, T0) == Order("subscription", SHARED, pooled)
        assert _decide(keys, other, T0) == Order(reason="combination_unavailable", detail="feature_off")
    finally:
        settings.bind(hub.config)
    # on again, both pins hold: no API key record, and no record of the relayed family's kind
    assert _decide(keys, first, T0) == Order(reason="combination_unavailable", detail="credential")
    assert _decide(keys, other, T0) == Order(reason="combination_unavailable", detail="credential")


# --- the placement of a program not every runner runs ---


def test_a_program_waits_for_a_device_that_announces_its_runtime(keys: Keys) -> None:
    desk = _desk(keys)
    _obeying(keys)
    desk.online(keys.issuer)
    assert _put(keys, CODEX_KEY).status_code == 200
    task, session = desk.started()
    assert desk.task(task)["state_reason"] == "combination_unavailable"
    assert keys.rows("SELECT device_id FROM hub.session WHERE id = %s", session) == [(None,)]
    keys.execute("UPDATE hub.session SET state_reason = 'combination_unavailable' WHERE id = %s", session)
    assert _row(keys, session)["combination_detail"] == "device_runtime"  # no order yet: the device is missing
    keys.execute("UPDATE hub.session SET state_reason = NULL WHERE id = %s", session)
    # the rescheduling keeps it waiting with the same reason while no device runs the program
    assert reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)]) == 0
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s",
        [MODEL_ACCESS_ORDER, "agent.codex-app-server"],
        keys.device.id,
    )
    assert reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)]) == 1
    assert keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session) == [(keys.device.id,)]
    # a new session of the task goes to that device only
    with keys.hub.pool.connection() as connection:
        found = access_inputs(connection, desk, task)
    assert [item.device_id for item in found] == [keys.device.id]
    # while the switch is off no device is asked for the runtime: the task places as any other (its access order
    # fails it with `feature_off`, test above); before the hub bound its settings neither
    hub = keys.hub
    keys.execute("UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER], keys.device.id)
    settings.bind(dataclasses.replace(hub.config, features=Switches("stg")))
    try:
        with hub.pool.connection() as connection:
            assert load.runtime_of(connection, task) is None
            assert keys.device.id in {item.device_id for item in access_inputs(connection, desk, task)}
        settings.unbind()
        with hub.pool.connection() as connection:
            assert load.runtime_of(connection, task) is None
    finally:
        settings.bind(hub.config)
    with hub.pool.connection() as connection:
        assert load.runtime_of(connection, task) == "agent.codex-app-server"
        assert load.runtime_of(connection, None) is None


def test_a_restart_a_re_placement_and_a_remote_subagent_keep_the_program_and_its_devices(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The pin holds where a session of the task is placed anew: the next attempt after a capacity refusal (restart),
    the devices a task may move to off its device (re-placement, `load.elsewhere`) and the device of a subagent on
    another device (`operations.placement.device_for`) - only devices that announce the program's runtime, and the
    access order of every new session stays the pinned one."""
    desk = _desk(keys)
    _obeying(keys, "agent.codex-app-server")
    desk.online(keys.issuer)  # a second device of the workgroup that does not run the program
    assert _put(keys, CODEX_KEY).status_code == 200
    task, session = desk.started()
    assert keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session) == [(keys.device.id,)]
    failed = {"trigger": "start", "reason": "combination_unavailable", "detail": "credential"}
    assert _order(keys, session)[3] == failed
    # restart: the device refuses for capacity; the attempt never goes to the device without the runtime
    desk.walk(session, "vm_assigning")
    desk.transition(session, "failed", "capacity_exhausted")
    attempt = mains(desk, task)[-1][0]
    assert attempt != session
    assert keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", attempt)[0][0] in (None, keys.device.id)
    assert keys.issuer.id not in {
        str(row[0]) for row in keys.rows("SELECT device_id FROM hub.session WHERE task_id = %s", task)
    }
    assert _pinned(keys, task) == [("codex-app-server", "openai", "api_key")]
    # re-placement: off the program's device there is no other device that runs it
    desk.online(keys.device)  # its heartbeat after the refusal: a candidate again
    desk.online(keys.issuer)
    now = desk.hub.clock()

    def source(device: Actor) -> load.Source:
        kind, org = keys.rows("SELECT kind, owner_org::text FROM hub.device WHERE id = %s", device.id)[0]
        return load.Source(device.id, kind, org)

    with keys.hub.pool.connection() as connection:
        moved = load.elsewhere(
            connection,
            desk.wg,
            source(keys.device),
            now,
            task_id=task,
            owner=keys.bill.scene.writer.id,
            online_seconds=60,
        )
        assert moved.candidates == []
        assert moved.runtime == "agent.codex-app-server"  # the feature that left none (failover reports it)
        _failover_and_no_session(
            keys, connection, task, source=source(keys.device), monkeypatch=monkeypatch, caplog=caplog
        )
        # off the other device, the program's device is the one it moves to
        back = load.elsewhere(
            connection,
            desk.wg,
            source(keys.issuer),
            now,
            task_id=task,
            owner=keys.bill.scene.writer.id,
            online_seconds=60,
        )
        assert [item.device_id for item in back.candidates] == [keys.device.id]
    # a subagent on another device: only a device that runs the program; the parent's device has no room here, so with
    # no other that runs it no device is named and the child waits (rule E-92: never a full device, `placement.Waits`)
    # (every candidate eligible, and only a device other than the parent's with room; both runners take part in the
    # moves, `capacity.move`, ADR-1284 decision 6)
    keys.execute("UPDATE hub.device SET features = features || ARRAY['capacity.move', 'child.program']")
    # both placement branches ask the batched room (`with_room`) once: only the issuer's device has room, in order
    monkeypatch.setattr(
        child_placement,
        "with_room",
        lambda _connection, items, _now: [item for item in items if item.device_id != keys.device.id],
    )
    room_fit = Fit(level=3, new_vm=True)
    monkeypatch.setattr(capacity_room, "eligible", lambda found, _now: [(item, room_fit) for item in found])
    parent = UUID(keys.device.id)

    def child_device() -> UUID | child_placement.Waits | None:
        with keys.hub.pool.connection() as connection:
            pinned_task = lock_task(connection, task)
            assert pinned_task is not None
            return child_placement.device_for(connection, pinned_task, parent, now, 60)

    # the other device does not run the program, the parent's has no room: nothing is named, and the child cannot wait
    # (Review 2 of #2046 at 76f27565, finding 1): the only other device never runs the task's program, so no device
    # could ever start it (`placement.other_mover` asks the pinned runtime) - not routable, its request is denied
    assert child_device() == child_placement.Waits("capacity_exhausted", routable=False)
    # while the switch is off no device is asked for the runtime: the child goes to the device with room
    hub = keys.hub
    settings.bind(dataclasses.replace(hub.config, features=Switches("stg")))
    try:
        assert child_device() == UUID(keys.issuer.id)
    finally:
        settings.bind(hub.config)


def _failover_and_no_session(
    keys: Keys,
    connection: Any,
    task: str,
    *,
    source: load.Source,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Off the program's device (`source`, the only one that runs it): a placement that runs no agent program asks its
    candidates without the runtime filter (`session=False`; no test run or CI check is handed off a device since the
    ADR-631 addendum of 2026-12-12); the failover sweep waits and says why in the placement log (ADR-1027 section 6)."""
    desk, now = _desk(keys), _desk(keys).hub.clock()
    owner = keys.bill.scene.writer.id
    handed = load.elsewhere(
        connection, desk.wg, source, now, task_id=task, owner=owner, online_seconds=60, session=False
    )
    assert ([item.device_id for item in handed.candidates], handed.runtime) == ([keys.issuer.id], None)
    failed = sweep_module.Failed(source.device_id, source.kind, source.owner_org, now)
    row = lock_task(connection, task)
    assert row is not None
    with caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
        assert sweep_module.target(connection, row, failed, now, 60) is None
    assert (
        f"scheduler.waiting task={task} reason=combination_unavailable detail=device_runtime"
        " runtime=agent.codex-app-server"
    ) in caplog.text
    caplog.clear()
    with monkeypatch.context() as patched, caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
        patched.setattr(load, "elsewhere", lambda *_args, **_kwargs: load.Inputs([]))
        assert sweep_module.target(connection, row, failed, now, 60) is None
    assert "scheduler.waiting" not in caplog.text  # no candidate for another reason: nothing of the program


def access_inputs(connection: Any, desk: Desk, task: str) -> list[Any]:
    return load.inputs(connection, desk.wg, desk.hub.clock(), 60, task=task).candidates


# --- the pure parts ---


def test_effective_and_the_request_rules() -> None:
    on, off = Switches("dev", frozenset({MULTI_AGENT})), OFF
    codex = combinations.find("codex-app-server", "openai", "subscription")
    assert pinning.effective(None, on) == pinning.Effective()
    assert pinning.effective(ALLOWED[0], off) == pinning.Effective()
    assert pinning.effective(codex, off) == pinning.Effective(unavailable="feature_off")
    assert pinning.effective(codex, on) == pinning.Effective(combination=codex)
    named = pinning.Requested({"agent_program": "x"}, frozenset({"agent_program"}))
    pinning.refused_fields(named, on)
    pinning.refused_fields(pinning.NONE, off)
    with pytest.raises(HubError) as error:
        pinning.refused_fields(named, off)
    assert error.value.detail == {"pointers": ["/agent_program"]}
    assert named.names_combination
    assert not pinning.NONE.names_combination


def test_a_captured_task_and_an_analysis_run_the_first_and_the_second_program(keys: Keys) -> None:
    """The owner's decision of 2026-12-14 (ADR-1027): a captured task takes a workgroup default of the second program
    and may name it; the third program it names is refused at `/agent_program`, and a default of the third program
    gives it the first program with the creator's current access."""
    desk, writer = _desk(keys), keys.bill.scene.writer
    assert _put(keys, {**CODEX_KEY, "model_id": None}).status_code == 200

    def captured(**extra: Any) -> Any:
        task = new_id()
        events = desk.task_events(writer, task)[:1]  # only the task.meta: a captured task
        body = {"task_id": task, "wg_id": desk.wg, "events": events, **extra}
        return writer.browser.post("/v1/tasks", json=body)

    taken = captured()
    assert taken.status_code == 200, taken.text
    assert taken.json()["task"]["combination"] == {**CODEX_KEY, "model_id": None}  # the default's program
    codex = captured(**CODEX_KEY)
    assert codex.status_code == 200, codex.text
    assert codex.json()["task"]["combination"] == {**CODEX_KEY, "model_id": None}
    refused = captured(**GOOGLE_KEY)
    assert (refused.status_code, refused.json()["detail"]) == (400, {"pointers": ["/agent_program"]})
    named = captured(**CLAUDE_KEY)
    assert named.status_code == 200, named.text
    assert named.json()["task"]["combination"] == {**CLAUDE_KEY, "model_id": None}
    # a default of the third program does not apply to a captured task
    assert _put(keys, {**GOOGLE_KEY, "model_id": None}).status_code == 200
    third = captured()
    assert third.status_code == 200, third.text
    assert third.json()["task"]["combination"] == {**ALLOWED[0].as_json(None)}
    # a task that is started takes the default's program as before
    started = desk.create(writer)
    assert started.json()["task"]["combination"] == {**GOOGLE_KEY, "model_id": None}
    # an analysis takes the same rule (`limited`, `defaults.within`); a window, a task handled by an orchestrator
    # session and the hosted orchestrator: `test_session_types`
    hub, wg, catalog = keys.hub, UUID(desk.wg), keys.hub.config.model_catalog
    named_codex = pinning.Requested(dict(CODEX_KEY), frozenset(CODEX_KEY))
    named_google = pinning.Requested(dict(GOOGLE_KEY), frozenset(GOOGLE_KEY))
    creator, user, root = _creator(keys), UUID(writer.id), hub.config.platform_root_key
    with hub.pool.connection() as connection:
        assert pinning.for_new_task(connection, wg, pinning.NONE, None, catalog, creator=creator, limited=True) == (
            ALLOWED[0],
            None,
        )
        found = pinning.for_new_task(connection, wg, named_codex, None, catalog, creator=creator, limited=True)
        assert found[0] == combinations.find(*CODEX_KEY.values())
        with pytest.raises(HubError) as error:
            pinning.for_new_task(connection, wg, named_google, None, catalog, creator=creator, limited=True)
        assert error.value.detail == {"pointers": ["/agent_program"]}
        # a default of a program the task runs applies as it is, with its model
        assert defaults.within(connection, wg, user, root, None)[0] == combinations.find(*GOOGLE_KEY.values())
        assert _put(keys, {**CODEX_KEY, "model_id": None}).status_code == 200
        codex_pin = combinations.find(*CODEX_KEY.values())
        assert defaults.within(connection, wg, user, root, combinations.FULL_PROGRAMS) == (codex_pin, None)


@pytest.mark.parametrize(("program", "family"), [("claude-code", "claude"), ("codex-app-server", "openai")])
def test_a_session_of_the_first_or_the_second_program_may_become_the_main_orchestrator(
    keys: Keys, program: str, family: str
) -> None:
    """The owner's decision of 2026-12-14 (ADR-1027): the orchestrator's MCP server is wired for the second program as
    well (`agent_guest.codex_runtime.config_text`), so its pin is no reason `program`."""
    session = str(keys.bill.scene.start_session()[1])
    keys.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " SELECT task_id, %s, %s, 'api_key', %s FROM hub.session WHERE id = %s",
        program,
        family,
        T0,
        session,
    )
    with keys.hub.pool.connection() as connection:
        found = orchestrator.facts(connection, UUID(session))
    assert found.program is False
    assert orchestrator.reason(found) != "program"


def test_a_session_of_the_third_program_never_becomes_the_main_orchestrator(keys: Keys) -> None:
    """ADR-1027 section 13: the orchestrator's MCP server is not wired for the third program (reason `program`)."""
    session = str(keys.bill.scene.start_session()[1])
    with keys.hub.pool.connection() as connection:
        assert orchestrator.facts(connection, UUID(session)).program is False
    keys.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " SELECT task_id, 'antigravity-cli', 'google', 'api_key', %s FROM hub.session WHERE id = %s",
        T0,
        session,
    )
    with keys.hub.pool.connection() as connection:
        found = orchestrator.facts(connection, UUID(session))
    assert found.program is True
    assert orchestrator.reason(found) == "program"
    assert orchestrator.reason(dataclasses.replace(found, program=False)) != "program"
    assert orchestrator.reason(dataclasses.replace(found, analysis=True)) == "analysis"  # the order of REASONS
    with pytest.raises(HubError) as error:
        orchestrator.allowed(found)
    assert (error.value.code, error.value.detail) == ("orchestrator_unavailable", {"reason": "program"})


def test_a_task_without_a_pin_takes_any_offered_model(keys: Keys) -> None:
    with keys.hub.pool.connection() as connection:
        assert pinning.of_task(connection, new_id()) is None
        pinning.check_model(connection, UUID(new_id()), keys.hub.config.model_catalog, DEEPSEEK)
    assert isinstance(Combination("a", "b", "c"), Combination)


@pytest.mark.usefixtures("child_anywhere_off")
def test_a_restart_a_re_placement_and_a_remote_subagent_keep_the_program_and_its_devices_switch_off(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The pin holds where a session of the task is placed anew: the next attempt after a capacity refusal (restart),
    the devices a task may move to off its device (re-placement, `load.elsewhere`) and the device of a subagent on
    another device (`operations.placement.device_for`) - only devices that announce the program's runtime, and the
    access order of every new session stays the pinned one."""
    desk = _desk(keys)
    _obeying(keys, "agent.codex-app-server")
    desk.online(keys.issuer)  # a second device of the workgroup that does not run the program
    assert _put(keys, CODEX_KEY).status_code == 200
    task, session = desk.started()
    assert keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session) == [(keys.device.id,)]
    failed = {"trigger": "start", "reason": "combination_unavailable", "detail": "credential"}
    assert _order(keys, session)[3] == failed
    # restart: the device refuses for capacity; the attempt never goes to the device without the runtime
    desk.walk(session, "vm_assigning")
    desk.transition(session, "failed", "capacity_exhausted")
    attempt = mains(desk, task)[-1][0]
    assert attempt != session
    assert keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", attempt)[0][0] in (None, keys.device.id)
    assert keys.issuer.id not in {
        str(row[0]) for row in keys.rows("SELECT device_id FROM hub.session WHERE task_id = %s", task)
    }
    assert _pinned(keys, task) == [("codex-app-server", "openai", "api_key")]
    # re-placement: off the program's device there is no other device that runs it
    desk.online(keys.device)  # its heartbeat after the refusal: a candidate again
    desk.online(keys.issuer)
    now = desk.hub.clock()

    def source(device: Actor) -> load.Source:
        kind, org = keys.rows("SELECT kind, owner_org::text FROM hub.device WHERE id = %s", device.id)[0]
        return load.Source(device.id, kind, org)

    with keys.hub.pool.connection() as connection:
        moved = load.elsewhere(
            connection,
            desk.wg,
            source(keys.device),
            now,
            task_id=task,
            owner=keys.bill.scene.writer.id,
            online_seconds=60,
        )
        assert moved.candidates == []
        assert moved.runtime == "agent.codex-app-server"  # the feature that left none (failover reports it)
        _failover_and_no_session(
            keys, connection, task, source=source(keys.device), monkeypatch=monkeypatch, caplog=caplog
        )
        # off the other device, the program's device is the one it moves to
        back = load.elsewhere(
            connection,
            desk.wg,
            source(keys.issuer),
            now,
            task_id=task,
            owner=keys.bill.scene.writer.id,
            online_seconds=60,
        )
        assert [item.device_id for item in back.candidates] == [keys.device.id]
    # a subagent on another device: only a device that runs the program, else it stays with its parent
    # (every candidate eligible, and only a device other than the parent's with room; both runners take part in the
    # moves, `capacity.move`, ADR-1284 decision 6)
    keys.execute("UPDATE hub.device SET features = features || ARRAY['capacity.move', 'child.program']")
    # both placement branches ask the batched room (`with_room`) once: only the issuer's device has room, in order
    monkeypatch.setattr(
        child_placement,
        "with_room",
        lambda _connection, items, _now: [item for item in items if item.device_id != keys.device.id],
    )
    room_fit = Fit(level=3, new_vm=True)
    monkeypatch.setattr(capacity_room, "eligible", lambda found, _now: [(item, room_fit) for item in found])
    parent = UUID(keys.device.id)

    def child_device() -> UUID | child_placement.Waits | None:
        with keys.hub.pool.connection() as connection:
            pinned_task = lock_task(connection, task)
            assert pinned_task is not None
            return child_placement.device_for(connection, pinned_task, parent, now, 60)

    assert child_device() == parent  # the other device does not run the program
    # while the switch is off no device is asked for the runtime: the child goes to the device with room
    hub = keys.hub
    settings.bind(dataclasses.replace(hub.config, features=Switches("stg")))
    try:
        assert child_device() == UUID(keys.issuer.id)
    finally:
        settings.bind(hub.config)
