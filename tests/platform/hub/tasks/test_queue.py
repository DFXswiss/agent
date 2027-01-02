"""U-HUB-tasks (KOR-46, ADR-083 section 3): the queue of a task's prompts `GET /v1/tasks/{task}/queue`, the
withdrawal of a waiting prompt `POST /v1/tasks/{task}/prompts/{event}/withdraw` - at once without a device, else
requested from the device (`prompt_queue` of `GET /v1/device/state`) and confirmed by its outbox audit
`session.prompt_withdrawn` - and the routing without withdrawn prompts."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest

from agent_hub.billing import credit
from agent_hub.crypto.encoding import format_time
from agent_hub.failover import watchdog
from agent_hub.models import moves
from agent_hub.notifications import signals as notification_signals
from agent_hub.sessions import prompts
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.tasks import queue as task_queue
from tests.platform.contracts.harness import ID_BASE, StrictValidator
from tests.platform.hub.agents.own import own_agent
from tests.platform.hub.agents.support import agent_client
from tests.platform.hub.conftest import SignedClient, contracts_registry
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import Outbox, item
from tests.platform.hub.tasks.support import Desk, audit_rows, frames, hints

Json = dict[str, Any]


def first_prompt(desk: Desk, task: str) -> str:
    return str(
        desk.rows("SELECT id FROM hub.event WHERE task_id = %s AND kind = 'prompt' ORDER BY scope_seq", task)[0][0]
    )


def follow(desk: Desk, task: str, client: SignedClient | None = None, author: Actor | None = None) -> str:
    """A follow-up prompt of `author` (default `writer`) sent by `client` (default the author's browser); its ID."""
    person = author or desk.scene.writer
    event = desk.prompt_event(person, task)
    response = (client or person.browser).post(f"/v1/tasks/{task}/prompts", json={"event": event})
    assert response.status_code == 200, response.text
    return str(event["header"]["id"])


def queue(desk: Desk, task: str, actor: Actor | None = None) -> Json:
    response = (actor or desk.scene.writer).browser.get(f"/v1/tasks/{task}/queue")
    assert response.status_code == 200, response.text
    return dict(response.json())


def states(desk: Desk, task: str) -> list[tuple[str, str]]:
    return [(entry["event_id"], entry["state"]) for entry in queue(desk, task)["prompts"]]


def withdrawals(desk: Desk, task: str) -> list[tuple[str, str]]:
    return [(entry["event_id"], entry["state"]) for entry in queue(desk, task)["withdrawals"]]


def withdraw(client: SignedClient, task: str, event: str) -> httpx.Response:
    return client.post(f"/v1/tasks/{task}/prompts/{event}/withdraw", json={})


def announce(desk: Desk, *devices: Actor) -> None:
    """The devices announced `prompt.withdraw` on their live channel (`agent_hub.device.features`)."""
    for device in devices:
        desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", ["prompt.withdraw"], device.id)


def reconciles(published: MemoryPublisher) -> list[tuple[str, Json]]:
    return [
        (str(entry.audience.id), dict(entry.data))
        for entry in published.items()
        if entry.audience.kind == "device" and entry.frame == "reconcile"
    ]


def grant_write(desk: Desk, user: Actor) -> None:
    """`user` may write the workgroup (a grant in the org's log)."""
    scene = desk.scene
    scene.draft.add("grant", scene.admin, subject=user.id, wg=scene.wg, access="write")
    response = scene.draft.post(scene.admin)
    assert response.status_code == 200, response.text


def device_state(fleet: Fleet, device: Actor) -> Json:
    response = fleet.client(device).get("/v1/device/state")
    assert response.status_code == 200, response.text
    return dict(response.json())


def withdrawn_report(task: str, event: str, session: str | None = None, **changes: Any) -> Json:
    body: Json = {
        "action": "session.prompt_withdrawn",
        "result": "ok",
        "task_id": task,
        "target_kind": "event",
        "target_id": event,
        "detail": {},
    }
    if session is not None:
        body["session_id"] = session
    body.update(changes)
    return body


# --- queue ----------------------------------------------------------------------------------------------------------


def test_the_queue_lists_the_waiting_prompts_in_event_order(desk: Desk, published: MemoryPublisher) -> None:
    task, session = desk.started()
    device, writer = desk.scene.device, desk.scene.writer
    first = first_prompt(desk, task)
    agent = agent_client(desk.hub, UUID(writer.id))
    published.clear()
    second = follow(desk, task, agent)
    sent = hints(published, device, "prompt")
    assert [hint.get("via_agent") for hint in sent] == [True]
    found = desk.rows(
        "SELECT scope_seq, received_at FROM hub.event WHERE task_id = %s AND kind = 'prompt' ORDER BY scope_seq", task
    )
    expected = [
        {
            "event_id": event,
            "author_id": writer.id,
            "via_agent": event == second,
            "scope_seq": row[0],
            "received_at": format_time(row[1]),
            "session_id": session,
            "device_id": device.id,
            "state": "waiting",
        }
        for event, row in zip((first, second), found, strict=True)
    ]
    assert queue(desk, task, desk.scene.reader) == {
        "task_id": task,
        "prompts": expected,
        "next_after": None,
        "total": 2,
        "withdrawals": [],
    }
    desk.offline(device)
    assert states(desk, task) == [(first, "waiting_for_device"), (second, "waiting_for_device")]
    desk.online(device)
    desk.walk(session, "prompt_delivering", "working")
    assert states(desk, task) == [(second, "waiting")]
    for client, path in (
        (desk.scene.stranger.browser, f"/v1/tasks/{task}/queue"),
        (writer.browser, f"/v1/tasks/{new_id()}/queue"),
    ):
        response = client.get(path)
        assert (response.status_code, response.json()["error"]) == (404, "not_found")


def test_a_turn_of_a_platform_prompt_never_takes_the_place_of_an_instruction(desk: Desk) -> None:
    """A paused session is resumed and does a turn for a notice of the branch keeper (`working` with the reason
    `platform_prompt`) while an instruction of a person waits: the instruction stays pending - in the queue and for the
    device - until a turn of its own (before, the notice's turn counted as its delivery and the device dropped it)."""
    task, session = desk.started()
    first = first_prompt(desk, task)
    desk.walk(session, "prompt_delivering", "working", "idle", "suspended")
    second = follow(desk, task)
    desk.walk(session, "resuming")
    desk.transition(session, "working", prompts.PLATFORM_TURN)
    desk.walk(session, "idle")
    assert states(desk, task) == [(second, "waiting")]
    with desk.hub.pool.connection() as connection:
        routed = prompts.routing(connection, [task])[session]
        assert prompts.device_pending(connection, desk.scene.device.id) == [second]
    assert [prompt.event_id for prompt in routed.delivered] == [first]
    desk.walk(session, "working")  # the instruction's own turn
    assert states(desk, task) == []


def test_a_typed_turn_never_takes_the_place_of_an_instruction(desk: Desk) -> None:
    """KONZEPT E-52 and the window of E-56: text the person typed into the pane starts a turn (`working` with the reason
    `typed_prompt`); it does not consume the next instruction a person sends through the platform."""
    task, session = desk.started()
    first = first_prompt(desk, task)
    desk.walk(session, "prompt_delivering", "working", "idle")
    desk.transition(session, "working", prompts.TYPED_TURN)
    desk.walk(session, "idle")
    second = follow(desk, task)
    desk.transition(session, "working", prompts.TYPED_TURN)  # typed again while the instruction waits
    desk.walk(session, "idle")
    assert states(desk, task) == [(second, "waiting")]
    with desk.hub.pool.connection() as connection:
        routed = prompts.routing(connection, [task])[session]
    assert [prompt.event_id for prompt in routed.delivered] == [first]
    desk.walk(session, "working")  # the instruction's own turn
    assert states(desk, task) == []


def test_an_instruction_not_delivered_in_time_says_why(desk: Desk) -> None:
    """`undelivered {since, reason}` once a prompt has waited `UNDELIVERED_AFTER`, with the reason from the holding
    session and its device; never for a prompt being withdrawn."""
    task, session = desk.started()
    first = first_prompt(desk, task)

    def marks() -> list[tuple[str, Any]]:
        return [(entry["event_id"], entry.get("undelivered")) for entry in queue(desk, task)["prompts"]]

    def later() -> None:
        """The period passes; the device stays online (a fresh heartbeat)."""
        desk.hub.clock.advance(task_queue.UNDELIVERED_AFTER.total_seconds())
        desk.online(desk.scene.device)

    assert marks() == [(first, None)]  # within the period
    later()
    received = desk.rows("SELECT received_at FROM hub.event WHERE id = %s", first)[0][0]
    since = format_time(received + task_queue.UNDELIVERED_AFTER)
    assert marks() == [(first, {"since": since, "reason": "session_starting"})]
    desk.walk(session, "prompt_delivering", "working", "idle")
    second = follow(desk, task)
    later()
    assert [mark["reason"] for _event, mark in marks()] == ["not_taken"]  # idle
    reasons = {"suspended": "session_paused", "resuming": "session_paused", "working": "session_working"}
    for state, reason in reasons.items():
        desk.transition(session, state, prompts.PLATFORM_TURN if state == "working" else None)
        assert [mark["reason"] for _event, mark in marks()] == [reason], state
    # a session that holds its prompts on purpose says so (the watchdog's rule): a credit stop, a model-quota wait
    desk.walk(session, "idle")
    desk.transition(session, "suspended", "credit_exhausted")
    assert [mark["reason"] for _event, mark in marks()] == ["session_held"]
    desk.offline(desk.scene.device)
    assert [mark["reason"] for _event, mark in marks()] == ["device_offline"]
    desk.online(desk.scene.device)
    announce(desk, desk.scene.device)
    assert withdraw(desk.scene.writer.browser, task, second).json() == {"state": "withdrawing"}
    assert marks() == [(second, None)]


def test_a_quota_wait_holds_the_prompt_only_while_the_wait_holds(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-19 (tasks #1718 and #2216): a session suspended for a model-quota wait or an urgency hold keeps the
    reason `model_quota_exhausted` after the hub lifted the wait. While the order waits (`wait_until`) its prompt is
    held on purpose (`session_held`); once the wait is lifted it is a paused session that has not taken it
    (`session_paused`), never held for good."""
    task, session = desk.started()
    desk.walk(session, "prompt_delivering", "working", "idle")
    until = desk.hub.clock() + timedelta(hours=1)
    desk.transition(session, "suspended", "model_quota_exhausted", wait=(until, False))
    second = follow(desk, task)
    # the period counts from the prompt's own `received_at`, which the hub keeps after every earlier event of the same
    # instant (a microsecond later than the clock here): exactly `UNDELIVERED_AFTER` after it, not after the clock
    received = desk.rows("SELECT received_at FROM hub.event WHERE id = %s", second)[0][0]
    desk.hub.clock.advance((received + task_queue.UNDELIVERED_AFTER - desk.hub.clock()).total_seconds())
    desk.online(desk.scene.device)

    def reasons() -> list[tuple[str, str]]:
        return [(entry["event_id"], entry["undelivered"]["reason"]) for entry in queue(desk, task)["prompts"]]

    assert reasons() == [(second, "session_held")]
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert moves.wait(connection, UUID(session), None, False, desk.hub.clock())  # the hold is released
    assert desk.session(session)["state_reason"] == "model_quota_exhausted"  # the reason outlives the wait
    assert reasons() == [(second, "session_paused")]
    # Review 1 of #1859: credit first - the device keeps it suspended while the organization's credit is used up
    monkeypatch.setattr(credit, "exhausted_orgs", lambda _c, orgs, _now: {str(o): True for o in orgs})
    assert reasons() == [(second, "session_held")]
    monkeypatch.undo()
    # ... and an order without an access that still waits, whose wait the hub keeps in no `wait_until`
    desk.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, source, key, wait, cause, applied, decided_at)"
        ' VALUES (%s, 1, NULL, NULL, NULL, \'{"until": "x", "dfx_choice": false}\', \'{}\', true, %s)'
        " ON CONFLICT (session_id) DO UPDATE SET seq = hub.session_access.seq + 1, kind = NULL, source = NULL,"
        " key = NULL, wait = EXCLUDED.wait",
        session,
        desk.hub.clock(),
    )
    assert reasons() == [(second, "session_held")]


def test_an_undelivered_reason_for_every_state() -> None:
    reason = task_queue.undelivered_reason
    assert reason("waiting_for_device", ("idle", True)) == "device_offline"
    assert reason("waiting", ("suspended", True)) == "session_held"
    assert reason("waiting", ("working", False)) == "session_working"
    assert reason("waiting", ("suspended", False)) == "session_paused"
    assert reason("waiting", ("resuming", False)) == "session_paused"
    assert reason("waiting", ("vm_assigning", False)) == "session_starting"
    assert reason("waiting", ("idle", False)) == "not_taken"
    assert reason("waiting", ("stopping", False)) == "session_ending"
    assert reason("waiting", None) == "session_ending"
    assert task_queue.UNDELIVERED_AFTER.total_seconds() == watchdog.PROMPT_SECONDS  # one period with the watchdog


def test_a_carried_prompt_is_held_by_the_next_session(desk: Desk) -> None:
    task, first = desk.started()
    desk.walk(first, "prompt_delivering", "working", "idle")
    carried = follow(desk, task)
    desk.hub.clock.advance(1)
    desk.transition(first, "stopped")
    second = desk.task(task)["main_session_id"]
    assert [(entry["event_id"], entry["session_id"]) for entry in queue(desk, task)["prompts"]] == [(carried, second)]


# --- withdrawal through the device ------------------------------------------------------------------------------------


def test_a_requested_withdrawal_is_confirmed_by_the_device(
    desk: Desk, fleet: Fleet, published: MemoryPublisher
) -> None:
    outbox = Outbox(desk, fleet)
    device, other, writer = desk.scene.device, desk.scene.other_device, desk.scene.writer
    task, session = desk.started()
    first = first_prompt(desk, task)
    second = follow(desk, task, agent_client(desk.hub, UUID(writer.id)))
    third = follow(desk, task)
    announce(desk, device)
    published.clear()
    requested_at = desk.hub.clock()
    response = withdraw(writer.browser, task, second)
    assert (response.status_code, response.json()) == (200, {"state": "withdrawing"})
    assert reconciles(published) == [(device.id, {})]
    assert frames(published, "session")[-1]["session"]["session_id"] == session
    assert audit_rows(desk, "prompt.withdraw") == [("user", UUID(writer.id), second, {"state": "withdrawing"})]
    assert desk.rows("SELECT target_kind, session_id::text FROM hub.audit WHERE action = 'prompt.withdraw'") == [
        ("event", session)
    ]
    assert states(desk, task) == [(first, "waiting"), (second, "withdrawing"), (third, "waiting")]
    assert queue(desk, task)["withdrawals"] == [
        {"event_id": second, "state": "withdrawing", "requested_at": format_time(requested_at)}
    ]
    assert device_state(fleet, device)["prompt_queue"] == {"via_agent": [second], "withdrawn": [second]}
    # a repeat answers the current state and changes nothing
    assert withdraw(writer.browser, task, second).json() == {"state": "withdrawing"}
    assert len(audit_rows(desk, "prompt.withdraw")) == 1
    # a report of another device, or about something else than an event, confirms nothing
    seq = outbox.position(other) + 1
    assert outbox.statuses(item(seq, "audit", withdrawn_report(task, second)), device=other) == [(seq, "ok", None)]
    seq = outbox.position() + 1
    wrong = [
        item(seq, "audit", withdrawn_report(task, second, session, target_kind="session")),
        item(seq + 1, "audit", withdrawn_report(task, "not-an-id", session)),
    ]
    assert [status[1:] for status in outbox.statuses(*wrong)] == [
        ("rejected", "request_invalid"),
        ("rejected", "request_invalid"),
    ]
    assert withdrawals(desk, task) == [(second, "withdrawing")]
    # the device withdrew it: the hub confirms it, the browsers are told
    published.clear()
    seq = outbox.position() + 1
    assert outbox.statuses(item(seq, "audit", withdrawn_report(task, second, session))) == [(seq, "ok", None)]
    assert desk.rows("SELECT withdrawn_at FROM hub.prompt_withdrawal WHERE event_id = %s", second) == [
        (desk.hub.clock(),)
    ]
    assert [frame["session"]["session_id"] for frame in frames(published, "session")] == [session]
    assert states(desk, task) == [(first, "waiting"), (third, "waiting")]
    assert withdrawals(desk, task) == [(second, "withdrawn")]
    answer = device_state(fleet, device)
    assert [entry["event_id"] for entry in answer["pending_prompts"]] == [first, third]
    assert answer["prompt_queue"] == {"via_agent": [], "withdrawn": []}
    assert withdraw(writer.browser, task, second).json() == {"state": "withdrawn"}
    # a repeated report changes nothing
    seq = outbox.position() + 1
    assert outbox.statuses(item(seq, "audit", withdrawn_report(task, second, session))) == [(seq, "ok", None)]
    # the others keep their order: the first is delivered, then the third
    desk.walk(session, "prompt_delivering", "working", "idle", "working")
    with desk.hub.pool.connection() as connection:
        routed = prompts.routing(connection, [task])[session]
    assert [prompt.event_id for prompt in routed.delivered] == [first, third]


def test_a_late_report_confirms_nothing(desk: Desk, fleet: Fleet) -> None:
    """A report after the prompt was delivered, or of a device whose session no longer holds the prompt, leaves the
    withdrawal open: the delivered prompt stays in the routing and the next one is not counted as delivered."""
    outbox = Outbox(desk, fleet)
    writer = desk.scene.writer.browser
    announce(desk, desk.scene.device, desk.scene.other_device)
    task, session = desk.started()
    first = first_prompt(desk, task)
    desk.walk(session, "prompt_delivering", "working")
    second, third = follow(desk, task), follow(desk, task)
    assert withdraw(writer, task, second).json() == {"state": "withdrawing"}
    desk.walk(session, "idle", "working")  # the guest had it already: delivered
    seq = outbox.position() + 1
    assert outbox.statuses(item(seq, "audit", withdrawn_report(task, second, session))) == [(seq, "ok", None)]
    assert desk.rows("SELECT withdrawn_at FROM hub.prompt_withdrawal WHERE event_id = %s", second) == [(None,)]
    assert desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'session.prompt_withdrawn'") == [(1,)]
    with desk.hub.pool.connection() as connection:
        routed = prompts.routing(connection, [task])[session]
    assert ([p.event_id for p in routed.delivered], [p.event_id for p in routed.pending]) == ([first, second], [third])
    assert withdrawals(desk, task) == [(second, "too_late")]
    # the session that holds the third prompt is stopping: the device does not hold it any more
    assert withdraw(writer, task, third).json() == {"state": "withdrawing"}
    desk.transition(session, "stopping")
    seq = outbox.position() + 1
    assert outbox.statuses(item(seq, "audit", withdrawn_report(task, third, session))) == [(seq, "ok", None)]
    assert desk.rows("SELECT withdrawn_at FROM hub.prompt_withdrawal WHERE event_id = %s", third) == [(None,)]


def test_a_device_without_the_feature_is_outdated(desk: Desk, published: MemoryPublisher) -> None:
    task, _session = desk.started()
    first = first_prompt(desk, task)
    published.clear()
    response = withdraw(desk.scene.writer.browser, task, first)
    assert response.status_code == 409, response.text
    assert response.json() == {"error": "peer_outdated", "detail": {"devices": [desk.scene.device.id]}}
    assert desk.rows("SELECT count(*) FROM hub.prompt_withdrawal") == [(0,)]
    assert reconciles(published) == []
    assert states(desk, task) == [(first, "waiting")]


def test_who_may_withdraw_which_prompt(desk: Desk) -> None:
    scene = desk.scene
    task, _session = desk.started()
    announce(desk, scene.device, scene.other_device)
    prompt = follow(desk, task)
    meta = str(desk.rows("SELECT id FROM hub.event WHERE task_id = %s AND kind = 'task.meta'", task)[0][0])
    other_task, _other = desk.started()
    for event in (new_id(), meta, first_prompt(desk, other_task)):
        response = withdraw(scene.writer.browser, task, event)
        assert (response.status_code, response.json()["error"]) == (404, "not_found"), event
    response = withdraw(scene.writer.browser, new_id(), prompt)
    assert (response.status_code, response.json()["error"]) == (404, "not_found")
    response = withdraw(scene.reader.browser, task, prompt)
    assert (response.status_code, response.json()["error"]) == (403, "forbidden")
    grant_write(desk, scene.reader)
    response = withdraw(scene.reader.browser, task, prompt)
    assert (response.status_code, response.json()["error"]) == (403, "forbidden")
    # the author's agent acts as the author
    response = withdraw(agent_client(desk.hub, UUID(scene.writer.id)), task, prompt)
    assert (response.status_code, response.json()) == (200, {"state": "withdrawing"})


def test_a_prompt_row_of_another_workgroup_is_not_withdrawn(desk: Desk) -> None:
    """A prompt row stored in the scope of another workgroup than its task's is no prompt of the task: its withdrawal
    is `not_found` and writes nothing (check 7 of `agent_hub.events.store`)."""
    scene = desk.scene
    task, _session = desk.started()
    announce(desk, scene.device, scene.other_device)
    prompt = follow(desk, task)
    other = new_id()
    scene.draft.add("wg_create", scene.admin, wg=other, epoch=1)
    scene.draft.add("grant", scene.admin, subject=scene.writer.id, wg=other, access="write")
    wraps = scene.draft.wraps(scene.admin, "wg", other, 1, [scene.admin, scene.writer])
    response = scene.draft.post(scene.admin, wraps)
    assert response.status_code == 200, response.text
    # the same rows as a stored prompt of another workgroup's scope that names this task
    desk.execute("UPDATE hub.task SET wg_id = %s WHERE id = %s", other, task)
    response = withdraw(scene.writer.browser, task, prompt)
    assert (response.status_code, response.json()["error"]) == (404, "not_found")
    assert desk.rows("SELECT count(*) FROM hub.prompt_withdrawal WHERE event_id = %s", prompt) == [(0,)]
    assert audit_rows(desk, "prompt.withdraw") == []
    desk.execute("UPDATE hub.task SET wg_id = %s WHERE id = %s", scene.wg, task)
    response = withdraw(scene.writer.browser, task, prompt)
    assert (response.status_code, response.json()) == (200, {"state": "withdrawing"})


def test_only_a_prompt_in_the_queue_can_be_withdrawn(desk: Desk) -> None:
    writer = desk.scene.writer.browser
    task, session = desk.started()
    announce(desk, desk.scene.device, desk.scene.other_device)
    first = first_prompt(desk, task)
    desk.walk(session, "prompt_delivering", "working")
    response = withdraw(writer, task, first)
    assert (response.status_code, response.json()["error"]) == (409, "version_conflict")
    second, third = follow(desk, task), follow(desk, task)
    assert withdraw(writer, task, second).json() == {"state": "withdrawing"}
    # the device had handed it to the guest already: it is delivered
    desk.walk(session, "idle", "working")
    assert states(desk, task) == [(third, "waiting")]
    assert withdrawals(desk, task) == [(second, "too_late")]
    response = withdraw(writer, task, second)
    assert (response.status_code, response.json()["error"]) == (409, "version_conflict")
    # the prompts of a failed session wait for "Retry", they are not in the queue (a failure of the session's own
    # work: one of the platform gets its automatic next attempt, which takes them, HOT-51)
    desk.transition(session, "failed", "oom")
    assert states(desk, task) == []
    response = withdraw(writer, task, third)
    assert (response.status_code, response.json()["error"]) == (409, "version_conflict")


def test_a_withdrawal_reads_the_routing_once(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, published: MemoryPublisher
) -> None:
    """The withdrawal reads the task's routing once and takes the queue and the check for a delivered prompt from it
    (it read the same routing twice in one transaction before); with a device, nothing changes the routing in between.
    The answer and the queue are as before."""
    device, writer = desk.scene.device, desk.scene.writer
    task, session = desk.started()
    first = first_prompt(desk, task)
    second = follow(desk, task)
    announce(desk, device)
    read: list[list[str]] = []
    main_sessions = prompts.main_sessions

    def counted(connection: Any, task_ids: Any) -> Any:
        read.append([str(task) for task in task_ids])
        return main_sessions(connection, task_ids)

    monkeypatch.setattr(prompts, "main_sessions", counted)
    published.clear()
    assert withdraw(writer.browser, task, second).json() == {"state": "withdrawing"}
    assert read == [[task]]
    assert reconciles(published) == [(device.id, {})]
    monkeypatch.undo()
    assert states(desk, task) == [(first, "waiting"), (second, "withdrawing")]
    assert {entry["session_id"] for entry in queue(desk, task)["prompts"]} == {session}
    # a prompt already delivered is refused as before, from the same single read
    desk.walk(session, "prompt_delivering", "working")
    read.clear()
    monkeypatch.setattr(prompts, "main_sessions", counted)
    response = withdraw(writer.browser, task, first)
    assert (response.status_code, response.json()["error"]) == (409, "version_conflict")
    assert read == [[task]]


# --- withdrawal without a device -------------------------------------------------------------------------------------


def test_without_a_device_a_prompt_is_withdrawn_at_once(desk: Desk, published: MemoryPublisher) -> None:
    desk.offline(desk.scene.device)
    desk.offline(desk.scene.other_device)
    writer = desk.scene.writer.browser
    task, session = desk.started()
    first = first_prompt(desk, task)
    second = follow(desk, task)
    published.clear()
    assert withdraw(writer, task, second).json() == {"state": "withdrawn"}
    assert desk.session(session)["state"] == "requested"
    assert states(desk, task) == [(first, "waiting_for_device")]
    assert withdrawals(desk, task) == [(second, "withdrawn")]
    # the last prompt of a session that never delivered one: the session ends as well
    assert withdraw(writer, task, first).json() == {"state": "withdrawn"}
    assert desk.session(session)["state"] == "stopped"
    assert states(desk, task) == []
    assert [row[3] for row in audit_rows(desk, "prompt.withdraw")] == [{"state": "withdrawn"}] * 2
    assert reconciles(published) == []
    assert withdraw(writer, task, first).json() == {"state": "withdrawn"}


# --- the session learns who triggered it -----------------------------------------------------------------------------


def test_a_main_session_is_triggered_by_the_author_of_its_first_prompt(desk: Desk) -> None:
    desk.offline(desk.scene.other_device)  # one device: every session of the task reports from it (ADR-1452)
    scene = desk.scene
    task, first = desk.started()
    assert desk.session(first)["triggered_by"] == scene.writer.id
    detail = scene.writer.browser.get(f"/v1/tasks/{task}").json()
    assert [entry["session"]["triggered_by"] for entry in detail["sessions"]] == [scene.writer.id]
    grant_write(desk, scene.reader)
    # a follow-up of another member after the device ended the session: a new session of that member
    desk.walk(first, "prompt_delivering", "working", "idle")
    desk.transition(first, "stopped")
    desk.hub.clock.advance(1)
    follow(desk, task, author=scene.reader)
    second = desk.task(task)["main_session_id"]
    assert (desk.session(second)["triggered_by"], desk.session(second)["owner_id"]) == (
        scene.reader.id,
        scene.writer.id,
    )
    # carried over: the author of the first prompt it takes over
    desk.walk(second, "prompt_delivering", "working", "idle")
    follow(desk, task, author=scene.reader)
    follow(desk, task)
    desk.hub.clock.advance(1)
    desk.transition(second, "stopped")
    third = desk.task(task)["main_session_id"]
    assert third != second
    assert desk.session(third)["triggered_by"] == scene.reader.id


def test_the_next_attempt_after_a_refusal_is_triggered_by_the_first_author(desk: Desk) -> None:
    scene = desk.scene
    grant_write(desk, scene.reader)
    task, first = desk.started(scene.reader)
    follow(desk, task)
    desk.hub.clock.advance(1)
    desk.walk(first, "vm_assigning")
    desk.transition(first, "failed", "capacity_exhausted")
    attempt = desk.task(task)["main_session_id"]
    assert attempt != first
    assert desk.session(attempt)["triggered_by"] == scene.reader.id


# --- notifications ---------------------------------------------------------------------------------------------------


def _waiting(desk: Desk) -> list[tuple[str, str, str]]:
    return [
        (str(row[0]), str(row[1]), str(row[2]))
        for row in desk.rows(
            "SELECT recipient_id, task_id, ref FROM hub.notification WHERE kind = 'prompt.waiting_for_device'"
            " ORDER BY created_at, ref"
        )
    ]


@pytest.mark.parametrize("devices", ["offline", "online"])
def test_a_prompt_for_a_session_without_an_online_device_notifies_its_author(
    desk: Desk, published: MemoryPublisher, devices: str
) -> None:
    writer = desk.scene.writer
    if devices == "offline":
        desk.offline(desk.scene.device)
        desk.offline(desk.scene.other_device)
    published.clear()
    task, session = desk.started()
    assert _waiting(desk) == []  # creating a task notifies nobody: its creator sees the waiting reason
    second = follow(desk, task)
    if devices == "online":
        assert _waiting(desk) == []
        desk.offline(desk.scene.device)
        third = follow(desk, task)
        assert _waiting(desk) == [(writer.id, task, third)]
        return
    assert _waiting(desk) == [(writer.id, task, second)]
    sent = [entry for entry in published.items() if entry.audience.kind == "user" and entry.frame == "notification"]
    assert [(str(entry.audience.id), entry.data["ref"]) for entry in sent] == [(writer.id, second)]
    assert sent[0].data["kind"] == "prompt.waiting_for_device"
    # the frame is published after the commit with the author's unread count, the number the bell shows as it is
    contracts = contracts_registry()
    frame = {"$ref": f"{ID_BASE}ws/sse/objects.json#/$defs/data_notification"}
    StrictValidator(frame, registry=contracts.registry).validate(sent[0].data)
    assert sent[0].data["unread"] == writer.browser.get("/v1/me").json()["unread_notifications"] >= 1
    # a session that ended: the follow-up's new session finds no device either
    desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    # the scheduler's worker tells it right after the answer, at its own time (ADR-2431 decision 9 as amended): later
    # than the request's notice of `second`, as the hub's clock is in production
    desk.hub.clock.advance(1)
    third = follow(desk, task)
    assert _waiting(desk)[-1] == (writer.id, task, third)


def test_a_device_going_offline_notifies_the_authors_of_its_waiting_prompts(desk: Desk) -> None:
    device, writer = desk.scene.device, desk.scene.writer
    desk.offline(desk.scene.other_device)  # one device: both tasks run on it (ADR-1452 spreads them otherwise)
    notification_signals.bind(desk.hub.app.state.hub)
    try:
        task, session = desk.started()
        first = first_prompt(desk, task)
        other_task, other_session = desk.started()
        assert desk.session(other_session)["device_id"] == device.id
        desk.walk(other_session, "prompt_delivering", "working", "idle")
        follow(desk, other_task)
        desk.transition(other_session, "stopping")  # its prompt is no longer pending at the device
        went = {"device_id": UUID(device.id), "online": 0}
        notification_signals.on_presence("device.presence", {**went, "online": 1})
        notification_signals.on_presence("device.presence", went)  # still online when the work runs
        notification_signals.wait()
        assert _waiting(desk) == []
        desk.offline(device)
        desk.execute("UPDATE hub.wg_access SET revoked_seq = 999 WHERE wg_id = %s AND user_id = %s", desk.wg, writer.id)
        notification_signals.on_presence("device.presence", went)  # the author reads the workgroup no more
        notification_signals.wait()
        assert _waiting(desk) == []
        desk.execute(
            "UPDATE hub.wg_access SET revoked_seq = NULL WHERE wg_id = %s AND user_id = %s", desk.wg, writer.id
        )
        notification_signals.on_presence("device.presence", went)
        notification_signals.on_presence("device.presence", went)  # once per prompt
        notification_signals.wait()
        assert _waiting(desk) == [(writer.id, task, first)]
        assert desk.session(session)["device_id"] == device.id
    finally:
        notification_signals.wait()
        notification_signals.bind(None)


def test_a_retired_device_notifies_no_author_that_a_prompt_waits_for_it(desk: Desk) -> None:
    """ADR-5845: the retirement announces the end of the connection, but the device never returns."""
    device, writer = desk.scene.device, desk.scene.writer
    desk.offline(desk.scene.other_device)
    notification_signals.bind(desk.hub.app.state.hub)
    try:
        task, _session = desk.started()
        first_prompt(desk, task)
        desk.offline(device)
        desk.execute(
            "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = 'sold'"
            " WHERE id = %s",
            desk.hub.clock(),
            UUID(writer.id),
            device.id,
        )
        notification_signals.on_presence("device.presence", {"device_id": UUID(device.id), "online": 0})
        notification_signals.wait()
        assert _waiting(desk) == []
    finally:
        notification_signals.wait()
        notification_signals.bind(None)


def test_a_prompt_of_the_own_agent_is_its_users(desk: Desk) -> None:
    """An agent is never more and never less than its user (11-agent-access.md section 6, ADR-082): the prompt of a
    user's own-identity agent (its author is the agent's ID) is withdrawn by the user and by the agent, a new main
    session that takes it over is triggered by the user, and its waiting notice reaches the user."""
    scene = desk.scene
    own = own_agent(desk.hub, scene.writer, [scene.draft])
    task, first = desk.started()
    announce(desk, scene.device, scene.other_device)
    by_agent = follow(desk, task, author=own.actor)
    assert desk.rows("SELECT author_id::text FROM hub.event WHERE id = %s", by_agent) == [(own.actor.id,)]
    assert withdraw(scene.writer.browser, task, by_agent).json() == {"state": "withdrawing"}
    other = follow(desk, task, author=own.actor)
    assert withdraw(own.actor.browser, task, other).json() == {"state": "withdrawing"}
    grant_write(desk, scene.reader)
    response = withdraw(scene.reader.browser, task, follow(desk, task, author=own.actor))
    assert (response.status_code, response.json()["error"]) == (403, "forbidden")
    # carried over after the device ended the session: the next session is the user's
    desk.walk(first, "prompt_delivering", "working", "idle")
    desk.hub.clock.advance(1)
    carried = follow(desk, task, author=own.actor)
    desk.transition(first, "stopped")
    second = desk.task(task)["main_session_id"]
    assert second != first
    assert desk.session(second)["triggered_by"] == scene.writer.id
    # no online device: the notice goes to the user, not to the agent's ID
    desk.offline(scene.device)
    desk.offline(scene.other_device)
    waiting = follow(desk, task, author=own.actor)
    assert (scene.writer.id, task, waiting) in _waiting(desk)
    assert all(recipient != own.actor.id for recipient, _task, _ref in _waiting(desk))
    assert carried != waiting


def test_the_queue_is_capped(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-086 section 2: at most `QUEUE_MAX` prompts, the oldest, and `truncated` when cut."""
    monkeypatch.setattr(task_queue, "QUEUE_MAX", 1)
    task, _session = desk.started()
    first = first_prompt(desk, task)
    follow(desk, task)
    found = queue(desk, task, desk.scene.reader)
    assert [entry["event_id"] for entry in found["prompts"]] == [first]
    assert found["truncated"] is True
    assert (found["next_after"], found["total"]) == (found["prompts"][0]["scope_seq"], 2)


def _page(desk: Desk, task: str, **params: Any) -> Json:
    response = desk.scene.reader.browser.get(f"/v1/tasks/{task}/queue", params=params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_the_queue_answers_the_page_asked_for_and_its_total(desk: Desk) -> None:
    """#2825: `limit` prompts behind `after`, the cursor of the next page and the length of the whole queue on every
    page; a page is never `truncated`. A prompt delivered between two pages leaves the queue and its total, and the
    next page goes on behind the cursor all the same."""
    task, session = desk.started()
    events = [first_prompt(desk, task), follow(desk, task), follow(desk, task)]
    whole = queue(desk, task)
    assert ([entry["event_id"] for entry in whole["prompts"]], whole["next_after"], whole["total"]) == (events, None, 3)
    page = _page(desk, task, limit="2")
    assert (page["prompts"], page["next_after"], page["total"]) == (
        whole["prompts"][:2],
        whole["prompts"][1]["scope_seq"],
        3,
    )
    assert "truncated" not in page
    last = _page(desk, task, limit="2", after=str(page["next_after"]))
    assert (last["prompts"], last["next_after"], last["total"]) == (whole["prompts"][2:], None, 3)
    exact = _page(desk, task, limit="3")
    assert (len(exact["prompts"]), exact["next_after"]) == (3, None)
    desk.walk(session, "prompt_delivering", "working")
    rest = _page(desk, task, limit="1", after=str(whole["prompts"][0]["scope_seq"]))
    assert ([entry["event_id"] for entry in rest["prompts"]], rest["total"]) == (events[1:2], 2)
    assert rest["next_after"] == whole["prompts"][1]["scope_seq"]
    beyond = _page(desk, task, limit="1", after=str(whole["prompts"][2]["scope_seq"]))
    assert (beyond["prompts"], beyond["next_after"], beyond["total"]) == ([], None, 2)


@pytest.mark.parametrize("name", ["limit", "after"])
@pytest.mark.parametrize("value", ["", "-1", "x", "9" * 400, "9" * 5000], ids=["empty", "sign", "text", "400", "5000"])
def test_the_queue_refuses_a_bound_or_cursor_out_of_form(desk: Desk, name: str, value: str) -> None:
    """Also an empty text and a number of any length, which is refused before it is converted."""
    task, _session = desk.started()
    reader = desk.scene.reader.browser
    response = reader.get(f"/v1/tasks/{task}/queue", params={name: value}, extensions={"contract": False})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


@pytest.mark.parametrize("limit", ["0", "201"])
def test_the_queue_refuses_a_page_out_of_bounds(desk: Desk, limit: str) -> None:
    task, _session = desk.started()
    reader = desk.scene.reader.browser
    response = reader.get(f"/v1/tasks/{task}/queue", params={"limit": limit}, extensions={"contract": False})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
