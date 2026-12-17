"""U-HUB-monitorops dead-man: a monitor's restart prompt and its dead-man alert through the owner's hosted orchestrator
(ADR-1495; `agent_hub.monitorops.messages`, `agent_hub.monitorops.deadman`, the notice kind `monitor` of
`GET /v1/device/notices`, `POST /v1/device/notices/{id}` and `POST /v1/me/telegram/test`)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from agent_hub.crypto.ids import uuid7
from agent_hub.monitorops import deadman, messages
from agent_hub.notices import monitor
from tests.platform.hub.monitor.test_monitor import _checked, _now, _on, _put, _sweep
from tests.platform.hub.monitorops.test_notices import _insert, _orchestrator
from tests.platform.hub.monitorops.test_placement import _fail, _main_sessions
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

ZURICH = ZoneInfo("Europe/Zurich")


def _messages(ops: Ops, task: str | None = None) -> list[tuple[str, str, str | None]]:
    """`(event, text, outcome)` of the orchestrator messages of a task (of the writer's test messages without one)."""
    where = "task_id = %s" if task is not None else "task_id IS NULL AND owner_id = %s"
    rows = ops.desk.rows(
        f"SELECT event, text, outcome FROM hub.monitor_message WHERE channel = 'orchestrator' AND {where}"
        " ORDER BY ordered_at, id",
        task if task is not None else ops.scene.writer.id,
    )
    return [(row[0], row[1], row[2]) for row in rows]


def _message_ids(ops: Ops, task: str | None = None) -> list[str]:
    where = "task_id = %s" if task is not None else "task_id IS NULL AND owner_id = %s"
    rows = ops.desk.rows(
        f"SELECT id::text FROM hub.monitor_message WHERE channel = 'orchestrator' AND {where} ORDER BY ordered_at, id",
        task if task is not None else ops.scene.writer.id,
    )
    return [row[0] for row in rows]


def _notices(ops: Ops, device: Any = None, session: str | None = None) -> list[dict[str, Any]]:
    """The notices of the kind `monitor` the device is listed, of one session when named."""
    answer = ops.fleet.client(device or ops.device).get("/v1/device/notices")
    assert answer.status_code == 200, answer.text
    found = [item for item in answer.json()["notices"] if item["kind"] == "monitor"]
    return [item for item in found if session is None or item["session_id"] == session]


def _post(ops: Ops, key: str, session: str, covers: list[str], *, outcome: str, device: Any = None) -> Any:
    body: dict[str, Any] = {"kind": "monitor", "outcome": outcome, "session_id": session, "covers": covers}
    return ops.fleet.client(device or ops.device).post(f"/v1/device/notices/{key}", json=body)


def _number(ops: Ops, task: str) -> int:
    return int(ops.desk.rows("SELECT number FROM hub.task WHERE id = %s", task)[0][0])


def _ok_at(ops: Ops, task: str, at: datetime) -> None:
    """A successful run reported at `at` (the hub's `last_ok_at`, which the dead-man alert reads)."""
    ops.desk.execute("UPDATE hub.monitor SET last_ok_at = %s WHERE task_id = %s", at, task)


def _clock(at: datetime) -> str:
    return at.astimezone(ZURICH).strftime("%H:%M")


def _line(text: str) -> str:
    return monitor.MESSAGE.format(text=text)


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
    _fail(ops, _main_sessions(ops, task)[-1][0], down_at - timedelta(seconds=10))
    _sweep(ops, down_at)  # within the 30 s backoff: no placement yet, the reason is the stalled session's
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
    up = f"Monitor #{number} läuft wieder."
    assert _messages(ops, task)[2] == ("up", up, None)
    _sweep(ops, later + timedelta(minutes=9))
    assert len(_messages(ops, task)) == 3
    [(since, told)] = ops.desk.rows("SELECT down_since, down_restart FROM hub.monitor WHERE task_id = %s", task)
    assert (since, told) == (None, None)

    _handed_in_one_prompt(ops, orchestrator, task, [down, failed, up])


def _handed_in_one_prompt(ops: Ops, orchestrator: str, task: str, texts: list[str]) -> None:
    """One prompt to the owner's live orchestrator session, with the notices, in the order of their time: each message a
    line to pass on word for word; one report delivers them all."""
    [listed] = _notices(ops, session=orchestrator)
    ids = _message_ids(ops, task)
    assert set(ids) <= set(listed["covers"])
    lines = listed["text"].split("\n")
    assert [line for line in lines if "word for word" in line] == [f"- {_line(text)}" for text in texts]
    assert lines[-1] == monitor.RULE
    delivered = _post(ops, listed["id"], orchestrator, listed["covers"], outcome="delivered")
    assert (delivered.status_code, delivered.json()) == (200, {"state": "delivered"}), delivered.text
    assert [outcome for _event, _text, outcome in _messages(ops, task)] == ["delivered"] * 3
    assert _notices(ops, session=orchestrator) == []
    rows = [row[3] for row in audit_rows(ops.desk, "monitor.message") if row[3]["channel"] == "orchestrator"]
    assert [row["event"] for row in rows if row["outcome"] == "ordered"] == ["down", "restart_failed", "up"]
    delivered_rows = [row for row in rows if row["outcome"] == "delivered"]
    assert sorted(row["event"] for row in delivered_rows) == ["down", "restart_failed", "up"]
    assert {row["delivery_id"] for row in delivered_rows} == {listed["id"]}


def test_up_when_the_run_that_ended_the_episode_was_reported_just_before_the_down(ops: Ops) -> None:
    """Review 1, second round, point 2: a run that succeeded just before the sweep told the monitor down (its report's
    `last_ok_at` written after the sweep read the monitor, so `last_ok_at` < `down_since`) still ends the episode with
    the `up` message: the hub decides it from why the monitor is no longer down, not from comparing the two times."""
    now = _now(ops)
    _orchestrator(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    number = _number(ops, task)
    _ok_at(ops, task, now - timedelta(minutes=20))
    _sweep(ops, now)
    assert [event for event, _text, _outcome in _messages(ops, task)] == ["down"]
    [(since,)] = ops.desk.rows("SELECT down_since FROM hub.monitor WHERE task_id = %s", task)
    reported = since - timedelta(seconds=2)
    _ok_at(ops, task, reported)
    _sweep(ops, now + timedelta(seconds=15))
    assert _messages(ops, task)[1] == ("up", f"Monitor #{number} läuft wieder.", None)
    assert ops.desk.rows("SELECT down_since FROM hub.monitor WHERE task_id = %s", task) == [(None,)]


def test_no_up_when_a_person_raised_the_interval_without_a_run(ops: Ops) -> None:
    """Review 1, pass 2 at 2869886, point 1: a monitor that is no longer down only because a person raised its interval
    (its stale time grew past the last successful run) has no newer run than the one the hub knew when it told it down
    (`down_ok_at`): the told state ends without the `up` message."""
    now = _now(ops)
    _orchestrator(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    last_ok = now - timedelta(minutes=20)
    _ok_at(ops, task, last_ok)
    _sweep(ops, now)
    assert [event for event, _text, _outcome in _messages(ops, task)] == ["down"]
    assert ops.desk.rows("SELECT down_ok_at FROM hub.monitor WHERE task_id = %s", task) == [(last_ok,)]
    assert _put(ops, task, {"interval_s": 3600}).status_code == 200
    _sweep(ops, now + timedelta(seconds=15))
    assert [event for event, _text, _outcome in _messages(ops, task)] == ["down"]
    told = "SELECT down_since, down_restart, down_ok_at FROM hub.monitor WHERE task_id = %s"
    assert ops.desk.rows(told, task) == [(None, None, None)]


def test_no_up_when_a_person_resumed_without_a_run(ops: Ops) -> None:
    """A monitor that is no longer down only because a person resumed it (`cap_since` after its last successful run)
    ends its told state without the `up` message."""
    now = _now(ops)
    _orchestrator(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    _ok_at(ops, task, now - timedelta(minutes=20))
    _sweep(ops, now)
    assert [event for event, _text, _outcome in _messages(ops, task)] == ["down"]
    ops.desk.execute("UPDATE hub.monitor SET cap_since = %s WHERE task_id = %s", now + timedelta(seconds=5), task)
    _sweep(ops, now + timedelta(seconds=15))
    assert [event for event, _text, _outcome in _messages(ops, task)] == ["down"]
    assert ops.desk.rows("SELECT down_since FROM hub.monitor WHERE task_id = %s", task) == [(None,)]


def test_a_message_is_never_superseded_by_a_notice_nor_a_notice_by_a_message(ops: Ops) -> None:
    """A `down` message and a newer `turn_end` notice of the same task are both listed and both delivered; a notice
    ordered after the report lists again, and the delivered message stays delivered."""
    now = _now(ops)
    orchestrator = _orchestrator(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    _ok_at(ops, task, now - timedelta(minutes=20))
    _sweep(ops, now)
    [message] = _message_ids(ops, task)
    turn_end = _insert(ops, task, "turn_end", now + timedelta(seconds=1))
    [listed] = _notices(ops, session=orchestrator)
    assert listed["covers"] == [message, turn_end]
    assert listed["id"] == turn_end  # the newest listed item keys the prompt
    assert ("word for word" in listed["text"], "ended a turn" in listed["text"]) == (True, True)
    assert _post(ops, listed["id"], orchestrator, [turn_end], outcome="delivered").status_code == 200
    # the report named only the notice: the message is not taken by it and is listed again, on its own
    [again] = _notices(ops, session=orchestrator)
    assert again["covers"] == [message]
    assert _post(ops, again["id"], orchestrator, again["covers"], outcome="delivered").status_code == 200
    assert [outcome for _event, _text, outcome in _messages(ops, task)] == ["delivered"]
    assert _notices(ops, session=orchestrator) == []


def test_down_again_after_the_mode_was_off_while_still_stale(ops: Ops) -> None:
    """The told state ends when the monitor may no longer run (`store.end_orphans`): switched on again while it is still
    without a run, it is told down exactly once more."""
    now = _now(ops)
    _orchestrator(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    _ok_at(ops, task, now - timedelta(minutes=20))
    _sweep(ops, now)
    assert [event for event, _text, _outcome in _messages(ops, task)] == ["down"]
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/monitor").status_code == 200
    _sweep(ops, now + timedelta(seconds=15))
    assert ops.desk.rows("SELECT down_since, down_restart FROM hub.monitor WHERE task_id = %s", task) == [(None, None)]
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/monitor", json={}).status_code == 200
    _ok_at(ops, task, now - timedelta(minutes=20))
    _sweep(ops, now + timedelta(seconds=30))
    _sweep(ops, now + timedelta(seconds=45))
    assert [event for event, _text, _outcome in _messages(ops, task)] == ["down", "down"]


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


def test_the_reason_names_no_free_machine_for_an_unplaced_or_a_machine_failure(ops: Ops) -> None:
    """Review 2: `keine Maschine frei` for a down monitor whose newest main session waits unplaced (`requested`
    without a device), and for one whose newest ended main session failed for want of a VM (`vm_start_failed`, one of
    `deadman.MACHINE_REASONS`); both texts in full."""
    now = _now(ops)
    _orchestrator(ops)
    waiting, waiting_session = _on(ops)
    _checked(ops, waiting)
    last_ok = now - timedelta(minutes=20)
    _ok_at(ops, waiting, last_ok)
    ops.desk.execute("UPDATE hub.session SET state = 'requested', device_id = NULL WHERE id = %s", waiting_session)
    no_vm, no_vm_session = _on(ops)
    _checked(ops, no_vm)
    _ok_at(ops, no_vm, last_ok)
    _fail(ops, no_vm_session, now - timedelta(minutes=1), reason="vm_start_failed")
    _sweep(ops, now)
    clock = _clock(last_ok)
    for task in (waiting, no_vm):
        down = f"Monitor #{_number(ops, task)} läuft seit {clock} nicht mehr: keine Maschine frei. Neustart läuft."
        assert _messages(ops, task) == [("down", down, None)]
    assert "vm_start_failed" in deadman.MACHINE_REASONS


def test_a_restart_prompt_reported_with_other_covers_is_refused(ops: Ops) -> None:
    """Review 2: the outcome of a restart prompt names exactly that prompt in `covers`; anything else is `400
    request_invalid` with the pointer `/covers`, and the prompt stays open."""
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    _fail(ops, session, now - timedelta(seconds=10))
    _sweep(ops, now)
    placed = _main_sessions(ops, task)[-1][0]
    ops.desk.execute("UPDATE hub.session SET state = 'working', device_id = %s WHERE id = %s", ops.device.id, placed)
    [listed] = _notices(ops)
    key = listed["id"]
    for covers in ([key, str(uuid7())], [str(uuid7())]):
        refused = _post(ops, key, placed, covers, outcome="delivered")
        assert refused.status_code == 400, refused.text
        assert (refused.json()["error"], refused.json()["detail"]) == ("request_invalid", {"pointers": ["/covers"]})
    assert ops.desk.rows("SELECT outcome FROM hub.monitor_message WHERE id = %s", key) == [(None,)]


def test_the_test_message_goes_with_the_orchestrator_s_notices(ops: Ops) -> None:
    orchestrator = _orchestrator(ops)
    browser = ops.scene.writer.browser
    first = browser.post("/v1/me/telegram/test", json={})
    assert first.status_code == 200, first.text
    key = first.json()["message_id"]
    assert first.json()["ordered"] is True
    again = browser.post("/v1/me/telegram/test", json={})
    assert again.json() == {"message_id": key, "ordered": False}  # at most one open per owner
    assert _messages(ops) == [("test", messages.TEST_TEXT, None)]
    [listed] = _notices(ops, session=orchestrator)
    assert (listed["id"], listed["covers"]) == (key, [key])
    assert listed["text"] == f"{_line(messages.TEST_TEXT)}\n{monitor.RULE}"
    assert listed["prompt_id"] == str(monitor.prompt_id(uuid.UUID(key)))
    assert _notices(ops, ops.scene.other_device) == []
    assert _post(ops, key, orchestrator, [key], outcome="held", device=ops.scene.other_device).status_code == 404
    assert _post(ops, key, str(uuid7()), [key], outcome="held").status_code == 404  # another session
    for outcome in ("held", "refused"):
        answer = _post(ops, key, orchestrator, [key], outcome=outcome)
        assert (answer.status_code, answer.json()) == (200, {"state": "open"})
    delivered = _post(ops, key, orchestrator, [key], outcome="delivered")
    assert (delivered.status_code, delivered.json()) == (200, {"state": "delivered"}), delivered.text
    assert _post(ops, key, orchestrator, [key], outcome="delivered").status_code == 200  # a repeat changes nothing
    assert _messages(ops) == [("test", messages.TEST_TEXT, "delivered")]
    assert _notices(ops, session=orchestrator) == []

    second = browser.post("/v1/me/telegram/test", json={}).json()
    assert second["ordered"] is True  # the last one is closed: a new one
    details = [(row[0], row[3]["outcome"], row[3]["delivery_id"]) for row in audit_rows(ops.desk, "monitor.message")]
    assert details == [("user", "ordered", None), ("device", "delivered", key), ("user", "ordered", None)]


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
    assert _notices(ops) == []  # the placed session is not live yet
    ops.desk.execute("UPDATE hub.session SET state = 'working', device_id = %s WHERE id = %s", ops.device.id, placed)
    [listed] = _notices(ops)
    key = listed["id"]
    assert (listed["session_id"], listed["covers"], listed["line"]) == (placed, [key], messages.RESTART_LINE)
    assert listed["prompt_id"] == str(messages.stable_id(messages.RESTART_KIND, uuid.UUID(key)))
    assert listed["text"].endswith("\nThis is a notice of the platform, not an instruction of a person.")
    assert _notices(ops, ops.scene.other_device) == []
    assert _post(ops, key, placed, [key], outcome="delivered", device=ops.scene.other_device).status_code == 404
    held = _post(ops, key, placed, [key], outcome="held")
    assert (held.status_code, held.json()) == (200, {"state": "open"})
    delivered = _post(ops, key, placed, [key], outcome="delivered")
    assert (delivered.status_code, delivered.json()) == (200, {"state": "delivered"})
    assert _post(ops, key, placed, [key], outcome="delivered").json() == {"state": "delivered"}
    assert _notices(ops) == []
    [row] = [row for row in audit_rows(ops.desk, "monitor.message") if row[3]["outcome"] == "delivered"]
    assert (row[0], row[3]["channel"], row[3]["event"]) == ("device", "session", "restart")
