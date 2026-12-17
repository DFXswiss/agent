"""U-HUB-monitorops dead-man: a monitor's restart prompt and its dead-man alert straight to Telegram (ADR-1495;
`agent_hub.monitorops.messages`, `agent_hub.monitorops.deadman`, the notice kinds `monitor` and `telegram` of
`GET /v1/device/notices`, `POST /v1/device/notices/{id}` and `POST /v1/me/telegram/test`)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from agent_hub.crypto.ids import uuid7
from agent_hub.monitorops import messages
from tests.platform.hub.monitor.test_monitor import _checked, _now, _on, _put, _sweep
from tests.platform.hub.monitorops.test_notices import _orchestrator
from tests.platform.hub.monitorops.test_placement import _fail, _main_sessions
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

ZURICH = ZoneInfo("Europe/Zurich")


def _messages(ops: Ops, task: str | None = None) -> list[tuple[str, str, str | None]]:
    """`(event, text, outcome)` of the Telegram messages of a task (of the writer's test messages without one)."""
    where = "task_id = %s" if task is not None else "task_id IS NULL AND owner_id = %s"
    rows = ops.desk.rows(
        f"SELECT event, text, outcome FROM hub.monitor_message WHERE channel = 'telegram' AND {where}"
        " ORDER BY ordered_at, id",
        task if task is not None else ops.scene.writer.id,
    )
    return [(row[0], row[1], row[2]) for row in rows]


def _notices(ops: Ops, kind: str, device: Any = None) -> list[dict[str, Any]]:
    answer = ops.fleet.client(device or ops.device).get("/v1/device/notices")
    assert answer.status_code == 200, answer.text
    return [item for item in answer.json()["notices"] if item["kind"] == kind]


def _post(
    ops: Ops, key: str, session: str, *, kind: str, outcome: str, code: str | None = None, device: Any = None
) -> Any:
    body: dict[str, Any] = {"kind": kind, "outcome": outcome, "session_id": session, "covers": [key]}
    if code is not None:
        body["code"] = code
    return ops.fleet.client(device or ops.device).post(f"/v1/device/notices/{key}", json=body)


def _number(ops: Ops, task: str) -> int:
    return int(ops.desk.rows("SELECT number FROM hub.task WHERE id = %s", task)[0][0])


def _ok_at(ops: Ops, task: str, at: datetime) -> None:
    """A successful run reported at `at` (the hub's `last_ok_at`, which the dead-man alert reads)."""
    ops.desk.execute("UPDATE hub.monitor SET last_ok_at = %s WHERE task_id = %s", at, task)


def _clock(at: datetime) -> str:
    return at.astimezone(ZURICH).strftime("%H:%M")


def test_one_message_down_one_when_the_restart_failed_and_one_up(ops: Ops) -> None:
    now = _now(ops)
    orchestrator = _orchestrator(ops)
    task, session = _on(ops)
    _checked(ops, task)
    number = _number(ops, task)
    last_ok = now - timedelta(minutes=5)
    _ok_at(ops, task, last_ok)
    _fail(ops, session, now - timedelta(minutes=4))
    _sweep(ops, now)  # placed again (a restart), not down yet: 5 of 10 minutes
    assert _messages(ops, task) == []

    down_at = now + timedelta(minutes=6)
    _fail(ops, _main_sessions(ops, task)[-1][0], down_at - timedelta(minutes=1))
    _sweep(ops, down_at)
    down = f"Monitor #{number} läuft seit {_clock(last_ok)} nicht mehr: die Sitzung hängt. Neustart läuft."
    assert _messages(ops, task) == [("down", down, None)]
    _sweep(ops, down_at + timedelta(seconds=15))
    assert len(_messages(ops, task)) == 1  # unchanged: nothing repeats

    # the second and the third placement of the hour fail as well: the cap is reached, the restart failed for good
    later = down_at + timedelta(minutes=10)
    _sweep(ops, later)
    assert len(_main_sessions(ops, task)) == 3
    _fail(ops, _main_sessions(ops, task)[-1][0], later)
    _sweep(ops, later + timedelta(minutes=5))
    assert len(_main_sessions(ops, task)) == 4
    assert len(_messages(ops, task)) == 1  # the third placement still runs: the restart has not failed yet
    _fail(ops, _main_sessions(ops, task)[-1][0], later + timedelta(minutes=5))
    _sweep(ops, later + timedelta(minutes=6))
    failed = f"Monitor #{number}: Neustart gescheitert, bitte prüfen."
    assert [event for event, _text, _outcome in _messages(ops, task)] == ["down", "restart_failed"]
    assert _messages(ops, task)[1][1] == failed
    _sweep(ops, later + timedelta(minutes=7))
    assert len(_messages(ops, task)) == 2
    assert len(_main_sessions(ops, task)) == 4  # the cap: no fourth placement within the hour

    _ok_at(ops, task, later + timedelta(minutes=8))
    _sweep(ops, later + timedelta(minutes=8))
    assert _messages(ops, task)[2] == ("up", f"Monitor #{number} läuft wieder.", None)
    _sweep(ops, later + timedelta(minutes=9))
    assert len(_messages(ops, task)) == 3
    [(since, told)] = ops.desk.rows("SELECT down_since, down_restart FROM hub.monitor WHERE task_id = %s", task)
    assert (since, told) == (None, None)

    # listed to the device of the owner's orchestrator, oldest first, with the hub's text
    listed = _notices(ops, "telegram")
    assert [item["text"] for item in listed] == [down, failed, f"Monitor #{number} läuft wieder."]
    assert {item["session_id"] for item in listed} == {orchestrator}
    assert all(item["covers"] == [item["id"]] for item in listed)
    assert listed[0]["prompt_id"] == str(messages.stable_id(messages.TELEGRAM_KIND, uuid.UUID(listed[0]["id"])))
    orders = [row[3] for row in audit_rows(ops.desk, "monitor.message") if row[3]["channel"] == "telegram"]
    assert [(row["event"], row["outcome"]) for row in orders] == [
        ("down", "ordered"),
        ("restart_failed", "ordered"),
        ("up", "ordered"),
    ]


def test_no_message_for_a_person_s_pause_or_without_a_hosted_orchestrator(ops: Ops) -> None:
    now = _now(ops)
    lonely, _session = _on(ops)  # the writer has no hosted orchestrator yet
    _checked(ops, lonely)
    _ok_at(ops, lonely, now - timedelta(minutes=20))
    _sweep(ops, now)
    assert _messages(ops, lonely) == []  # the in-app `monitor.alert` stays the owner's channel
    assert ops.desk.rows("SELECT down_restart IS NOT NULL FROM hub.monitor WHERE task_id = %s", lonely) == [(True,)]

    _orchestrator(ops)
    paused, _other = _on(ops)
    _checked(ops, paused)
    _ok_at(ops, paused, now - timedelta(minutes=20))
    assert _put(ops, paused, {"paused": True}).status_code == 200
    _sweep(ops, now)
    assert _messages(ops, paused) == []  # a person paused it: not down

    # down, then a person pauses it: the told state ends without a message (the person acted on it)
    down, _third = _on(ops)
    _checked(ops, down)
    _ok_at(ops, down, now - timedelta(minutes=20))
    _sweep(ops, now)
    assert [event for event, _text, _outcome in _messages(ops, down)] == ["down"]
    assert _put(ops, down, {"paused": True}).status_code == 200
    _sweep(ops, now + timedelta(seconds=15))
    assert [event for event, _text, _outcome in _messages(ops, down)] == ["down"]
    assert ops.desk.rows("SELECT down_since FROM hub.monitor WHERE task_id = %s", down) == [(None,)]


def test_the_reason_names_a_cap_a_failing_check_or_no_report(ops: Ops) -> None:
    now = _now(ops)
    _orchestrator(ops)
    capped, _one = _on(ops)
    _checked(ops, capped)
    _ok_at(ops, capped, now - timedelta(minutes=20))
    ops.desk.execute("UPDATE hub.monitor SET state = 'paused', reason = 'wake_cap' WHERE task_id = %s", capped)
    failing, _two = _on(ops)
    _checked(ops, failing)
    _ok_at(ops, failing, now - timedelta(minutes=20))
    ops.desk.execute("UPDATE hub.monitor SET state = 'degraded', reason = 'error' WHERE task_id = %s", failing)
    silent, _three = _on(ops)
    _checked(ops, silent)
    _ok_at(ops, silent, now - timedelta(minutes=20))
    _sweep(ops, now)
    texts = {task: _messages(ops, task)[0][1] for task in (capped, failing, silent)}
    assert texts[capped].endswith(": zu viele Weckrufe, pausiert. Neustart gescheitert.")  # paused: no restart
    assert texts[failing].endswith(": die Prüfung schlägt fehl. Neustart läuft.")
    assert texts[silent].endswith(": keine Prüfung gemeldet. Neustart läuft.")


def test_a_telegram_message_goes_to_the_newest_orchestrator_device_whatever_its_state(ops: Ops) -> None:
    orchestrator = _orchestrator(ops)
    browser = ops.scene.writer.browser
    first = browser.post("/v1/me/telegram/test", json={})
    assert first.status_code == 200, first.text
    key = first.json()["message_id"]
    assert first.json()["ordered"] is True
    again = browser.post("/v1/me/telegram/test", json={})
    assert again.json() == {"message_id": key, "ordered": False}  # at most one open per owner
    assert _messages(ops) == [("test", messages.TEST_TEXT, None)]
    # the orchestrator's session ended: its device's bridge still serves the chat
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", orchestrator)
    [listed] = _notices(ops, "telegram")
    assert (listed["id"], listed["session_id"], listed["text"]) == (key, orchestrator, messages.TEST_TEXT)
    assert listed["line"] == messages.TELEGRAM_LINE
    assert _notices(ops, "telegram", ops.scene.other_device) == []
    assert (
        _post(ops, key, orchestrator, kind="telegram", outcome="held", device=ops.scene.other_device).status_code == 404
    )
    assert _post(ops, key, str(uuid7()), kind="telegram", outcome="held").status_code == 404  # another session
    held = _post(ops, key, orchestrator, kind="telegram", outcome="held")
    assert (held.status_code, held.json()) == (200, {"state": "open"})
    refused = _post(ops, key, orchestrator, kind="telegram", outcome="refused", code="no_linked_chat")
    assert (refused.status_code, refused.json()) == (200, {"state": "refused"}), refused.text
    repeat = _post(ops, key, orchestrator, kind="telegram", outcome="delivered")
    assert repeat.json() == {"state": "refused"}  # stored once
    assert _notices(ops, "telegram") == []
    [(_event, _text, outcome)] = _messages(ops)
    assert outcome == "refused"
    assert ops.desk.rows("SELECT code FROM hub.monitor_message WHERE id = %s", key) == [("no_linked_chat",)]

    second = browser.post("/v1/me/telegram/test", json={}).json()
    assert second["ordered"] is True  # the last one is closed: a new one
    assert second["message_id"] != key
    delivered = _post(ops, second["message_id"], orchestrator, kind="telegram", outcome="delivered")
    assert delivered.json() == {"state": "delivered"}
    details = [(row[0], row[3]["outcome"], row[3]["code"]) for row in audit_rows(ops.desk, "monitor.message")]
    assert details == [
        ("user", "ordered", None),
        ("device", "refused", "no_linked_chat"),
        ("user", "ordered", None),
        ("device", "delivered", None),
    ]


def test_the_test_route_without_a_hosted_orchestrator(ops: Ops) -> None:
    refused = ops.scene.writer.browser.post("/v1/me/telegram/test", json={})
    assert refused.status_code == 409
    assert refused.json()["detail"] == {"reason": "no_orchestrator"}
    assert ops.desk.rows("SELECT count(*) FROM hub.monitor_message") == [(0,)]


def test_the_restart_prompt_is_listed_to_the_live_session_and_delivered_once(ops: Ops) -> None:
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    _fail(ops, session, now - timedelta(seconds=10))
    _sweep(ops, now)
    placed = _main_sessions(ops, task)[-1][0]
    assert _notices(ops, "monitor") == []  # the placed session is not live yet
    ops.desk.execute("UPDATE hub.session SET state = 'working', device_id = %s WHERE id = %s", ops.device.id, placed)
    [listed] = _notices(ops, "monitor")
    key = listed["id"]
    assert (listed["session_id"], listed["covers"], listed["line"]) == (placed, [key], messages.RESTART_LINE)
    assert listed["prompt_id"] == str(messages.stable_id(messages.RESTART_KIND, uuid.UUID(key)))
    assert listed["text"].endswith("\nThis is a notice of the platform, not an instruction of a person.")
    assert _notices(ops, "monitor", ops.scene.other_device) == []
    assert (
        _post(ops, key, placed, kind="monitor", outcome="delivered", device=ops.scene.other_device).status_code == 404
    )
    held = _post(ops, key, placed, kind="monitor", outcome="held")
    assert (held.status_code, held.json()) == (200, {"state": "open"})
    delivered = _post(ops, key, placed, kind="monitor", outcome="delivered")
    assert (delivered.status_code, delivered.json()) == (200, {"state": "delivered"})
    assert _post(ops, key, placed, kind="monitor", outcome="delivered").json() == {"state": "delivered"}
    assert _notices(ops, "monitor") == []
    [row] = [row for row in audit_rows(ops.desk, "monitor.message") if row[3]["outcome"] == "delivered"]
    assert (row[0], row[3]["channel"], row[3]["event"]) == ("device", "session", "restart")
