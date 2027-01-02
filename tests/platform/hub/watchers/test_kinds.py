"""U-HUB-watchers (ADR-906 section 9; work package WM-16a): the notification mechanism of work management - the
registry through which a package adds a kind (`<area>/notification_kinds.py:KINDS`), the split of a row's reference
into its `detail`, the rules of `agent_hub.notifications.work.notify`, and a person's preferences per kind in the
settings (`GET /v1/me`, `PUT /v1/me/settings`)."""

from __future__ import annotations

import contextlib
import re
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

import agent_hub
from agent_hub.app import create_app
from agent_hub.autofix.notification_kinds import KINDS as FIX_KINDS
from agent_hub.automation.notification_kinds import KINDS as AUTOMATION_KINDS
from agent_hub.config import HubConfig
from agent_hub.dates.notification_kinds import KINDS as DUE_KINDS
from agent_hub.features import AUTO_FIX_CONFLICTS, WORK_MANAGEMENT
from agent_hub.me import routes as me_routes
from agent_hub.notifications import kinds, preferences, view, work
from agent_hub.notifications.kinds import NotificationKind
from agent_hub.pulls.notification_kinds import KINDS as BRANCH_KINDS
from agent_hub.registry import RegistryError
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.watchers import notification_kinds as watched
from agent_hub.watchers.notification_kinds import KINDS, reference
from agent_hub.workplan.notification_kinds import KINDS as SPRINT_KINDS
from tests.platform.hub.conftest import SWITCHED_OFF, FixedClock, start_hub, switched_off
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.watchers.support import capture, told
from tests.platform.hub.whiteboards.support import Board

BY = "01930011-0000-7000-8000-000000000011"
EVENT = "01930021-0000-7000-8000-000000000021"
SETTINGS: dict[str, Any] = {"model_access": "auto", "model_id": None, "locale": "en"}
ALL_ON = {
    "assigned": True,
    "branches": True,
    "changed": True,
    "conflict_fixes": True,
    "due": True,
    "mentioned": True,
    "offer": True,
    "rule": True,
    "sprint": True,
    "status": True,
}
"""Every key of the test hub, where work management and auto-fix (ADR-1088, `pr.conflict_unfixable`) are on; `sprint`
is the key of `sprint.state` (ADR-906 section 4, WM-07), `offer` and `rule` those of `task.agent_offer` and
`automation.notice` (section 8, WM-14), `branches` the one of `branch.red` and `branch.green` (ADR-4979) and of
`branch.expiring` (ADR-2852)."""
REGISTERED = {**AUTOMATION_KINDS, **BRANCH_KINDS, **DUE_KINDS, **KINDS, **FIX_KINDS, **SPRINT_KINDS}
"""The kinds the app discovers: automation's (WM-14), the dates' (WM-09, `task.due`), the watchers', auto-fix's
(ADR-1088), the sprints' (WM-07) and those of the red branches (ADR-4979)."""
LATER = "automation.notice"
"""A kind the check admits (WM-14's): the tests that show how a later package adds its kind take it out of the registry
first (`kinds.configure(KINDS)`)."""


def _due(ref: str | None) -> dict[str, Any] | None:
    """The detail of a test kind, as a later package registers one."""
    return {"day": ref} if ref is not None else None


def test_the_four_kinds_of_the_watchers_are_registered(
    hub_config: HubConfig, hub_pool: ConnectionPool[Any], clock: FixedClock
) -> None:
    """The app discovers the kinds when it is built, and a registration out of form stops the build."""
    kinds._state.clear()
    with contextlib.contextmanager(start_hub)(hub_config, hub_pool, clock):
        assert kinds._state["kinds"] == REGISTERED
    assert {name: (entry.preference, entry.collapse, entry.feature) for name, entry in kinds.registered().items()} == {
        "task.due": ("due", False, WORK_MANAGEMENT),
        "task.assigned": ("assigned", False, WORK_MANAGEMENT),
        "task.status": ("status", True, WORK_MANAGEMENT),
        "task.changed": ("changed", True, WORK_MANAGEMENT),
        "task.mentioned": ("mentioned", False, WORK_MANAGEMENT),
        "pr.conflict_unfixable": ("conflict_fixes", False, AUTO_FIX_CONFLICTS),
        "sprint.state": ("sprint", False, WORK_MANAGEMENT),
        "task.agent_offer": ("offer", False, WORK_MANAGEMENT),
        "automation.notice": ("rule", False, WORK_MANAGEMENT),
        "branch.red": ("branches", False, WORK_MANAGEMENT),
        "branch.green": ("branches", False, WORK_MANAGEMENT),
        "branch.expiring": ("branches", False, WORK_MANAGEMENT),
    }
    kinds._state.clear()
    assert kinds.registered() == REGISTERED
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(kinds, "merge_mappings", lambda _point: {"Task Due": KINDS["task.status"]})
        with pytest.raises(RegistryError, match=r"notification_kinds\.py KINDS"):
            create_app(hub_config, pool=hub_pool, clock=clock, run_jobs=False)


@pytest.mark.parametrize(
    "found",
    [
        {"due": NotificationKind("due", _due)},
        {"task.due": "due"},
        {7: NotificationKind("due", _due)},
        {"task.due": NotificationKind("Due day", _due)},
        {"task.due": NotificationKind("due", _due, feature="sprints")},
    ],
)
def test_a_kind_out_of_form_is_refused(found: Any) -> None:
    with pytest.raises(RegistryError, match=r"notification_kinds\.py KINDS"):
        kinds.configure(found)
    assert kinds.registered() == REGISTERED


@pytest.mark.parametrize(
    ("kind", "ref", "detail"),
    [
        ("task.assigned", f"{BY}:", {"by": BY}),
        ("task.assigned", ":", {"by": None}),
        ("task.assigned", f"{BY}:status", None),
        ("task.assigned", BY, None),
        ("task.assigned", None, None),
        ("task.assigned", "bob:", None),
        ("task.status", f"{BY}:status", {"by": BY, "fields": ["status"]}),
        ("task.status", ":status,status_id", {"by": None, "fields": ["status", "status_id"]}),
        ("task.changed", f"{BY}:urgency,topic_id", {"by": BY, "fields": ["urgency", "topic_id"]}),
        ("task.changed", f"{BY}:", None),
        ("task.changed", f"{BY}:Urgency", None),
        ("task.changed", f"{BY}:" + ",".join(["urgency"] * 33), None),
        ("task.changed", f"{BY}:" + ",".join(["urgency"] * 32), {"by": BY, "fields": ["urgency"] * 32}),
        ("task.mentioned", f"{BY}:{EVENT}", {"by": BY, "event": EVENT}),
        ("task.mentioned", f":{EVENT}", {"by": None, "event": EVENT}),
        ("task.mentioned", f"{BY}:status", None),
        ("task.due", "2026-12-11", {"day": "2026-12-11"}),
        (LATER, "2026-12-11", None),
    ],
)
def test_the_reference_of_a_row_is_split_once_by_the_hub(kind: str, ref: str | None, detail: Any) -> None:
    assert view.detail(kind, ref) == detail


def test_a_reference_names_the_acting_person_and_the_kinds_own_part() -> None:
    assert reference(None) == ":"
    assert reference(UUID(BY)) == f"{BY}:"
    assert reference(UUID(BY), "status") == f"{BY}:status"
    assert watched.FIELDS_MAX == 32


def test_a_registered_kind_opens_its_task() -> None:
    org, wg, task = (UUID(f"0193000{n}-0000-7000-8000-00000000000{n}") for n in (1, 2, 3))
    kinds.configure(KINDS)
    for kind in KINDS:
        assert view.target(kind, org, wg, task, ":") == {"kind": "task", "org": str(org), "task": str(task)}
    assert view.target(LATER, org, wg, task, None) == {"kind": "org", "org": str(org)}
    kinds.configure({**KINDS, LATER: NotificationKind("due", _due)})
    assert view.target(LATER, org, wg, task, None) == {"kind": "task", "org": str(org), "task": str(task)}
    assert view.detail(LATER, "2026-12-11") == {"day": "2026-12-11"}


def _task(board: Board, task: str) -> TaskRow:
    scene = board.scene
    return TaskRow(UUID(task), UUID(scene.org), UUID(scene.wg), UUID(scene.writer.id), "idle", None)


def test_a_later_package_adds_its_kind_through_the_mechanism(board: Board) -> None:
    """What WM-07, WM-09 and WM-14 do: register a kind with its preference key and call `notify` with the recipients
    their data names. The kind then has its switch among the preferences and keeps every rule of the mechanism."""
    scene = board.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    hub = scene.world.hub
    switches = hub.config.features
    task = capture(board, writer)
    row = _task(board, task)
    people = [UUID(person.id) for person in (writer, reader, admin)]
    now = hub.clock()

    def send(kind: str, **options: Any) -> list[str]:
        with hub.pool.connection() as connection, connection.transaction():
            rows = work.notify(connection, switches, kind, row, people, now=now, ref="2026-12-11", **options)
            return sorted(str(found.recipient_id) for found in rows)

    kinds.configure({name: entry for name, entry in REGISTERED.items() if name != LATER})
    assert send(LATER, actor=None) == []  # a kind nobody registered is never written
    assert reader.browser.put("/v1/me/settings", json=SETTINGS).status_code == 200
    kinds.configure({**KINDS, LATER: NotificationKind("due", _due)})
    assert preferences.keys(switches) == ["assigned", "changed", "due", "mentioned", "status"]
    assert preferences.keys(SWITCHED_OFF) == []
    # the reader switched the kind off (stored as the settings route stores it; the contracts of the settings and
    # of the route's audit row take the key once the package of the kind adds its property to them)
    with hub.pool.connection() as connection, connection.transaction():
        assert preferences.store(connection, UUID(reader.id), {"due": False}) == {"due": False}
        assert preferences.store(connection, UUID(reader.id), {"due": False}) == {}
    # nobody acted (a job): nobody is left out but who switched the kind off
    assert send(LATER, actor=None) == sorted([writer.id, admin.id])
    # once per recipient, kind, task, reference and time
    assert send(LATER, actor=None) == []
    with hub.pool.connection() as connection, connection.transaction():
        assert work.notify(connection, SWITCHED_OFF, LATER, row, people, actor=None, now=now, ref="x") == []
        assert work.notify(connection, switches, LATER, row, [], actor=None, now=now, ref="y") == []
        acted = work.notify(connection, switches, LATER, row, people[:1], actor=people[0], now=now, ref="z")
        assert acted == []
        effects = Effects()
        work.announce(effects, row.id, now)
        ((signal, ids),) = effects.signals
        assert signal == "work.notified"
        assert [str(found.recipient_id) for found in work.rows_at(connection, row.id, int(ids["at"]))] == sorted(
            [writer.id, admin.id]
        )
    stored = board.rows("SELECT kind, ref, wg_id::text FROM hub.notification WHERE task_id = %s", task)
    assert stored == [(LATER, "2026-12-11", scene.wg)] * 2


CHECK = (
    "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
    " WHERE conrelid = 'hub.notification'::regclass AND conname = 'notification_kind_check'"
)
OWN_KINDS = {"task.assigned", "task.status", "task.changed", "task.mentioned"}
LATER_KINDS = {"task.due", "sprint.state", "task.agent_offer", "automation.notice"}


def _admitted(connection: psycopg.Connection[Any]) -> set[str]:
    found = connection.execute(CHECK).fetchall()
    return set(re.findall(r"'([^']*)'::text", found[0][0]))


def test_the_migration_adds_its_kinds_to_those_the_check_admits(owner: psycopg.Connection[Any]) -> None:
    """The migration writes no list of its own base: a kind another migration admitted before it stays, whatever
    the order the two were written in, and running it again changes nothing."""
    assert _admitted(owner) >= OWN_KINDS | LATER_KINDS
    assert "task.reply" in _admitted(owner)
    text = (Path(agent_hub.__file__).parent / "db/migrations/20261211180947_work_watchers.sql").read_text("utf-8")
    block = text[text.index("DO $kinds$") : text.index("$kinds$;") + len("$kinds$;")]
    owner.execute("ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check")
    owner.execute(
        "ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check"
        " CHECK (kind IN ('task.idle', 'monitor.alert')) NOT VALID"
    )
    owner.execute(block)
    assert _admitted(owner) == {"task.idle", "monitor.alert"} | OWN_KINDS | LATER_KINDS
    owner.execute(block)
    assert _admitted(owner) == {"task.idle", "monitor.alert"} | OWN_KINDS | LATER_KINDS


def _settings(actor: Actor) -> dict[str, Any]:
    response = actor.browser.get("/v1/me")
    assert response.status_code == 200, response.text
    return dict(response.json()["settings"])


def test_a_persons_preferences_per_kind_are_stored_with_the_settings(board: Board) -> None:
    """E-50: stored centrally, answered by `GET /v1/me` and the PUT; a key the person never set is on."""
    reader = board.scene.reader
    assert _settings(reader)["work_notifications"] == ALL_ON
    put = reader.browser.put("/v1/me/settings", json={**SETTINGS, "work_notifications": {"status": False}})
    assert put.status_code == 200, put.text
    assert put.json()["work_notifications"] == {**ALL_ON, "status": False}
    assert _settings(reader)["work_notifications"] == {**ALL_ON, "status": False}
    # the named keys are set, the others stay; a request without the field keeps every preference
    assert reader.browser.put("/v1/me/settings", json={**SETTINGS, "locale": "de"}).status_code == 200
    changed = reader.browser.put(
        "/v1/me/settings", json={**SETTINGS, "work_notifications": {"mentioned": False, "assigned": True}}
    )
    assert changed.json()["work_notifications"] == {**ALL_ON, "status": False, "mentioned": False}
    assert changed.json()["locale"] == "en"
    assert _settings(reader)["work_notifications"] == {**ALL_ON, "status": False, "mentioned": False}
    back = reader.browser.put("/v1/me/settings", json={**SETTINGS, "work_notifications": {"status": True}})
    assert back.json()["work_notifications"] == {**ALL_ON, "mentioned": False}
    # the audit row of a write names the preferences it changed, and only those
    details = [
        {key: value for key, value in row[0].items() if key.startswith("notify_")}
        for row in board.rows(
            "SELECT detail FROM hub.audit WHERE action = 'settings.put' AND actor_id = %s ORDER BY seq", reader.id
        )
    ]
    assert details == [{"notify_status": False}, {}, {"notify_mentioned": False}, {"notify_status": True}]
    # the overwritten value is kept (E-66)
    kept = board.rows(
        "SELECT count(*) FROM hub.row_history WHERE table_name = 'user_settings' AND sel_id = %s"
        " AND old_values ? 'work_notifications'",
        reader.id,
    )
    assert kept[0][0] >= 3
    # another person's preferences are their own
    assert _settings(board.scene.writer)["work_notifications"] == ALL_ON


@pytest.mark.parametrize(
    "value",
    [
        *({}, {"nope": False}, {"status": False, "nope": True}, None, {"status": "off"}, {"Status": False}, [], "all"),
        *({"status": 1}, {"x" * 40: True}, {f"k{index}": True for index in range(65)}),
    ],
)
def test_preferences_out_of_form_are_refused(board: Board, value: Any) -> None:
    reader = board.scene.reader
    refused = reader.browser.put(
        "/v1/me/settings", json={**SETTINGS, "work_notifications": value}, extensions={"contract": False}
    )
    assert refused.status_code == 400, refused.text
    # the refusal points at the field: a key is request text and is never repeated
    assert refused.json() == {"error": "request_invalid", "detail": {"pointers": ["/work_notifications"]}}
    assert _settings(reader)["work_notifications"] == ALL_ON
    assert board.rows("SELECT count(*) FROM hub.audit WHERE action = 'settings.put'") == [(0,)]


@pytest.mark.parametrize(
    "value", [{"Status": True}, {"x" * 40: True}, {f"k{index}": True for index in range(65)}, {"status": 1}, None]
)
def test_the_body_check_refuses_preferences_out_of_form_before_the_route(
    value: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model of the body refuses a key out of form, more keys than `PREFERENCES_MAX`, a value that is no boolean
    and `null` itself, at the field - before the route asks which keys the hub knows."""
    from pydantic import ValidationError  # noqa: PLC0415 - only this test reads the model's errors

    # this test builds no hub, and the last one built in this process may have had the feature off
    monkeypatch.setitem(preferences._state, "taken", True)
    with pytest.raises(ValidationError) as refused:
        me_routes.Settings.model_validate({**SETTINGS, "work_notifications": value})
    assert [error["loc"] for error in refused.value.errors()] == [("work_notifications",)]
    taken = me_routes.Settings.model_validate({**SETTINGS, "work_notifications": {"status": False, "due": True}})
    assert taken.work_notifications == {"status": False, "due": True}


@switched_off
def test_switched_off_the_settings_carry_no_preferences_and_take_none(board: Board) -> None:
    """Off: the settings carry no preferences (the theme stays, owner decision of 2026-12-18), the field is refused
    byte for byte like a field the PUT does not take - whatever its value and whatever else the body holds -, without
    an audit row, and what a person stored while the feature was on stays stored."""
    reader = board.scene.reader
    assert reader.browser.put("/v1/me/settings", json=SETTINGS).status_code == 200
    with board.scene.world.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.user_settings SET work_notifications = '{\"status\": false}' WHERE user_id = %s", (reader.id,)
        )
    # the theme is no field of the switch (owner decision of 2026-12-18): it stays; the preferences do not
    assert set(_settings(reader)) == {"model_access", "model_id", "locale", "fallback", "theme"}
    audited = board.rows("SELECT max(seq) FROM hub.audit")[0][0]
    for value in ({"status": True}, {}, None, "all", {"due": 1}):
        for more in ({}, {"locale": "xx"}, {"model_access": 5, "fallback": None}):
            asked = {**SETTINGS, "work_notifications": value, **more}
            unknown = {**SETTINGS, "nope": value, **more}
            refused, plain = (
                reader.browser.put("/v1/me/settings", json=body, extensions={"contract": False})
                for body in (asked, unknown)
            )
            assert (refused.status_code, refused.content) == (plain.status_code, plain.content), (value, more)
            assert refused.status_code == 400
    # no row of the settings: only the pipeline's record of refused requests, which an unknown field writes alike
    written = board.rows("SELECT DISTINCT action FROM hub.audit WHERE seq > %s", audited)
    assert written in ([], [("request.refused",)]), written
    kept = reader.browser.put("/v1/me/settings", json={**SETTINGS, "locale": "de"})
    assert set(kept.json()) == {"model_access", "model_id", "locale", "fallback", "theme"}
    stored = board.rows("SELECT work_notifications FROM hub.user_settings WHERE user_id = %s", reader.id)
    assert stored == [({"status": False},)]
    assert told(board, reader) == []
