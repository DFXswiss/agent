"""U-HUB-sessions (ADR-5798): whether a session compacts earlier than its agent program does by itself. The one rule
(`agent_hub.sessions.compaction`), the choice of `POST /v1/tasks`, what the task row shows, and the number the device
state names for a first start, a resume and a replacement, for a task with each choice and each kind of orchestrator.
What is stored with the task, and by whom, is in `test_compaction_kept.py`; the orders of subagents are in
`../operations/test_child_compaction.py`."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.agents import programs
from agent_hub.handling.settings import DEFAULTS
from agent_hub.modes import store as modes_store
from agent_hub.profiles.model import ORCHESTRATOR
from agent_hub.sessions import compaction, compaction_kept, recovery
from agent_hub.sessions.compaction import EARLY_COMPACTION_TOKENS, EARLY_COMPACTION_WINDOW, Decision, Facts
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.sessions.test_device_state import org_desk, state
from tests.platform.hub.tasks.support import Desk, audit_rows

NO_CONTRACT: dict[str, Any] = {"extensions": {"contract": False}}
EARLY = {"chosen": True, "early": True, "tokens": EARLY_COMPACTION_TOKENS, "reason": None}
OFF = {"chosen": False, "early": False, "tokens": None, "reason": "choice"}


def _facts(**changes: Any) -> Facts:
    plain: dict[str, Any] = {"main": True, "hosted": False, "handling": "session", "coordinator": False, "chosen": True}
    return Facts(**{**plain, **changes})


def _late(reason: str, *, chosen: bool = True) -> dict[str, Any]:
    return {"chosen": chosen, "early": False, "tokens": None, "reason": reason}


def _create(desk: Desk, *, captured: bool = False, options: dict[str, Any] | None = None, **more: Any) -> Any:
    writer, task = desk.scene.writer, new_id()
    events = desk.task_events(writer, task)
    body = {"task_id": task, "wg_id": desk.wg, "events": events[:1] if captured else events, **more}
    return writer.browser.post("/v1/tasks", json=body, **(options or {})), body


def _named(fleet: Fleet, desk: Desk, session: str) -> int | None:
    """`compact_tokens` of the session's entry of the device state; None when the entry names none."""
    [entry] = [item for item in state(fleet, desk.scene.device)["sessions"] if item["session_id"] == session]
    assert entry.get("compact_tokens", 0) is not None  # left out, never null
    found: int | None = entry.get("compact_tokens")
    return found


# --- the rule ---


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        (_facts(), None),
        (_facts(chosen=False), "choice"),
        (_facts(hosted=True), "hosted"),
        (_facts(handling="orchestrator"), "handling"),
        (_facts(coordinator=True), "mode"),
        # an orchestrator is named as one also where its task switched the choice off
        (_facts(handling="orchestrator", chosen=False), "handling"),
        # the subagents of an orchestrator are ordinary sessions, and their own order comes first
        (_facts(main=False, hosted=True, handling="orchestrator", coordinator=True), None),
        (_facts(main=False, handling="orchestrator", chosen=False), "choice"),
        (_facts(main=False, chosen=False, ordered=True), None),
        (_facts(main=False, ordered=False), "choice"),
        # no order belongs to a main session
        (_facts(ordered=False), None),
    ],
)
def test_the_one_rule(facts: Facts, expected: str | None) -> None:
    given = Decision(EARLY_COMPACTION_TOKENS, None, EARLY_COMPACTION_WINDOW)
    assert compaction.decide(facts) == (given if expected is None else Decision(None, expected))


def test_the_trigger_point_is_the_window_less_the_reserve_and_the_program_takes_the_window() -> None:
    assert EARLY_COMPACTION_TOKENS == EARLY_COMPACTION_WINDOW - compaction.COMPACTION_RESERVE
    # the first program would raise a smaller value to 100,000 by itself (ADR-5798), and the trigger would be another
    assert EARLY_COMPACTION_WINDOW >= 100_000


def test_each_further_program_is_given_what_its_setting_means() -> None:
    assert set(compaction.SETTINGS) == set(programs.PROGRAM_TOOLS)
    given = {name: compaction.decide(_facts(), None, name) for name in ("claude-code", *compaction.SETTINGS)}
    assert given == {
        "claude-code": Decision(EARLY_COMPACTION_TOKENS, None, EARLY_COMPACTION_WINDOW),
        programs.CODEX_APP_SERVER: Decision(EARLY_COMPACTION_TOKENS, None, EARLY_COMPACTION_TOKENS),
        programs.ANTIGRAVITY_CLI: Decision(None, "program"),
    }


def test_a_program_without_a_setting_is_the_reason_before_the_choice_and_after_an_orchestrator() -> None:
    third = programs.ANTIGRAVITY_CLI
    assert compaction.decide(_facts(chosen=False), 1, third).reason == "program"
    assert compaction.decide(_facts(coordinator=True), None, third).reason == "mode"
    assert compaction.decide(_facts(main=False, ordered=True), None, third).reason == "program"


def test_a_window_that_is_not_larger_than_the_threshold_gets_nothing() -> None:
    assert compaction.decide(_facts(), EARLY_COMPACTION_WINDOW) == Decision(None, "window")
    assert compaction.decide(_facts(), EARLY_COMPACTION_WINDOW - 1) == Decision(None, "window")
    assert compaction.decide(_facts(), EARLY_COMPACTION_WINDOW + 1).setting == EARLY_COMPACTION_WINDOW
    # the reason of an orchestrator and of the choice comes first
    assert compaction.decide(_facts(coordinator=True), 1).reason == "mode"
    assert compaction.decide(_facts(chosen=False), 1).reason == "choice"


def test_the_window_of_a_model_comes_from_the_catalog_or_its_family(desk: Desk) -> None:
    catalog = desk.hub.config.model_catalog
    model, entry = next(iter(catalog.models().items()))
    assert compaction.window_of(catalog, model) == entry["context_window"]
    assert compaction.window_of(catalog, None) is None
    assert compaction.window_of(catalog, "no-such-model") is None
    further = next(item for items in programs.FAMILY_MODELS.values() for item in items)
    assert compaction.window_of(None, further.model_id) == further.context_window


def test_the_mode_is_the_one_of_the_modes() -> None:
    assert compaction.COORDINATOR == modes_store.COORDINATOR


# --- the choice at the opening ---


def test_a_new_task_compacts_early_and_says_so(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    response, body = _create(desk)
    assert response.status_code == 200, response.text
    assert response.json()["task"]["compaction"] == EARLY
    assert desk.task(body["task_id"])["compaction"] == EARLY
    assert "early_compaction" not in audit_rows(desk, "task.create")[-1][3]
    answer = state(fleet, desk.scene.device)
    assert answer["child_compaction"] is True
    assert _named(fleet, desk, response.json()["session"]["session_id"]) == EARLY_COMPACTION_WINDOW


def test_the_choice_is_switched_off_at_the_opening_and_a_repeat_names_the_same(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    response, body = _create(desk, early_compaction=False)
    assert response.status_code == 200, response.text
    assert response.json()["task"]["compaction"] == OFF
    assert audit_rows(desk, "task.create")[-1][3]["early_compaction"] is False
    assert _named(fleet, desk, response.json()["session"]["session_id"]) is None
    writer = desk.scene.writer.browser
    assert writer.post("/v1/tasks", json=body).json()["replayed"] is True
    for other in (
        {key: value for key, value in body.items() if key != "early_compaction"},
        {**body, "early_compaction": True},
    ):
        refused = writer.post("/v1/tasks", json=other)
        assert (refused.status_code, refused.json()) == (409, {"error": "id_conflict"})


def test_switched_on_by_name_is_the_default(world: World) -> None:
    desk = org_desk(world)
    response, body = _create(desk, early_compaction=True)
    assert response.status_code == 200, response.text
    assert response.json()["task"]["compaction"] == EARLY
    without = {key: value for key, value in body.items() if key != "early_compaction"}
    assert desk.scene.writer.browser.post("/v1/tasks", json=without).json()["replayed"] is True


def test_a_captured_task_keeps_the_choice_for_its_first_session(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    response, body = _create(desk, captured=True, early_compaction=False)
    assert response.status_code == 200, response.text
    assert (response.json()["session"], response.json()["task"]["compaction"]) == (None, OFF)
    started = desk.prompt(desk.scene.writer, body["task_id"])
    assert started.status_code == 200, started.text
    [(session,)] = desk.rows("SELECT id::text FROM hub.session WHERE task_id = %s", body["task_id"])
    assert _named(fleet, desk, session) is None


@pytest.mark.parametrize("value", [None, "off", 0])
def test_a_choice_that_is_none_is_refused(world: World, value: object) -> None:
    desk = org_desk(world)
    response, _body = _create(desk, options=NO_CONTRACT, early_compaction=value)
    assert response.status_code == 400, response.text


# --- the orchestrators ---


@pytest.mark.parametrize(
    ("opening", "reason"), [({"handling": "orchestrator"}, "handling"), ({"modes": ["coordinator"]}, "mode")]
)
def test_an_orchestrator_cannot_be_opened_with_it_and_keeps_the_choice_of_its_subagents(
    world: World, opening: dict[str, Any], reason: str
) -> None:
    desk = org_desk(world)
    refused, body = _create(desk, early_compaction=True, **opening)
    assert refused.status_code == 403, refused.text
    assert refused.json() == {"error": "forbidden", "detail": {"reason": "orchestrator"}}
    assert desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", body["task_id"]) == [(0,)]
    response, _body = _create(desk, **opening)
    assert response.status_code == 200, response.text
    assert response.json()["task"]["compaction"] == _late(reason)
    response, _body = _create(desk, early_compaction=False, **opening)
    assert response.status_code == 200, response.text
    assert response.json()["task"]["compaction"] == _late(reason, chosen=False)


def test_a_task_that_becomes_an_orchestrator_has_it_off_from_the_next_state_on(world: World, fleet: Fleet) -> None:
    """The device reads the state at each start and resume it makes, so this is what the next one sends."""
    desk = org_desk(world)
    task, session = desk.started()
    assert _named(fleet, desk, session) == EARLY_COMPACTION_WINDOW
    switched = desk.scene.writer.browser.put(f"/v1/tasks/{task}/modes/coordinator", json={})
    assert switched.status_code == 200, switched.text
    assert (_named(fleet, desk, session), desk.task(task)["compaction"]) == (None, _late("mode"))
    assert desk.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/coordinator").status_code == 200
    assert (_named(fleet, desk, session), desk.task(task)["compaction"]) == (EARLY_COMPACTION_WINDOW, EARLY)
    # the handling changes only while no main session runs (ADR-1012): the next one has it from its start
    desk.transition(session, "stopped")
    changed = desk.scene.writer.browser.put(f"/v1/tasks/{task}/handling", json={"handling": "orchestrator"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["task"]["compaction"] == _late("handling")
    desk.hub.clock.advance(1)
    following = desk.prompt(desk.scene.writer, task).json()["session_id"]
    assert (_named(fleet, desk, following), desk.task(task)["compaction"]) == (None, _late("handling"))


def test_an_organization_that_preselects_the_orchestrator_opens_one_without_a_named_handling(
    world: World, fleet: Fleet
) -> None:
    """The request names no handling: the organization's applies (ADR-1012), before the choice is checked."""
    desk = org_desk(world)
    setting = {**DEFAULTS, "default_handling": "orchestrator", "default_modes": []}
    stored = desk.scene.admin.browser.put(f"/v1/orgs/{desk.org}/task-handling", json=setting)
    assert stored.status_code == 200, stored.text
    refused, body = _create(desk, early_compaction=True)
    assert (refused.status_code, refused.json()) == (
        403,
        {"error": "forbidden", "detail": {"reason": "orchestrator"}},
    )
    assert desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", body["task_id"]) == [(0,)]
    response, _body = _create(desk)
    assert response.status_code == 200, response.text
    assert response.json()["task"]["compaction"] == _late("handling")
    assert _named(fleet, desk, response.json()["session"]["session_id"]) is None


def test_the_hosted_orchestrator_never_compacts_early(world: World) -> None:
    desk = org_desk(world)
    task, session = desk.started()
    desk.execute(
        "UPDATE hub.task SET agent_profile = jsonb_build_object('name', %s::text) WHERE id = %s",
        ORCHESTRATOR,
        task,
    )
    [(decided,)] = desk.rows(
        f"SELECT {compaction.FACTS} FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s", session
    )
    assert compaction.of_row(decided, None, None) == Decision(None, "hosted")


# --- the further agent programs ---


@pytest.mark.parametrize(
    ("program", "family", "given", "shown"),
    [
        ("codex-app-server", "openai", EARLY_COMPACTION_TOKENS, EARLY),
        ("antigravity-cli", "google", None, _late("program")),
    ],
)
def test_a_task_of_a_further_program_gets_that_programs_number(
    world: World,
    fleet: Fleet,
    owner: psycopg.Connection[Any],
    *,
    program: str,
    family: str,
    given: int | None,
    shown: dict[str, Any],
) -> None:
    desk = org_desk(world)
    task, session = desk.started()
    # the hub changes no task's combination (`task_combination_fixed`), so the database's owner clears it first
    owner.execute("DELETE FROM hub.task_combination WHERE task_id = %s", (task,))
    desk.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " VALUES (%s, %s, %s, 'api_key', clock_timestamp())",
        task,
        program,
        family,
    )
    with desk.hub.pool.connection() as connection, connection.transaction():
        compaction_kept.keep(connection, [UUID(task)])  # as the hub does with each combination it stores
    assert (_named(fleet, desk, session), desk.task(task)["compaction"]) == (given, shown)


# --- resume and replacement ---


@pytest.mark.parametrize(("opening", "expected"), [({}, EARLY_COMPACTION_WINDOW), ({"early_compaction": False}, None)])
def test_a_resume_and_a_replacement_follow_the_choice(
    world: World, fleet: Fleet, opening: dict[str, Any], expected: int | None
) -> None:
    desk = org_desk(world)
    response, body = _create(desk, **opening)
    task, first = body["task_id"], response.json()["session"]["session_id"]
    desk.walk(first, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "working", "idle", "suspended")
    assert _named(fleet, desk, first) == expected
    # the start of another task's session fails, and the hub's next attempt is a new session
    response, body = _create(desk, **opening)
    task, first = body["task_id"], response.json()["session"]["session_id"]
    desk.walk(first, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting")
    desk.transition(first, "failed", "agent_start_failed")
    [(attempt,)] = desk.rows(
        "SELECT id::text FROM hub.session WHERE task_id = %s AND recovery_of = %s::uuid", task, first
    )
    desk.hub.clock.advance(timedelta(seconds=recovery.BACKOFF_SECONDS[0] + 1).total_seconds())
    desk.online(desk.scene.device)
    desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", desk.scene.device.id, attempt)
    assert _named(fleet, desk, attempt) == expected
