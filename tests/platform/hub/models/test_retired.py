"""U-HUB-models (ADR-1027 amendment of 2026-12-29): a model its provider retired is passed over, for both agent programs
alike. Wherever such a model is stored - a subagent's request, the setting for subagents, the task, its role model, the
owner's default, a session's binding, a workgroup's default - the session gets its access and runs the next model named
for it, else its program's default; no access is barred, no session is left without a model or fails for the end day.
The access decision, a child's registration answer, the device state and the runner's own choice name the same model."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.agents import combinations, programs, retirement
from agent_hub.agents.pinning import of_task
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.models import access, allowed
from agent_runner.model import ordered, orders, selection
from agent_runner.sessions import desired as runner_desired
from tests.platform.hub.models.programs import Program, both
from tests.platform.hub.models.support import Keys, stored_models
from tests.platform.hub.models.test_access import CATALOG, T0, _decide, _settings, _task
from tests.platform.hub.models.test_pinned import _desk
from tests.platform.hub.models.test_program_choice import _new, _no_relay, ready

__all__ = ("_no_relay", "ready")  # the fixtures of the choice's suite: a device that runs both programs

DAY = max(entry["retires"] for entry in CATALOG["models"].values() if "retires" in entry)
"""The first day on which the provider of each program has retired a model of the catalog."""


def _gone(program: Program) -> str:
    """A model the provider of `program` retired by `DAY`."""
    if program.family is None:
        listed = CATALOG["access"]["subscription"]["allowed"]
        return next(str(model) for model in listed if CATALOG["models"][model].get("retires", "9") <= DAY)
    return next(item.model_id for item in programs.FAMILY_MODELS[program.family] if item.retires is not None)


def _default(program: Program) -> str | None:
    """The model of a session nobody named a model for: none for the first program, whose own default runs."""
    return None if program.family is None else programs.FAMILY_DEFAULTS[program.family]


@pytest.fixture(autouse=True)
def day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retirement, "today", lambda: DAY)


def _runs(keys: Keys, session: str, *, required: bool = False) -> str | None:
    """The model `session` runs, as every reader of it names it: the decision, the answer to its registration (of the
    first program; the other's is its device entry's), the device state and the runner's choice under the order.
    `required`: a person chose it and it still runs."""
    order = _decide(keys, session, T0)
    assert order is not None
    assert order.kind == "subscription", order
    with keys.hub.pool.connection() as connection:
        facts = access.facts_of(connection, session, T0, keys.hub.config.platform_root_key)
        child = access.model_of(connection, session)
    assert facts is not None
    [entry] = [item for item in keys.state(keys.device)["sessions"] if item["session_id"] == session]
    model: str | None = entry["model_id_pref"]
    assert facts.model == model
    if facts.pinned is None or not facts.pinned.further:
        assert child["model_id"] == model
        assert "source" not in child  # the setting for subagents is not where the model came from
        assert entry.get("model_required", False) is required
    # every field an older runner may read the model from names the same one
    assert entry.get("binding", {"model_id": model})["model_id"] == model
    if "program" in entry:
        assert entry["program"]["model_id"] == model
    found = runner_desired.parse(entry)
    env = SimpleNamespace(
        catalog=selection.load_catalog(None), device_kind="org", strategies=dict(selection.BUILTIN), context=None
    )
    assert ordered._served(env, found, orders.parse(entry["access"])).model_id == model
    return model


def _reports(keys: Keys, session: str, model: str) -> None:
    """The first transition of `session` that reports its access: it runs on a subscription and on `model`."""
    keys.execute("UPDATE hub.session SET state = 'vm_assigning' WHERE id = %s", session)
    at = format_time(keys.hub.clock())
    body = {"session_id": session, "state": "vm_ready", "reason": None, "at": at}
    body |= {"model_access": "subscription", "model_id": model}
    assert keys.status("session_transition", body, keys.device) == ("ok", None)
    assert keys.rows("SELECT bound_family, bound_model_id FROM hub.session WHERE id = %s", session) == [
        ("claude", model)
    ]


STORED = ("request", "setting", "task", "role", "owner", "binding")


def _store(keys: Keys, program: Program, session: str, where: str, model: str) -> None:
    if where == "owner":
        _settings(keys, "auto", model)
    elif where in ("task", "role"):
        _task(keys, session, model_id=model, model_by_role=where == "role")
    elif where == "binding" and program.family is None:
        keys.execute(
            "UPDATE hub.session SET bound_family = 'claude', bound_model_id = %s WHERE id = %s", model, session
        )
    elif where == "binding":  # a session of the second program is bound by its first report of a model access
        _task(keys, session, model_id=model)
        _reports(keys, session, model)
    else:
        column = "requested_model" if where == "request" else "subagent_setting_model"
        keys.execute(f"UPDATE hub.session SET {column} = %s WHERE id = %s", model, session)


@both
@pytest.mark.parametrize("where", STORED)
def test_a_stored_model_that_ended_gives_the_session_its_programs_default(
    keys: Keys, program: Program, where: str
) -> None:
    program.own(keys, 10, 10)
    session = program.session(keys)
    _store(keys, program, session, where, _gone(program))
    assert _runs(keys, session) == _default(program)


@both
@pytest.mark.parametrize("where", ["request", "setting"])
def test_the_next_model_named_for_the_session_takes_the_place_of_one_that_ended(
    keys: Keys, program: Program, where: str
) -> None:
    program.own(keys, 10, 10)
    session = program.session(keys)
    _store(keys, program, session, where, _gone(program))
    _task(keys, session, model_id=program.model)
    assert _runs(keys, session) == program.model


def _served(program: Program, monkeypatch: pytest.MonkeyPatch) -> str:
    """A model a subscription of `program` runs until the day before `DAY`, on which its provider retires it."""
    if program.family is None:
        return _gone(program)
    models = programs.FAMILY_MODELS[program.family]
    ending = tuple(replace(item, retires=DAY) if item.model_id == program.model else item for item in models)
    monkeypatch.setitem(programs.FAMILY_MODELS, program.family, ending)
    return program.model


@both
def test_a_session_suspended_over_the_end_day_resumes_on_its_programs_default(
    keys: Keys, program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model ran on the subscription before its day; the session was suspended when the day came. It keeps its
    access and resumes on the replacement, which the hub keeps from the report: null for the first program, whose own
    default runs, the family's default for the second. What its conversation began on stays."""
    program.own(keys, 10, 10)
    session, model = program.session(keys), _served(program, monkeypatch)
    _task(keys, session, model_id=model)
    monkeypatch.setattr(retirement, "today", lambda: "2026-01-01")
    before = _decide(keys, session, T0)
    assert _runs(keys, session, required=program.family is None) == model
    _reports(keys, session, model)
    stored = "SELECT model_id, agent_version, bound_model_id, state FROM hub.session WHERE id = %s"

    def report(state: str, **fields: Any) -> tuple[Any, ...]:
        body = {"session_id": session, "state": state, "reason": None, "at": format_time(keys.hub.clock()), **fields}
        assert keys.status("session_transition", body, keys.device) == ("ok", None)
        return keys.rows(stored, session)[0]

    assert report("working", agent_version="2.1.330") == (model, "2.1.330", model, "working")
    assert report("suspended") == (model, "2.1.330", model, "suspended")
    monkeypatch.setattr(retirement, "today", lambda: DAY)
    after = _decide(keys, session, T0)
    assert before is not None
    assert after is not None
    assert (before.kind, before.source) == (after.kind, after.source) == ("subscription", "own")
    replacement = _runs(keys, session)
    assert replacement == _default(program)
    assert replacement != model
    assert report("resuming") == (model, "2.1.330", model, "resuming")  # nothing named: unchanged
    resumed = report("working", model_access="subscription", model_id=replacement)
    assert resumed == (replacement, "2.1.330", model, "working")
    # the binding the device reads follows the decision, not the first report
    assert _runs(keys, session) == replacement


@both
def test_an_organization_with_one_subscription_alone_starts_a_task(keys: Keys, program: Program) -> None:
    """No default, no model named and nothing but one subscription of the organization: the task runs its program, the
    second one on its family's default."""
    program.shared(keys, 10, 10)
    task, session = _new(keys)
    with keys.hub.pool.connection() as connection:
        pinned = of_task(connection, task)
    assert pinned is not None
    assert (pinned.further, pinned.kind) == (program.family is not None, "subscription")
    [entry] = [item for item in keys.state(keys.device)["sessions"] if item["session_id"] == session]
    assert entry["access"]["kind"] == "subscription"
    if program.family is not None:
        assert (entry["program"]["model_id"], entry["model_id_pref"]) == (_default(program), _default(program))
    # and with a role model that ended
    _task(keys, session, model_id=_gone(program), model_by_role=True)
    [entry] = [item for item in keys.state(keys.device)["sessions"] if item["session_id"] == session]
    assert entry["model_id_pref"] == _default(program)


@both
@pytest.mark.parametrize("kind", ["subscription", "api_key"])
def test_a_workgroup_default_whose_model_ended_refuses_no_task(keys: Keys, program: Program, kind: str) -> None:
    combination = next(
        row
        for row in combinations.ALLOWED
        if row.kind == kind and row.further is (program.family is not None) and row.family in (program.family, "claude")
    )
    scene = keys.bill.scene
    keys.execute(
        "INSERT INTO hub.wg_agent_default (wg_id, org_id, agent_program, provider_family, access_kind, model_id,"
        " set_by, set_at) VALUES (%s, %s, %s, %s, %s, %s, NULL, %s)",
        scene.wg,
        keys.org,
        combination.program,
        combination.family,
        kind,
        _gone(program),
        T0,
    )
    response = _desk(keys).create(scene.writer)
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()["task"]["combination"]
    assert (found["agent_program"], found["access_kind"]) == (combination.program, kind)
    assert found["model_id"] != _gone(program)


@both
def test_no_picker_offers_and_no_request_takes_a_model_that_ended(
    keys: Keys, program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    program.own(keys, 10, 10)
    gone, catalog = _gone(program), keys.hub.config.model_catalog

    def listed() -> tuple[bool, list[str]]:
        found = stored_models(keys.hub, keys.bill.scene.writer, keys.org).json()
        reasons = [item["reason"] for item in found["withheld"] if item["model_id"] == gone]
        return gone in [item["model_id"] for item in found["models"]], reasons

    assert listed() == (False, ["retired"])
    with pytest.raises(HubError):
        allowed.check_task(catalog, gone)
    for row in combinations.ALLOWED:
        assert not combinations.model_allowed(catalog, row, gone)
    # before its day it is one of the models
    monkeypatch.setattr(retirement, "today", lambda: "2026-01-01")
    assert listed() == (True, [])
    allowed.check_task(catalog, gone)


def test_no_default_of_a_program_has_an_end_day() -> None:
    """A provider that names a day for a default moves the default first: it is the model every session falls back
    to."""
    models = CATALOG["models"]
    defaults = [*CATALOG["first_program_defaults"].values(), CATALOG["access"]["platform"]["default"]]
    assert all("retires" not in models[model] for model in defaults)
    for family, default in programs.FAMILY_DEFAULTS.items():
        assert [item.retires for item in programs.FAMILY_MODELS[family] if item.model_id == default] in ([], [None])


def test_the_end_days_of_the_family_table_are_the_catalogs() -> None:
    named = {item.model_id: item.retires for items in programs.FAMILY_MODELS.values() for item in items}
    for model, day in named.items():
        assert CATALOG["models"].get(model, {}).get("retires") == day, model
