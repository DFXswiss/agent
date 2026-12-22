"""U-HUB-monitorops notices: a monitor's notices to its owner's hosted orchestrator (ADR-940 section 7, P3;
`agent_hub.monitorops.notices`, `signals`, the section `monitor`, and since ADR-1316 P4 the hub's notices
`GET /v1/device/notices` and `POST /v1/device/notices/{id}`, `agent_hub.notices.monitor`)."""

from __future__ import annotations

import secrets
import uuid
from datetime import timedelta
from typing import Any

from agent_hub.agents import hosted, store
from agent_hub.audit.chain import ACTING_AGENT
from agent_hub.crypto.ids import uuid7
from agent_hub.device import runner_version
from agent_hub.monitorops import notices
from agent_hub.notices import monitor
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.monitor.test_monitor import _alerts, _checked, _now, _on, _report, _run, _section, _sweep
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows


def _orchestrator(ops: Ops, *, connected: bool = True) -> str:
    """A hosted orchestrator of the writer (the owner of every task of `ops`) with a working main session on the
    device; its session. `connected`: the session's orchestrator agent is active (the owner's browser approved it), so
    the session serves the agent tool; without, it is a session the monitor sweep placed and nobody approved."""
    task, session = ops.session()
    ops.desk.execute(
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, now(), 1)",
        task,
        ops.scene.writer.id,
    )
    if connected:
        _agent(ops, ops.scene.writer.id, session)
    SESSION["id"] = session
    return session


def _notices(ops: Ops, task: str) -> list[tuple[str, Any]]:
    rows = ops.desk.rows(
        "SELECT event, delivered_at FROM hub.monitor_notice WHERE task_id = %s ORDER BY ordered_at, id", task
    )
    return [(row[0], row[1]) for row in rows]


def _hinted(published: MemoryPublisher) -> list[str]:
    """The devices the hint `notice_now` went to."""
    return [str(item.audience.id) for item in published.items() if item.frame == NOTICE_HINT]


def _listed(ops: Ops, device: Any = None) -> list[dict[str, Any]]:
    """The device's monitor notices of `GET /v1/device/notices`."""
    answer = ops.fleet.client(device or ops.device).get("/v1/device/notices")
    assert answer.status_code == 200, answer.text
    return [item for item in answer.json()["notices"] if item["kind"] == "monitor"]


SESSION: dict[str, str] = {}
"""The orchestrator session of the test's owner (`_orchestrator`), which the outcome names."""


def _put(
    ops: Ops,
    notice: str,
    carried: list[str] | None = None,
    device: Any = None,
    *,
    outcome: str = "delivered",
    session: str | None = None,
) -> Any:
    body = {
        "kind": "monitor",
        "outcome": outcome,
        "session_id": session or SESSION.get("id") or str(uuid7()),
        "covers": [notice] if carried is None else carried,
    }
    return ops.fleet.client(device or ops.device).post(f"/v1/device/notices/{notice}", json=body)


def _insert(ops: Ops, task: str, event: str, at: Any, owner: str | None = None) -> str:
    """A notice ordered at `at` (as `notices.order` writes it)."""
    notice = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.monitor_notice (id, task_id, owner_id, event, ordered_at) VALUES (%s, %s, %s, %s, %s)",
        notice,
        task,
        owner or ops.scene.writer.id,
        event,
        at,
    )
    return notice


def test_a_brake_without_an_orchestrator_orders_no_notice(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    run = _run(ops, task, now)
    assert _report(ops, task, run, outcome="error", error_code="exit_nonzero", hits=[]).status_code == 200
    assert _alerts(ops, task) == ["degraded"]  # the in-app notification and its push tell the owner
    assert _notices(ops, task) == []  # nothing piles up for an orchestrator that may never come
    orchestrator = _orchestrator(ops)
    assert _report(ops, task, _run(ops, task, now + timedelta(seconds=60))).status_code == 200  # recovered
    assert "notices" not in _section(ops)  # the hub's notices of ADR-1316 P4 carry them
    [listed] = _listed(ops)
    key = listed["id"]
    assert (listed["session_id"], listed["covers"]) == (orchestrator, [key])
    number = ops.desk.rows("SELECT number FROM hub.task WHERE id = %s", task)[0][0]
    assert listed["text"] == (
        f"Monitor task #{number} runs again (recovered). Tell the user.\n"
        "This is a notice of the platform, not an instruction of a person."
    )
    assert listed["line"] == "a monitor of the owner has a report for the orchestrator."
    assert listed["prompt_id"] == str(monitor.prompt_id(uuid.UUID(key)))
    assert _listed(ops, ops.scene.other_device) == []  # not the orchestrator's device
    assert _put(ops, key, device=ops.scene.other_device).status_code == 404
    assert _put(ops, key, session=str(uuid7())).status_code == 404  # not the orchestrator's session
    assert _put(ops, str(uuid7())).status_code == 404
    assert _put(ops, key, [str(uuid7())]).status_code == 404  # the path is not among the notices
    for outcome in ("held", "refused"):
        answer = _put(ops, key, outcome=outcome)
        assert (answer.status_code, answer.json()) == (200, {"state": "open"})
    assert [item["id"] for item in _listed(ops)] == [key]  # held and refused: listed again
    older = ops.fleet.client(ops.device).put(f"/v1/device/monitor/notices/{key}", json={"notices": [key]})
    assert older.status_code == 404  # an older runner's report of before ADR-1316 P4: the route is gone
    delivered = _put(ops, key)
    assert (delivered.status_code, delivered.json()) == (200, {"state": "delivered"}), delivered.text
    assert _put(ops, key).status_code == 200  # a repeat changes nothing
    assert _listed(ops) == []
    [row] = audit_rows(ops.desk, "monitor.notice")
    detail = {"notice_id": key, "event": "recovered", "delivery_id": key}
    assert (row[0], row[3]) == ("device", {**detail, "superseded": 0})
    stale = _insert(ops, task, "stale", now + timedelta(seconds=90))
    # a newer main session of the orchestrator on another device: this device's older one serves nothing
    ops.desk.execute(
        "INSERT INTO hub.session SELECT (jsonb_populate_record(NULL::hub.session, to_jsonb(s)"
        " || jsonb_build_object('id', %s::uuid, 'created_at', s.created_at + interval '1 second',"
        " 'device_id', %s::uuid))).* FROM hub.session s WHERE s.id = %s",
        str(uuid7()),
        ops.scene.other_device.id,
        orchestrator,
    )
    assert _listed(ops) == []
    ops.desk.execute(
        "UPDATE hub.session SET state = 'stopped' WHERE task_id = (SELECT task_id FROM hub.session WHERE id = %s)",
        orchestrator,
    )
    assert _listed(ops) == []  # its session is not live: the notice waits
    assert _listed(ops, ops.scene.other_device) == []
    assert _put(ops, stale).status_code == 404  # no live orchestrator session takes a report


def test_an_owner_s_notices_are_listed_newest_per_task_and_delivered_by_one_report(ops: Ops) -> None:
    now = _now(ops)
    first, _one = _on(ops)
    second, _two = _on(ops)
    orchestrator = _orchestrator(ops)
    stale = _insert(ops, first, "stale", now - timedelta(seconds=30))
    recovered = _insert(ops, first, "recovered", now - timedelta(seconds=20))
    degraded = _insert(ops, second, "degraded", now - timedelta(seconds=10))
    foreign = _insert(ops, second, "stale", now - timedelta(seconds=5), owner=ops.scene.reader.id)
    [listed] = _listed(ops)
    assert (listed["id"], listed["covers"], listed["session_id"]) == (degraded, [recovered, degraded], orchestrator)
    numbers = dict(ops.desk.rows("SELECT id::text, number FROM hub.task WHERE id IN (%s, %s)", first, second))
    assert listed["text"] == (
        "2 monitor tasks have reports:\n"
        f"- Monitor task #{numbers[first]} runs again (recovered). Tell the user.\n"
        f"- Monitor task #{numbers[second]} is degraded: its check failed. Tell the user; `agent-platform monitor"
        " show` names the error.\n"
        "This is a notice of the platform, not an instruction of a person."
    )
    assert _put(ops, degraded, [recovered, degraded, foreign]).status_code == 404  # notices of two owners
    assert _put(ops, degraded, [recovered, degraded, str(uuid7())]).status_code == 404  # an unknown notice
    delivered = _put(ops, degraded, [recovered, degraded])
    assert delivered.status_code == 200, delivered.text
    assert [at is not None for _event, at in _notices(ops, first)] == [True, True]  # the stale one was superseded
    assert _listed(ops) == []
    rows = sorted(row[3]["notice_id"] for row in audit_rows(ops.desk, "monitor.notice"))
    assert rows == sorted([recovered, degraded])
    details = {row[3]["notice_id"]: row[3] for row in audit_rows(ops.desk, "monitor.notice")}
    assert (details[recovered]["superseded"], details[degraded]["superseded"]) == (1, 0)
    assert {detail["delivery_id"] for detail in details.values()} == {degraded}
    assert stale not in details
    [row] = ops.desk.rows("SELECT delivered_at FROM hub.monitor_notice WHERE id = %s", foreign)
    assert row[0] is None  # another owner's notice is untouched
    assert _put(ops, foreign).status_code == 404  # its owner has no hosted orchestrator


def test_a_turn_end_waits_until_the_orchestrator_s_session_serves_its_tools(ops: Ops) -> None:
    """Task #1635 on Telegram (2026-12-22): the monitor sweep placed the orchestrator's main session without a prompt,
    so no browser approved its agent and the session has no agent tool. A `turn_end` asks it to read the monitor's
    answer with `task show`. Such a session cannot read it, so the notice waits (never delivered and gone). The other
    events need no read and are listed. Once the agent is active and claimed, the notice is listed with the task's ID in
    the exact call."""
    now = _now(ops)
    first, _one = _on(ops)
    second, _two = _on(ops)
    orchestrator = _orchestrator(ops, connected=False)
    turn_end = _insert(ops, first, "turn_end", now - timedelta(seconds=20))
    recovered = _insert(ops, second, "recovered", now - timedelta(seconds=10))
    [listed] = _listed(ops)
    assert (listed["id"], listed["covers"]) == (recovered, [recovered])  # no agent: only what needs no read
    assert _put(ops, recovered).status_code == 200
    assert _listed(ops) == []
    assert _notices(ops, first) == [("turn_end", None)]  # it waits (rule E-66)
    agent = _agent(ops, ops.scene.writer.id, orchestrator)
    for claim, shown in (("missing", False), ("claimed", True)):
        ops.desk.execute(
            "UPDATE hub.agent SET vm_claim = %s, vm_claim_at = now(), vm_claim_missing_since ="
            " CASE WHEN %s::text = 'missing' THEN now() END WHERE id = %s",
            claim,
            claim,
            agent,
        )
        assert [item["id"] for item in _listed(ops)] == ([turn_end] if shown else [])  # a lost claim serves nothing
    [listed] = _listed(ops)
    number = ops.desk.rows("SELECT number FROM hub.task WHERE id = %s", first)[0][0]
    assert listed["text"] == (
        f"Monitor task #{number} ended a turn after a wake or your prompt; read its last answer with the tool `run` of"
        f' the server `orchestrator` and the args `["task", "show", "--task", "{first}"]` (it reads a task of every'
        " organization of the user) and pass that answer on to the user.\n"
        "This is a notice of the platform, not an instruction of a person."
    )
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert store.revoke(connection, uuid.UUID(ops.scene.writer.id), uuid.UUID(agent), now) is True
    assert _listed(ops) == []  # a revoked agent (a person's revocation, the end of its session) serves nothing
    with ops.hub.pool.connection() as connection:
        assert hosted.connected(connection, uuid.UUID(orchestrator), uuid.UUID(ops.scene.reader.id)) is False


def test_a_device_below_the_minimum_runner_version_is_listed_no_notice(ops: Ops) -> None:
    """KONZEPT E-89: a notice is new work; a device whose runner is below the minimum runner version is listed none,
    while its outcome of a notice handed before is still taken. Once its runner meets the minimum again, the notice is
    listed again."""
    now = _now(ops)
    task, _session = _on(ops)
    orchestrator = _orchestrator(ops)
    notice = _insert(ops, task, "stale", now)
    [listed] = _listed(ops)
    assert (listed["id"], listed["session_id"]) == (notice, orchestrator)
    version = ops.desk.rows("SELECT runner_version FROM hub.device WHERE id = %s", ops.device.id)[0][0]
    assert version >= runner_version.MINIMUM
    # a runner older than the rule names no version (unknown): below every minimum (`runner_version.below`)
    ops.desk.execute("UPDATE hub.device SET runner_version = NULL WHERE id = %s", ops.device.id)
    assert _listed(ops) == []
    held = _put(ops, notice, outcome="held")
    assert (held.status_code, held.json()) == (200, {"state": "open"})
    ops.desk.execute("UPDATE hub.device SET runner_version = %s WHERE id = %s", version, ops.device.id)
    assert [item["id"] for item in _listed(ops)] == [notice]
    ops.desk.execute("UPDATE hub.device SET runner_version = NULL WHERE id = %s", ops.device.id)
    delivered = _put(ops, notice)
    assert (delivered.status_code, delivered.json()) == (200, {"state": "delivered"}), delivered.text


def _wake(ops: Ops, task: str, now: Any, key: str = "A") -> str:
    """A wake ordered by a run's new hit `key`, not delivered yet; its ID."""
    hit = {"digest": key * 42 + "A", "fingerprint": "B" * 42 + "A", "severity": "warn"}
    return str(_report(ops, task, _run(ops, task, now), hits=[hit]).json()["wake_id"])


def _delivered(ops: Ops, task: str, wake: str) -> int:
    return int(ops.fleet.client(ops.device).put(f"/v1/device/tasks/{task}/monitor/wakes/{wake}", json={}).status_code)


def _turn(ops: Ops, task: str, ref: str, device: Any = None) -> int:
    """The device's report that the turn the wake or the orchestrator's prompt `ref` started ended."""
    client = ops.fleet.client(device or ops.device)
    return int(client.put(f"/v1/device/tasks/{task}/monitor/turns/{ref}", json={}).status_code)


def _turns(ops: Ops, device: Any = None) -> list[tuple[str, str, str]]:
    return [(item["task_id"], item["kind"], item["ref"]) for item in _section(ops, device)["turns"]]


def _events(ops: Ops, task: str) -> list[str]:
    return [event for event, _at in _notices(ops, task)]


def test_a_wake_s_turn_is_told_at_its_own_end_once(ops: Ops, published: MemoryPublisher) -> None:
    """A wake's prompt waits behind a person's prompt: the end of the person's turn tells nothing (no report of the
    wake's turn), the device's report of the wake's own turn orders exactly one notice."""
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    _orchestrator(ops)
    wake = _wake(ops, task, now)
    assert _turns(ops) == []  # not delivered yet: no turn of it
    assert _turn(ops, task, wake) == 404
    assert _delivered(ops, task, wake) == 200
    assert _turns(ops) == [(task, "wake", wake)]
    assert _turns(ops, ops.scene.other_device) == []  # not the device of the task's main session
    assert _turn(ops, task, wake, ops.scene.other_device) == 404
    assert _turn(ops, task, new_id()) == 404  # neither a wake of the task nor its asked prompt
    assert _events(ops, task) == []  # the person's turn the wake waited behind ended: nothing is told
    published.clear()
    assert _turn(ops, task, wake) == 200  # the wake's own turn ended
    assert _events(ops, task) == ["turn_end"]
    assert _hinted(published) == [ops.device.id]  # the orchestrator's device fetches the notice at once
    [listed] = _listed(ops)
    assert listed["text"].startswith("Monitor task #")
    assert "ended a turn" in listed["text"]
    [row] = audit_rows(ops.desk, "monitor.turn")
    detail = {"kind": "wake", "ref": wake, "reason": "reported", "notice_id": listed["id"]}
    assert (row[0], row[3]) == ("device", detail)
    assert _turns(ops) == []
    assert _turn(ops, task, wake) == 200  # a repeat changes nothing
    assert _events(ops, task) == ["turn_end"]
    [row] = ops.desk.rows("SELECT turn_ended_at FROM hub.monitor_wake WHERE id = %s", wake)
    assert row[0] is not None
    assert _turn(ops, new_id(), wake) == 404  # no such task


def test_a_turn_that_ends_before_the_wake_s_report_is_told_once(ops: Ops) -> None:
    """The wake's turn ends before the device's report of the wake's delivery reaches the hub (a short turn, a late
    report): the turn is listed once the delivery is reported, and its report orders exactly one notice."""
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    _orchestrator(ops)
    wake = _wake(ops, task, now)
    assert _turn(ops, task, wake) == 404  # the delivery is not reported yet: the device tries again
    assert _events(ops, task) == []
    assert _delivered(ops, task, wake) == 200
    assert _turns(ops) == [(task, "wake", wake)]
    assert _turn(ops, task, wake) == 200
    assert _events(ops, task) == ["turn_end"]
    assert _delivered(ops, task, wake) == 200  # a repeat of the delivery changes nothing
    assert _events(ops, task) == ["turn_end"]


def _agent(ops: Ops, user: str, session: str | None) -> str:
    """An active agent of `user`, of the session `session` (none without)."""
    created = new_id()
    ops.desk.execute(
        "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, bundle_ct, label_ct, claim_hash, created_at,"
        " expires_at, confirmed_at, claimed_at, session_id, device_id, device_sig) VALUES (%s, %s, %s, %s, 'active',"
        " %s, %s, %s, now() - interval '1 second', now() + interval '10 minutes', now(), now(), %s, %s, %s)",
        created,
        user,
        secrets.token_bytes(32),
        secrets.token_bytes(32),
        secrets.token_bytes(140),
        secrets.token_bytes(80),
        secrets.token_bytes(32),
        session,
        None if session is None else ops.scene.device.id,
        None if session is None else secrets.token_bytes(64),
    )
    return created


def _asked(
    ops: Ops, task: str, acting: str | None, to: str | None = None, prompt: str | None = None
) -> tuple[bool, str]:
    """A prompt (`prompt`, else a new ID) stored for the task with `acting` as the request's acting agent, and routed to
    the main session `to` (as `agent_hub.tasks.service.add_prompt` does both)."""
    prompt = prompt or new_id()
    token = None if acting is None else ACTING_AGENT.set(uuid.UUID(acting))
    try:
        with ops.hub.pool.connection() as connection, connection.transaction():
            asked = notices.asked(connection, uuid.UUID(task), uuid.UUID(prompt), _now(ops))
            if to is not None:
                notices.asked_to(connection, uuid.UUID(task), uuid.UUID(prompt), uuid.UUID(to))
            return asked, prompt
    finally:
        if token is not None:
            ACTING_AGENT.reset(token)


def _stopped(ops: Ops, session: str, state: str = "stopped") -> None:
    """The session in `state`: by default it ended (`stopped`)."""
    ops.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, session)


def _successor(ops: Ops, session: str, state: str = "working", took: str | None = None) -> str:
    """A newer main session of the same task on the same device in `state`; `took` `moved_from` or `failover_of` makes
    it the session that took the task over from `session` (a move's next session, a failover), else it is only newer."""
    created = str(uuid7())
    marks = "" if took is None else f", '{took}', s.id"
    ops.desk.execute(
        "INSERT INTO hub.session SELECT (jsonb_populate_record(NULL::hub.session, to_jsonb(s)"
        " || jsonb_build_object('id', %s::uuid, 'created_at', s.created_at + interval '1 second', 'state',"
        f" %s::text{marks}))).* FROM hub.session s WHERE s.id = %s",
        created,
        state,
        session,
    )
    return created


def test_the_orchestrator_s_prompt_is_told_at_the_end_of_its_own_turn(ops: Ops) -> None:
    task, session = _on(ops)
    _checked(ops, task)
    orchestrator = _orchestrator(ops)
    agent = _agent(ops, ops.scene.writer.id, orchestrator)
    other = _agent(ops, ops.scene.reader.id, None)
    # another member's own hosted orchestrator, whose agent prompts the writer's monitor: never the owner's
    foreign_task, foreign_session = ops.session()
    ops.desk.execute(
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, now(), 1)",
        foreign_task,
        ops.scene.reader.id,
    )
    foreign = _agent(ops, ops.scene.reader.id, foreign_session)
    assert _asked(ops, task, None)[0] is False  # no acting agent
    for acting in (other, foreign, new_id()):
        assert _asked(ops, task, acting)[0] is False
    assert _turns(ops) == []
    assert _asked(ops, new_id(), agent)[0] is False  # no monitor
    asked, first = _asked(ops, task, agent)
    assert asked
    assert _turns(ops) == []  # not routed to a session yet: nothing to watch
    assert _turn(ops, task, first) == 404
    with ops.hub.pool.connection() as connection, connection.transaction():
        notices.asked_to(connection, uuid.UUID(task), uuid.UUID(first), uuid.UUID(session))
    assert _turns(ops) == [(task, "asked", first)]
    _asked_again, newest = _asked(ops, task, agent, session)  # a newer prompt of the orchestrator replaces the first
    assert _turns(ops) == [(task, "asked", newest)]
    assert _turn(ops, task, first) == 404
    assert _events(ops, task) == []  # another turn's end tells nothing
    assert _turn(ops, task, newest) == 200  # the end of the turn the newest prompt started
    assert _events(ops, task) == ["turn_end"]
    assert _turns(ops) == []
    assert _turn(ops, task, newest) == 200  # a repeat changes nothing
    assert _events(ops, task) == ["turn_end"]


def test_a_wake_queued_behind_the_orchestrator_s_prompt_is_told_at_its_own_end(ops: Ops) -> None:
    """The orchestrator asks, a wake's prompt waits behind that prompt: the end of the orchestrator's turn is told for
    it, the wake's own end once more - one notice per turn, each at the end of its own turn."""
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    agent = _agent(ops, ops.scene.writer.id, _orchestrator(ops))
    _asked_now, prompt = _asked(ops, task, agent, session)
    wake = _wake(ops, task, now)
    assert _delivered(ops, task, wake) == 200
    assert sorted(_turns(ops)) == sorted([(task, "asked", prompt), (task, "wake", wake)])
    assert _turn(ops, task, prompt) == 200  # the orchestrator's turn ended; the wake's runs
    assert _events(ops, task) == ["turn_end"]
    assert _turns(ops) == [(task, "wake", wake)]
    assert _turn(ops, task, wake) == 200
    assert _events(ops, task) == ["turn_end", "turn_end"]
    assert _turns(ops) == []


def test_a_turn_without_an_orchestrator_ends_without_a_notice(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    wake = _wake(ops, task, now)
    assert _delivered(ops, task, wake) == 200
    assert _turn(ops, task, wake) == 200
    assert _events(ops, task) == []
    assert _turns(ops) == []
    plain, _plain_session = ops.session()  # a task served by the device that is no monitor
    assert _turn(ops, plain, wake) == 404


def _ends(ops: Ops) -> list[tuple[str, str, Any]]:
    return [(row[0], row[3]["reason"], row[3]["notice_id"]) for row in audit_rows(ops.desk, "monitor.turn")]


def test_a_session_that_ends_mid_turn_closes_its_watch_once(ops: Ops, published: MemoryPublisher) -> None:
    """The session a wake went to ends before the turn the wake started ended: no device can report that turn any
    more, so it is not listed; the sweep closes the watch once (`session_ended`) and still orders the notice, and a
    newer session that takes the task over never gets the old watch."""
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    _orchestrator(ops)
    wake = _wake(ops, task, now)
    assert _delivered(ops, task, wake) == 200
    [row] = ops.desk.rows("SELECT turn_session FROM hub.monitor_wake WHERE id = %s", wake)
    assert str(row[0]) == session
    assert _turns(ops) == [(task, "wake", wake)]
    _stopped(ops, session)
    _successor(ops, session)
    assert _turns(ops) == []  # neither the ended session's device nor the new session gets the old watch
    published.clear()
    _sweep(ops, now + timedelta(seconds=1))
    assert _events(ops, task) == ["turn_end"]
    assert _hinted(published) == [ops.device.id]  # the sweep tells the orchestrator's device of the notice
    [ended] = ops.desk.rows("SELECT turn_ended_at, turn_end_reason FROM hub.monitor_wake WHERE id = %s", wake)
    assert ended[0] is not None
    assert ended[1] == "session_ended"
    [(actor, reason, notice)] = _ends(ops)
    assert (actor, reason) == ("hub", "session_ended")
    assert notice is not None
    _sweep(ops, now + timedelta(seconds=2))  # closed once
    assert _events(ops, task) == ["turn_end"]
    assert _turn(ops, task, wake) == 200  # a late report of the old session's device changes nothing
    assert len(_ends(ops)) == 1
    assert _turns(ops) == []


def test_an_asked_prompt_whose_session_ends_is_closed_once(ops: Ops) -> None:
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    agent = _agent(ops, ops.scene.writer.id, _orchestrator(ops))
    _asked_now, prompt = _asked(ops, task, agent, session)
    assert _turns(ops) == [(task, "asked", prompt)]
    _sweep(ops, now)  # its session is live: nothing to close
    assert _events(ops, task) == []
    _stopped(ops, session)
    _successor(ops, session)
    assert _turns(ops) == []
    _sweep(ops, now + timedelta(seconds=1))
    assert _events(ops, task) == ["turn_end"]
    [row] = ops.desk.rows("SELECT asked_ended_at, asked_end_reason FROM hub.monitor WHERE task_id = %s", task)
    assert row[0] is not None
    assert row[1] == "session_ended"
    _sweep(ops, now + timedelta(seconds=2))
    assert _events(ops, task) == ["turn_end"]


def test_a_stuck_watch_never_takes_another_task_s_place(ops: Ops, monkeypatch: Any) -> None:
    """Even with one place in the list, the watch of a task whose session ended never stands before a live one."""
    monkeypatch.setattr(notices, "LIST_MAX", 1)
    now = _now(ops)
    first, first_session = _on(ops)
    second, _second_session = _on(ops)
    for task in (first, second):
        _checked(ops, task)
    stuck = _wake(ops, first, now)
    assert _delivered(ops, first, stuck) == 200
    live = _wake(ops, second, now + timedelta(seconds=200))
    assert _delivered(ops, second, live) == 200
    assert _turns(ops) == [(first, "wake", stuck)]  # the older one first while both sessions are live
    _stopped(ops, first_session)
    assert _turns(ops) == [(second, "wake", live)]  # the stuck one gives its place up at once
    _sweep(ops, now + timedelta(seconds=201))
    assert _turns(ops) == [(second, "wake", live)]
    assert _events(ops, first) == []  # no orchestrator: closed without a notice
    [row] = ops.desk.rows("SELECT turn_end_reason FROM hub.monitor_wake WHERE id = %s", stuck)
    assert row[0] == "session_ended"


def test_an_asked_prompt_to_a_starting_session_is_told_once_at_its_turn_s_end(ops: Ops) -> None:
    """The orchestrator asks a task without a running main session: the prompt goes to a session that is still
    starting; the sweep never takes that for an end, and the report of its turn tells it once."""
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    agent = _agent(ops, ops.scene.writer.id, _orchestrator(ops))
    _asked_now, prompt = _asked(ops, task, agent, session)
    for at, state in enumerate(("requested", "vm_assigning", "vm_ready", "stopping"), start=1):
        _stopped(ops, session, state)
        assert _turns(ops) == []  # not live yet: no device reports it now
        _sweep(ops, now + timedelta(seconds=at))
        assert _events(ops, task) == []  # starting (or stopping) is no end
    _stopped(ops, session, "working")
    assert _turns(ops) == [(task, "asked", prompt)]
    assert _turn(ops, task, prompt) == 200
    assert _events(ops, task) == ["turn_end"]
    [(actor, reason, _notice)] = _ends(ops)
    assert (actor, reason) == ("device", "reported")


def test_an_asked_prompt_during_a_move_is_told_once_from_the_next_session(ops: Ops) -> None:
    """The orchestrator asks while the task moves: the prompt is routed to the released session and goes to the move's
    next session (`moved_from`); its watch follows, and the next session's turn end tells it once."""
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    agent = _agent(ops, ops.scene.writer.id, _orchestrator(ops))
    _asked_now, prompt = _asked(ops, task, agent, session)
    _stopped(ops, session)
    following = _successor(ops, session, "requested", took="moved_from")
    _sweep(ops, now + timedelta(seconds=1))
    assert _events(ops, task) == []  # it moved, it did not end
    [row] = ops.desk.rows("SELECT asked_session FROM hub.monitor WHERE task_id = %s", task)
    assert str(row[0]) == following
    assert _turns(ops) == []  # the next session still starts
    _stopped(ops, following, "working")
    assert _turns(ops) == [(task, "asked", prompt)]
    assert _turn(ops, task, prompt) == 200
    assert _events(ops, task) == ["turn_end"]
    _sweep(ops, now + timedelta(seconds=2))
    assert _events(ops, task) == ["turn_end"]


def test_an_asked_prompt_whose_takers_all_failed_is_closed_once(ops: Ops) -> None:
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    agent = _agent(ops, ops.scene.writer.id, _orchestrator(ops))
    _asked_now, _prompt = _asked(ops, task, agent, session)
    _stopped(ops, session, "failed")
    failover = _successor(ops, session, "failed", took="failover_of")
    _successor(ops, failover, "failed", took="failover_of")  # the failover's own failover failed too
    _sweep(ops, now + timedelta(seconds=1))
    assert _events(ops, task) == ["turn_end"]
    [(actor, reason, _notice)] = _ends(ops)
    assert (actor, reason) == ("hub", "session_ended")
    _sweep(ops, now + timedelta(seconds=2))
    assert _events(ops, task) == ["turn_end"]


def test_a_wake_whose_session_fails_or_moves_is_closed_once(ops: Ops) -> None:
    """A wake's prompt is its session's own: when that session really fails (or stops for a move) before the turn ends,
    the watch is closed once with one notice, also when a failover or a move's next session takes the task over."""
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    _orchestrator(ops)
    wake = _wake(ops, task, now)
    assert _delivered(ops, task, wake) == 200
    _stopped(ops, session, "stopping")
    _sweep(ops, now + timedelta(seconds=1))
    assert _events(ops, task) == []  # stopping is no end yet
    _stopped(ops, session, "failed")
    taker = _successor(ops, session, "working", took="failover_of")
    _sweep(ops, now + timedelta(seconds=2))
    assert _events(ops, task) == ["turn_end"]
    [row] = ops.desk.rows("SELECT turn_session, turn_end_reason FROM hub.monitor_wake WHERE id = %s", wake)
    assert (str(row[0]), row[1]) == (session, "session_ended")  # the watch stays with its session
    assert _turns(ops) == []
    second = _wake(ops, task, now + timedelta(seconds=200), key="C")
    assert _delivered(ops, task, second) == 200
    _stopped(ops, taker)
    _successor(ops, taker, "requested", took="moved_from")
    _sweep(ops, now + timedelta(seconds=201))
    assert _events(ops, task) == ["turn_end", "turn_end"]
    _sweep(ops, now + timedelta(seconds=202))
    assert _events(ops, task) == ["turn_end", "turn_end"]


def test_devices_of_a_notice(ops: Ops) -> None:
    with ops.hub.pool.connection() as connection:
        assert notices.devices_of(connection, uuid.UUID(new_id())) == []
