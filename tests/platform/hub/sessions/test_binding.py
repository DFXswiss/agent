"""U-HUB-tasks (ADR-791): the model binding of a session - bound once by its first transition that reports a model
access, never changed afterwards (also refused by the database), named on the session row and handed to the device in
`GET /v1/device/state`, also to a successor after a device failure or a failed attempt; the failure reason
`model_not_allowed` ends the task without an automatic next attempt; migration `0101_session_model_binding` binds
the live sessions and admits the context reason `model_family_changed`."""

from __future__ import annotations

import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.handling.settings import DEFAULTS
from agent_hub.models.families import FAMILIES
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.sessions.test_device_state import org_desk, state
from tests.platform.hub.tasks.support import Desk

PLATFORM_MODEL = "deepseek/deepseek-v4.1-flash-1017"
PLATFORM_NAMED = {"model_id": PLATFORM_MODEL, "model_label": "DeepSeek V4.1 Flash"}
OPUS = "claude-opus-5-5"
ROLE_MODEL = DEFAULTS["session_model"]
"""The role model a task created without a model stores while its organization has no setting (ADR-1012 section 4)."""
OWNER_MODEL = "claude-sonnet-5-5"
"""The owner's settings model: never DFX's `session_model`, so the role model's precedence shows for both defaults."""
BOUND = "SELECT bound_family, bound_model_id FROM hub.session WHERE id = %s"
MIGRATIONS = Path(migrate.__file__).with_name("migrations")
AT = datetime(2026, 12, 7, 23, 0, tzinfo=UTC)


def bound(desk: Desk, session: str) -> tuple[Any, ...]:
    return tuple(desk.rows(BOUND, session)[0])


def test_the_families_of_the_accesses() -> None:
    assert FAMILIES == {"subscription": "claude", "api_key": "claude", "platform": "openrouter"}


def test_the_first_reported_access_binds_the_session_for_good(desk: Desk) -> None:
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "vm_ready")
    assert bound(desk, session) == (None, None)
    assert desk.session(session)["binding"] is None
    desk.transition(session, "sandbox_ready", model_access="platform", model_id=PLATFORM_MODEL)
    assert bound(desk, session) == ("openrouter", PLATFORM_MODEL)
    assert desk.session(session)["binding"] == {"family": "openrouter", **PLATFORM_NAMED}
    # a later report of another access and model (the incident: a subscription) changes the access, never the binding
    desk.transition(session, "agent_starting", model_access="subscription", model_id=OPUS)
    row = desk.session(session)
    assert (row["model_access"], row["model_id"]) == ("subscription", OPUS)
    assert row["binding"] == {"family": "openrouter", **PLATFORM_NAMED}
    assert desk.task(task)["state"] == "starting"


@pytest.mark.parametrize("access", ["subscription", "api_key"])
def test_a_claude_access_without_a_model_binds_the_family_default(desk: Desk, access: str) -> None:
    _task, session = desk.started()
    desk.transition(session, "vm_assigning", model_access=access)
    assert bound(desk, session) == ("claude", None)
    desk.transition(session, "vm_ready", model_access=access, model_id=OPUS)
    assert bound(desk, session) == ("claude", None)  # bound already: the model reported later binds nothing


@pytest.mark.parametrize(
    ("program", "family", "own"),
    [
        ("codex-app-server", "openai", False),
        ("codex-app-server", "openai", True),
        ("antigravity-cli", "google", False),
        ("claude-code", "claude", False),
    ],
)
def test_the_row_names_the_family_of_the_sessions_combination(
    desk: Desk, migrated_db: HubDatabase, program: str, family: str, own: bool
) -> None:
    """The measured defect of 2026-12-27: the access kinds have the same names for every family, so a session of the
    second program was shown as one on the first program's subscriptions. `own`: a reviewer with its own combination in
    a task of the first program (ADR-1882), else the pin of the task (ADR-1027)."""
    task, session = desk.started()
    if own:
        desk.execute(
            "INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id,"
            " created_at) VALUES (%s, %s, %s, 'subscription', 'gpt-6.3-astra', %s)",
            session,
            program,
            family,
            desk.hub.clock(),
        )
    else:
        with migrated_db.admin() as admin:  # the hub's own role never changes nor removes a pin
            admin.execute("DELETE FROM hub.task_combination WHERE task_id = %s", (task,))
        desk.execute(
            "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
            " VALUES (%s, %s, %s, 'subscription', %s)",
            task,
            program,
            family,
            desk.hub.clock(),
        )
    assert desk.session(session)["binding"] is None  # not bound yet
    desk.transition(session, "vm_assigning", model_access="subscription", model_id="gpt-6.3-astra")
    named = {"model_id": "gpt-6.3-astra", "model_label": "GPT-6.3 Astra"}
    assert desk.session(session)["binding"] == {"family": family, **named}
    assert bound(desk, session) == ("claude", "gpt-6.3-astra")  # the column tells the access kinds apart, as before


def test_the_database_refuses_to_change_a_binding(desk: Desk) -> None:
    _task, session = desk.started()
    desk.transition(session, "vm_assigning", model_access="platform", model_id=PLATFORM_MODEL)
    for change in ("bound_family = 'claude'", f"bound_model_id = '{OPUS}'", "bound_model_id = NULL"):
        with pytest.raises(psycopg.errors.RaiseException, match="never changes"):
            desk.execute(f"UPDATE hub.session SET {change} WHERE id = %s", session)
    desk.execute("UPDATE hub.session SET bound_family = 'openrouter' WHERE id = %s", session)  # the same value
    assert bound(desk, session) == ("openrouter", PLATFORM_MODEL)
    with pytest.raises(psycopg.errors.CheckViolation):  # a model without its family
        desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, bound_model_id)"
            " SELECT %s, task_id, org_id, wg_id, owner_id, 0, 'requested', created_at, 'x' FROM hub.session"
            " WHERE id = %s",
            new_id(),
            session,
        )


def test_the_device_state_hands_the_binding_to_the_device(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    _task, session = desk.started()
    assert "binding" not in state(fleet, desk.scene.device)["sessions"][0]
    desk.transition(session, "vm_assigning", model_access="platform", model_id=PLATFORM_MODEL)
    [item] = state(fleet, desk.scene.device)["sessions"]
    assert item["binding"] == {"family": "openrouter", "model_id": PLATFORM_MODEL}
    # the owner's settings change: the binding stays what the session was started on; the preferred model stays the
    # task's role model (DFX's `session_model`, ADR-1012 section 4), which comes before the owner's model
    desk.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at)"
        " VALUES (%s, 'subscription', %s, 'de', %s)",
        desk.scene.writer.id,
        OWNER_MODEL,
        desk.hub.clock(),
    )
    [item] = state(fleet, desk.scene.device)["sessions"]
    assert (item["model_access_pref"], item["model_id_pref"]) == ("subscription", ROLE_MODEL)
    assert item["binding"] == {"family": "openrouter", "model_id": PLATFORM_MODEL}


def test_a_successor_after_a_failure_carries_the_binding_of_the_session_it_continues(
    world: World, fleet: Fleet
) -> None:
    desk = org_desk(world)
    task, lost = desk.started()
    desk.transition(lost, "vm_assigning", model_access="platform", model_id=PLATFORM_MODEL)
    successor = new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at,"
        " failover_of) VALUES (%s, %s, %s, %s, %s, %s, 0, 'requested', %s, %s)",
        successor,
        task,
        desk.org,
        desk.wg,
        desk.scene.writer.id,
        desk.scene.device.id,
        desk.hub.clock(),
        lost,
    )
    entries = {item["session_id"]: item for item in state(fleet, desk.scene.device)["sessions"]}
    assert entries[successor]["binding"] == {"family": "openrouter", "model_id": PLATFORM_MODEL}
    assert bound(desk, successor) == (None, None)
    # its own report binds it; its own binding is what the device gets from then on
    desk.transition(successor, "vm_assigning", model_access="platform", model_id=PLATFORM_MODEL)
    assert bound(desk, successor) == ("openrouter", PLATFORM_MODEL)
    entries = {item["session_id"]: item for item in state(fleet, desk.scene.device)["sessions"]}
    assert entries[successor]["binding"] == {"family": "openrouter", "model_id": PLATFORM_MODEL}


def test_model_not_allowed_ends_the_task_without_an_automatic_attempt(desk: Desk) -> None:
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working", "idle")
    desk.transition(session, "failed", "model_not_allowed", model_access="subscription")
    detail = desk.task(task)
    assert (detail["state"], detail["state_reason"]) == ("failed", "model_not_allowed")
    row = desk.session(session)
    assert (row["state"], row["state_reason"]) == ("failed", "model_not_allowed")
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task)[0][0] == 1


def _session(writer: psycopg.Connection[Any], state_: str, access: str | None, model: str | None) -> uuid.UUID:
    found = uuid.uuid4()
    writer.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, model_access,"
        " model_id) VALUES (%s, %s, %s, %s, %s, 0, %s, %s, %s, %s)",
        (found, uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), state_, AT, access, model),
    )
    return found


def test_0101_session_model_binding_binds_the_live_sessions_to_what_they_reported(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    """A live session is bound to its access's family and its model - a session served across families before
    (a model of DFX access next to the access `subscription`) is bound so that the runner ends it; an ended session
    and one that reported no access keep no binding; a malformed model binds the family only."""
    previous = tmp_path / "previous"
    previous.mkdir()
    names = sorted(path.name for path in MIGRATIONS.glob("*.sql") if path.name < "0101_session_model_binding")
    for name in names:
        shutil.copy(MIGRATIONS / name, previous / name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(names)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        platform = _session(writer, "idle", "platform", PLATFORM_MODEL)
        crossed = _session(writer, "idle", "subscription", PLATFORM_MODEL)
        default = _session(writer, "suspended", "subscription", None)
        malformed = _session(writer, "working", "api_key", " no model")
        ended = _session(writer, "failed", "platform", PLATFORM_MODEL)
        unreported = _session(writer, "requested", None, None)
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        rows = writer.execute("SELECT id, bound_family, bound_model_id FROM hub.session").fetchall()
    found = {row[0]: tuple(row[1:]) for row in rows}
    assert found == {
        platform: ("openrouter", PLATFORM_MODEL),
        crossed: ("claude", PLATFORM_MODEL),
        default: ("claude", None),
        malformed: ("claude", None),
        ended: (None, None),
        unreported: (None, None),
    }
    # the new fallback reason is a fallback reason only
    change = "UPDATE hub.session SET context_restore = %s, context_reason = 'model_family_changed' WHERE id = %s"
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute(change, ("fallback", default))
        with pytest.raises(psycopg.errors.CheckViolation):
            writer.execute(change, ("restored", platform))
