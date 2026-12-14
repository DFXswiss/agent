"""U-HUB-hostbridge (ADR-904 section 4, stage S4a; decisions 5 and 13; 03-api.md sections 4.1, 4.5 and 6.1): the hub
decides every use of the owner's laptop bridge - the owner's own task, released to a workgroup of the owner's private
organization where the owner alone writes, on an own device of that organization, the bridge connected - hands the
request to the bridge's long poll, relays its sealed answer or its reason, ends a request that is not taken or answered
in time and never queues one; the audit names type, outcome and duration, never a command or an output."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import httpx
import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.ids import uuid7
from agent_hub.hostbridge import relay, routes, service
from agent_hub.notifications import rules
from agent_hub.push import sender
from tests.platform.hub.agents.own import OwnAgent, own_agent
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor, OrgDraft

Json = dict[str, Any]


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


@dataclass
class Scene:
    """The owner (the scene's writer), the owner's private organization with an own device, the owner's own-identity
    agent (the laptop bridge) and a task with a session on the device."""

    desk: Desk
    owner: Actor
    draft: OrgDraft
    wg: str
    device: Actor
    agent: OwnAgent
    task: str
    session: str

    def operation(self, session: str | None = None, op_type: str = "host.exec", state: str = "accepted") -> str:
        """A registered host operation of the session (the registration itself is the operations suite's)."""
        operation, now = uuid7(), self.desk.hub.clock()
        with self.desk.hub.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
                " created_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, %s, %s, %s FROM hub.session"
                " WHERE id = %s",
                (operation, op_type, state, now, session or self.session),
            )
        return operation

    def ask(
        self,
        operation: str,
        *,
        session: str | None = None,
        attempt: int = 1,
        wait: int = 0,
        device: Actor | None = None,
        checked: bool = True,
        params: Json | bool | None = True,
    ) -> httpx.Response:
        body: Json = {
            "operation_id": operation,
            "session_id": session or self.session,
            "attempt": attempt,
            "wait_seconds": wait,
        }
        if params is True:  # the device's sealed parameters, as the hub sees them (content-free checks)
            body["params"] = self.envelope(operation, kind="host.params", author=(device or self.device).id)
        elif isinstance(params, dict):
            body["params"] = params
        client = self.desk.client(device or self.device)
        return client.post("/v1/device/host/request", json=body, extensions={"contract": checked})

    def answered(self, operation: str, **options: Any) -> Json:
        response = self.ask(operation, **options)
        assert response.status_code == 200, response.text
        return dict(response.json())

    @property
    def bridge(self) -> Any:
        return self.agent.actor.client

    def switch(self, enabled: bool) -> Json:
        response = self.bridge.put("/v1/me/host", json={"enabled": enabled})
        assert response.status_code == 200, response.text
        return dict(response.json())

    def release(self, enabled: bool = True, wg: str | None = None, actor: Actor | None = None) -> httpx.Response:
        who = actor or self.owner
        response: httpx.Response = cast(Any, who.client).put(
            f"/v1/workgroups/{wg or self.wg}/host", json={"enabled": enabled}
        )
        return response

    def poll(self, relay: bool = True) -> Json:
        response = self.bridge.post("/v1/me/host/poll", json={"relay": True} if relay else {})
        assert response.status_code == 200, response.text
        return dict(response.json())

    def envelope(self, operation: str, **header: Any) -> Json:
        """A sealed envelope of the operation's answer as the hub sees it (its checks are content-free)."""
        fields = {
            "v": 1,
            "alg": "A256GCM-HKDF",
            "id": uuid7(),
            "org": self.draft.id,
            "scope": "wg",
            "scope_id": self.wg,
            "epoch": 1,
            "wg": self.wg,
            "task": self.task,
            "session": self.session,
            "author": self.agent.actor.id,
            "kind": "host.answer",
            "ref": operation,
            "ts": "2026-12-12T08:00:00.000Z",
            "lh": 3,
            "salt": "A" * 43,
            "nonce": "A" * 16,
            **header,
        }
        return {"header": fields, "ct": "c2VhbGVkLWFuc3dlci1vZi10aGUtYnJpZGdl", "sig": "B" * 85 + "A"}

    def answer(self, operation: str, *, attempt: int = 1, checked: bool = True, **body: Any) -> httpx.Response:
        return cast(
            httpx.Response,
            self.bridge.post(
                "/v1/me/host/answer",
                json={"operation_id": operation, "attempt": attempt, **body},
                extensions={"contract": checked},
            ),
        )

    def requests(self) -> list[tuple[Any, ...]]:
        return self.desk.world.rows(
            "SELECT operation_id::text, attempt, state, outcome, sealed IS NOT NULL FROM hub.host_request"
            " ORDER BY created_at, operation_id"
        )

    def audits(self, action: str = "host.use") -> list[tuple[Any, ...]]:
        return self.desk.world.rows(
            "SELECT result, actor_kind, target_id, detail FROM hub.audit WHERE action = %s ORDER BY seq", action
        )


def _task(desk: Desk, wg: str, owner: Actor) -> str:
    task, now = uuid7(), desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " SELECT %s, org_id, id, %s, 'working', %s, %s, %s FROM hub.wg WHERE id = %s",
            (task, owner.id, now, now, now, wg),
        )
    return task


def _session(desk: Desk, task: str, device: str, state: str = "working") -> str:
    session, now = uuid7(), desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
            " SELECT %s, id, org_id, wg_id, owner_id, %s, 0, %s, %s FROM hub.task WHERE id = %s",
            (session, device, state, now, task),
        )
    return session


@pytest.fixture
def scene(desk: Desk) -> Scene:
    owner = desk.world.user()
    draft = desk.world.private_org(owner)
    agent = own_agent(desk.hub, owner, [draft])
    device = desk.fleet.org_device(draft)
    task = _task(desk, draft.default_wg, owner)
    return Scene(desk, owner, draft, draft.default_wg, device, agent, task, _session(desk, task, device.id))


def _ready(scene: Scene) -> None:
    """Released and switched on (the bridge counts as connected)."""
    assert scene.release().status_code == 200
    scene.switch(True)


def test_a_command_goes_to_the_owners_bridge_and_its_sealed_answer_comes_back(scene: Scene) -> None:
    _ready(scene)
    operation = scene.operation()
    assert scene.answered(operation) == {"outcome": "pending"}
    # the same attempt again: the hub holds the same request (no second one), still waiting for the bridge
    assert scene.answered(operation) == {"outcome": "pending"}
    taken = scene.poll()
    assert taken["enabled"] is True
    # the device's sealed parameters, handed over from the hub's memory (never stored)
    params = taken["request"].pop("params")
    assert (params["header"]["kind"], params["header"]["ref"]) == ("host.params", operation)
    assert taken["request"] == {
        "operation_id": operation,
        "attempt": 1,
        "type": "host.exec",
        "org_id": scene.draft.id,
        "wg_id": scene.wg,
        "task_id": scene.task,
        "session_id": scene.session,
        "device_id": scene.device.id,
        "created_at": taken["request"]["created_at"],
    }
    assert scene.poll() == {"enabled": True, "request": None}  # taken once
    assert scene.answered(operation) == {"outcome": "pending"}
    scene.desk.hub.clock.advance(2.5)
    envelope = scene.envelope(operation)
    response = scene.answer(operation, answer=envelope)
    assert response.status_code == 200, response.text
    assert response.json() == {"recorded": True}
    assert scene.answered(operation) == {"outcome": "ok", "answer": envelope}
    assert scene.answer(operation, answer=envelope).json() == {"recorded": False}  # ended
    # the row keeps no content: the answer passed through the hub's memory only (owner decision of 2026-12-12)
    assert scene.requests() == [(operation, 1, "answered", "ok", False)]
    assert relay.RELAY.take_answer((UUID(operation), 1)) is None  # taken by the device
    rows = scene.audits()
    assert [(result, kind) for result, kind, _target, _detail in rows] == [
        ("ok", "main_agent"),
        ("ok", "user"),
        ("ok", "user"),
    ]
    assert [detail for *_rest, detail in rows] == [
        {"operation_id": operation, "attempt": 1, "type": "host.exec", "outcome": "started"},
        {"operation_id": operation, "attempt": 1, "type": "host.exec", "outcome": "taken"},
        {"operation_id": operation, "attempt": 1, "type": "host.exec", "outcome": "ok", "duration_ms": 2500},
    ]
    # the audit and the request rows name no command, path or output
    assert "command" not in str(rows)


def test_the_hub_holds_a_request_and_a_poll_while_nothing_happens(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routes, "HOLD", 0.2)
    monkeypatch.setattr(routes, "STEP", 0.05)
    _ready(scene)
    operation = scene.operation()
    assert scene.answered(operation) == {"outcome": "pending"}
    scene.poll()  # takes it
    assert scene.poll() == {"enabled": True, "request": None}  # held, then nothing
    assert scene.answered(operation) == {"outcome": "pending"}


@pytest.mark.parametrize(
    ("change", "code", "message"),
    [
        ("not_released", "rights_denied", service.NOT_RELEASED),
        ("taken_back", "rights_denied", service.NOT_RELEASED),
        ("not_own_device", "rights_denied", service.NOT_OWN_DEVICE),
        ("operation_done", "rights_denied", service.NOT_OPEN),
        ("session_ended", "rights_denied", service.NOT_OPEN),
        ("never_on", "host_offline", service.OFFLINE.format(seen="never")),
    ],
)
def test_the_hub_refuses_what_it_does_not_serve(scene: Scene, change: str, code: str, message: str) -> None:
    desk = scene.desk
    if change != "not_released":
        assert scene.release().status_code == 200
    if change != "never_on":
        scene.switch(True)
    session, device = scene.session, scene.device
    if change == "taken_back":
        assert scene.release(False).status_code == 200
    if change == "not_own_device":
        device, _seq = desk.fleet.platform_device()
        session = _session(desk, scene.task, device.id)
        desk.fleet.execute("UPDATE hub.device SET state = 'active' WHERE id = %s", device.id)
    operation = scene.operation(session, state="succeeded" if change == "operation_done" else "accepted")
    if change == "session_ended":
        desk.fleet.execute("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE id = %s", session)
    found = scene.ask(operation, session=session, device=device)
    if change in ("not_own_device", "session_ended"):
        # the device route admits only a device of the session's workgroup and a running session of it
        assert found.status_code in (200, 403, 404), found.text
        if found.status_code != 200:
            return
    assert found.status_code == 200, found.text
    assert found.json() == {"outcome": "failed", "code": code, "message": message}
    assert scene.requests() == []
    [(result, _kind, target, detail)] = scene.audits()
    assert (result, target, detail) == (
        "denied",
        operation,
        {"operation_id": operation, "attempt": 1, "type": "host.exec", "outcome": code},
    )


def test_a_workgroup_with_another_writer_is_not_served(scene: Scene) -> None:
    """Decision 13 at every use: a second member of the private organization ends the owner-only rule."""
    _ready(scene)
    scene.desk.world.join(scene.draft, scene.desk.scene.reader)
    operation = scene.operation()
    assert scene.answered(operation) == {
        "outcome": "failed",
        "code": "rights_denied",
        "message": service.NOT_OWNER_ONLY,
    }


def test_an_unknown_or_foreign_operation_is_not_found(scene: Scene) -> None:
    _ready(scene)
    assert scene.ask(uuid7()).status_code == 404
    operation = scene.operation(op_type="github.comment")
    assert scene.ask(operation).status_code == 404  # not a host operation
    other = scene.operation()
    assert scene.ask(other, session=_session(scene.desk, scene.task, scene.device.id)).status_code == 404


def test_a_bridge_that_was_seen_too_long_ago_is_offline_and_a_command_is_never_queued(scene: Scene) -> None:
    _ready(scene)
    seen = scene.poll()
    assert seen == {"enabled": True, "request": None}
    last = scene.desk.hub.clock()
    scene.desk.hub.clock.advance(service.ONLINE.total_seconds() + 1)
    operation = scene.operation()
    found = scene.answered(operation)
    stamp = last.strftime("%Y-%m-%dT%H:%M:%S.") + f"{last.microsecond // 1000:03d}Z"
    assert found == {"outcome": "failed", "code": "host_offline", "message": service.OFFLINE.format(seen=stamp)}
    # switched off: offline as well
    scene.switch(False)
    assert scene.answered(scene.operation())["code"] == "host_offline"


def test_a_session_may_wait_for_the_laptop_but_no_longer_than_it_asked(scene: Scene) -> None:
    assert scene.release().status_code == 200
    operation = scene.operation()
    assert scene.answered(operation, wait=120) == {"outcome": "pending"}
    scene.desk.hub.clock.advance(119)
    scene.switch(True)
    taken = scene.poll()["request"]
    assert taken["operation_id"] == operation
    # a second one the laptop does not take within its time fails host_offline and is never handed over later
    second = scene.operation()
    assert scene.answered(second, wait=40) == {"outcome": "pending"}
    scene.desk.hub.clock.advance(41)
    assert scene.answered(second) == {
        "outcome": "failed",
        "code": "host_offline",
        "message": service.REASONS["host_offline"][1],
    }
    assert scene.poll() == {"enabled": True, "request": None}
    assert scene.answered(second)["code"] == "host_offline"  # ended stays ended


def test_a_session_that_waits_for_the_laptop_tells_the_owner_without_content(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-904 section 4 (stage S4b): while a session waits with `wait_seconds`, the owner gets "a session wants your
    laptop" - a `host.waiting` row of the task, in the app and as a push notification, naming only the operation. Once
    per operation; nothing while the bridge is connected or when the session does not wait."""
    published: list[Any] = []
    pushed: list[Any] = []
    original = rules.publish_rows

    def publish_rows(rows: Any, pool: Any) -> None:
        published.extend(rows)
        original(rows, pool)

    monkeypatch.setattr(rules, "publish_rows", publish_rows)
    monkeypatch.setattr(sender, "deliver", pushed.extend)
    assert scene.release().status_code == 200
    operation = scene.operation(op_type="host.applescript")
    assert scene.answered(operation, wait=120) == {"outcome": "pending"}
    assert scene.answered(operation, wait=120) == {"outcome": "pending"}  # the same attempt: no second notice
    rows = scene.desk.world.rows(
        "SELECT recipient_id::text, kind, org_id::text, wg_id::text, task_id::text, ref FROM hub.notification"
        " WHERE kind = 'host.waiting'"
    )
    assert rows == [(scene.owner.id, "host.waiting", scene.draft.id, scene.wg, scene.task, operation)]
    assert [(row.kind, row.ref, str(row.recipient_id)) for row in published] == [
        ("host.waiting", operation, scene.owner.id)
    ]
    assert [row.kind for row in pushed] == ["host.waiting"]
    assert sender.variant("host.waiting", operation) == "laptop"
    frame = published[0].frame()
    assert frame["detail"] == {"operation": operation}
    assert frame["target"] == {"kind": "task", "org": scene.draft.id, "task": scene.task}
    # the owner's list names it, opening it leads to the task
    listed = cast(Any, scene.owner.client).get("/v1/notifications").json()["notifications"]
    assert [(item["kind"], item["detail"]) for item in listed] == [("host.waiting", {"operation": operation})]
    # no notice while the bridge is connected, and none for a session that does not wait
    scene.switch(True)
    assert scene.answered(scene.operation(), wait=60) == {"outcome": "pending"}
    scene.switch(False)
    assert scene.answered(scene.operation())["code"] == "host_offline"
    assert len(scene.desk.world.rows("SELECT 1 FROM hub.notification WHERE kind = 'host.waiting'")) == 1
    assert len(published) == 1


def test_a_waiting_notice_goes_only_to_an_owner_who_reads_the_workgroup(scene: Scene) -> None:
    """`host_waiting_rule` notifies only while the owner reads the task's workgroup (a lost access never learns of the
    task); the hub's admission refuses such a task anyway (decision 13), so the rule is checked on its own."""
    now = scene.desk.hub.clock()
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        stranger = scene.desk.world.user()
        written = rules.host_waiting_rule(
            connection,
            cast(Any, stranger.id),
            org=cast(Any, scene.draft.id),
            wg=cast(Any, scene.wg),
            task=cast(Any, scene.task),
            operation=cast(Any, uuid7()),
            now=now,
        )
    assert written == []


def test_a_session_that_waits_again_and_again_pushes_once_while_the_notice_is_unread(scene: Scene) -> None:
    """Review 2 of #1044 at 2eb6f0d: `host.waiting` is not written again for the same task while an earlier one is
    unread - a session whose operations wait for the laptop again and again pushes the owner once; once read, the next
    one notifies again."""
    now = scene.desk.hub.clock()

    def waiting(task: Any) -> int:
        with scene.desk.hub.pool.connection() as connection, connection.transaction():
            written = rules.host_waiting_rule(
                connection,
                cast(Any, scene.owner.id),
                org=cast(Any, scene.draft.id),
                wg=cast(Any, scene.wg),
                task=cast(Any, task),
                operation=cast(Any, uuid7()),
                now=now,
            )
        return len(written)

    assert [waiting(scene.task), waiting(scene.task)] == [1, 0]
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.notification SET read_at = created_at WHERE kind = 'host.waiting'")
    assert waiting(scene.task) == 1


@pytest.mark.parametrize("op_type", ["host.applescript", *service.BROWSER_TYPES])
def test_the_operations_of_stage_s4b_take_the_same_path(scene: Scene, op_type: str) -> None:
    """ADR-904 stage S4b adds operations on S4a's path: the hub decides each like `host.exec` - admitted, handed to the
    bridge with its type, answered sealed, audited without content."""
    _ready(scene)
    operation = scene.operation(op_type=op_type)
    assert scene.answered(operation) == {"outcome": "pending"}
    assert scene.poll()["request"]["type"] == op_type
    envelope = scene.envelope(operation)
    assert scene.answer(operation, answer=envelope).json() == {"recorded": True}
    assert scene.answered(operation) == {"outcome": "ok", "answer": envelope}
    assert [detail["type"] for *_rest, detail in scene.audits()] == [op_type] * 3


def test_a_taken_request_without_answer_ends_as_timeout(scene: Scene) -> None:
    _ready(scene)
    operation = scene.operation()
    scene.answered(operation)
    scene.poll()
    scene.desk.hub.clock.advance(service.ANSWER.total_seconds() + 1)
    assert scene.answered(operation) == {
        "outcome": "failed",
        "code": "timeout",
        "message": service.REASONS["timeout"][1],
    }
    assert scene.answer(operation, reason="denied").json() == {"recorded": False}
    assert scene.requests() == [(operation, 1, "failed", "timeout", False)]


@pytest.mark.parametrize("reason", sorted(service.BRIDGE_REASONS))
def test_the_bridges_reason_reaches_the_session_as_the_hubs_sentence(scene: Scene, reason: str) -> None:
    _ready(scene)
    operation = scene.operation(op_type="host.file")
    scene.answered(operation)
    scene.poll()
    assert scene.answer(operation, reason=reason).json() == {"recorded": True}
    code, message = service.REASONS[reason]
    assert scene.answered(operation) == {"outcome": "failed", "code": code, "message": message}
    *_rest, (result, kind, _target, detail) = scene.audits()
    assert (result, kind, detail["outcome"], detail["type"]) == ("failed", "user", reason, "host.file")


def test_a_host_operation_runs_at_most_once(scene: Scene) -> None:
    _ready(scene)
    operation = scene.operation()
    scene.answered(operation)
    assert scene.answered(operation, attempt=2) == {
        "outcome": "failed",
        "code": "rights_denied",
        "message": service.REPEATED,
    }
    assert [row[1] for row in scene.requests()] == [1]


def test_at_most_a_few_requests_of_the_owner_are_open(scene: Scene) -> None:
    _ready(scene)
    for _ in range(service.MAX_OPEN_OWNER):
        assert scene.answered(scene.operation()) == {"outcome": "pending"}
    assert scene.answered(scene.operation()) == {"outcome": "failed", "code": "limit_exceeded", "message": service.BUSY}


def test_switching_off_ends_every_open_request_at_once(scene: Scene) -> None:
    _ready(scene)
    waiting, taken = scene.operation(), scene.operation()
    scene.answered(waiting)
    scene.answered(taken)
    # the bridge takes one of them (the order of two requests of the same moment is the hub's)
    first = scene.poll()["request"]["operation_id"]
    waiting, taken = (taken, waiting) if first == taken else (waiting, taken)
    view = scene.switch(False)
    assert (view["enabled"], view["online"]) == (False, False)
    for operation in (waiting, taken):
        assert scene.answered(operation) == {
            "outcome": "failed",
            "code": "host_offline",
            "message": service.REASONS["off"][1],
        }
    assert scene.poll() == {"enabled": False, "request": None}
    assert [row[0] for row in scene.audits("host.switch")] == ["ok", "ok"]
    assert [row[3] for row in scene.audits("host.switch")] == [{"enabled": True}, {"enabled": False}]


def test_a_request_whose_release_ended_is_not_handed_over(scene: Scene) -> None:
    _ready(scene)
    operation = scene.operation()
    scene.answered(operation)
    assert scene.release(False).status_code == 200
    assert scene.poll() == {"enabled": True, "request": None}
    assert scene.answered(operation) == {"outcome": "failed", "code": "rights_denied", "message": service.NOT_RELEASED}


def test_the_answer_is_checked_against_the_request(scene: Scene) -> None:
    _ready(scene)
    operation = scene.operation()
    scene.answered(operation)
    assert scene.answer(operation, reason="denied").json() == {"recorded": False}  # not taken yet
    scene.poll()
    other = uuid7()
    for header in ({"ref": other}, {"session": other}, {"kind": "task.meta"}):
        response = scene.answer(operation, answer=scene.envelope(operation, **header), checked=False)
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid"), header
    broken = scene.envelope(operation)
    broken["ct"] = 7
    assert scene.answer(operation, answer=broken, checked=False).status_code == 400
    bodies: list[dict[str, Any]] = [{}, {"reason": "denied", "answer": scene.envelope(operation)}]
    for body in bodies:
        response = scene.answer(operation, checked=False, **body)
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert scene.answer(uuid7(), reason="denied").status_code == 404
    # another agent of the owner did not take it
    scene.desk.fleet.execute("UPDATE hub.device SET features = array_append(features, 'log.agents_alongside')")
    second = own_agent(scene.desk.hub, scene.owner, [scene.draft], gen=2)
    response = cast(Any, second.actor.client).post(
        "/v1/me/host/answer", json={"operation_id": operation, "attempt": 1, "reason": "denied"}
    )
    assert response.json() == {"recorded": False}
    assert scene.answer(operation, reason="failed").json() == {"recorded": True}


def test_an_answer_outside_its_contract_is_refused(scene: Scene) -> None:
    """Review 2 of #998, defect 9: the sealed answer has exactly the shape of `me-host-answer.request.json` - no other
    key, an event header, strict base64url `ct` of 16 bytes to 256 KiB and a 64-byte `sig` - else `400
    request_invalid` and the request stays taken."""
    _ready(scene)
    operation = scene.operation()
    scene.answered(operation)
    scene.poll()
    good = scene.envelope(operation)
    header = good["header"]
    broken: list[Json] = [
        {**good, "extra": 1},
        {**good, "header": {**header, "extra": 1}},
        {**good, "header": {key: value for key, value in header.items() if key != "lh"}},
        {**good, "header": {**header, "salt": "short"}},
        {**good, "ct": "!!!!" * 8},
        {**good, "ct": "c2VhbGVk"},  # 6 bytes: shorter than the tag
        {**good, "ct": "A" * 349528},  # more than 256 KiB
        {**good, "sig": ""},
        {**good, "sig": "B" * 43},
        {key: value for key, value in good.items() if key != "sig"},
    ]
    for envelope in broken:
        response = scene.answer(operation, answer=envelope, checked=False)
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid"), envelope.keys()
    assert scene.answer(operation, answer=good).json() == {"recorded": True}


def test_only_the_owners_agent_tool_is_the_bridge(scene: Scene) -> None:
    browser = cast(Any, scene.owner.client)
    for method, path, body in (
        ("PUT", "/v1/me/host", {"enabled": True}),
        ("POST", "/v1/me/host/poll", {}),
        ("POST", "/v1/me/host/answer", {"operation_id": uuid7(), "attempt": 1, "reason": "denied"}),
    ):
        response = browser.request(method, path, json=body)
        assert (response.status_code, response.json()) == (
            403,
            {"error": "forbidden", "detail": {"reason": "agent_only"}},
        ), path


def test_the_agent_of_a_platform_session_never_switches_releases_or_serves_the_bridge(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1038 (outside its diff): the pipeline admits every active agent of the user on a browser route,
    also the agent a platform session holds (`hub.agent.session_id`, a hosted orchestrator or hosted session). Such an
    agent must not switch the bridge on after the owner's off, release it, or take and answer the owner's requests in
    place of the laptop; the person's browser may still release, the personal agent tool may do all four."""
    monkeypatch.setattr(routes, "HOLD", 0.0)
    scene.desk.fleet.execute("UPDATE hub.device SET features = array_append(features, 'log.agents_alongside')")
    held = own_agent(scene.desk.hub, scene.owner, [scene.draft], gen=2)
    # the agent the session's device paired for the session (`agent_hub.agents.orchestrator`: session, device and the
    # device's signature of the key)
    scene.desk.fleet.execute(
        "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
        scene.session,
        scene.device.id,
        bytes(64),
        held.actor.id,
    )
    _ready(scene)
    operation = scene.operation()
    assert scene.answered(operation) == {"outcome": "pending"}
    session_agent = cast(Any, held.actor.client)
    refused = {"error": "forbidden", "detail": {"reason": "personal_agent_only"}}
    for method, path, body in (
        ("PUT", "/v1/me/host", {"enabled": True}),
        ("PUT", "/v1/me/host", {"enabled": False}),
        ("POST", "/v1/me/host/poll", {}),
        ("POST", "/v1/me/host/answer", {"operation_id": operation, "attempt": 1, "reason": "denied"}),
        ("PUT", f"/v1/workgroups/{scene.wg}/host", {"enabled": True}),
        ("PUT", f"/v1/workgroups/{scene.wg}/host", {"enabled": False}),
    ):
        response = session_agent.request(method, path, json=body)
        assert (response.status_code, response.json()) == (403, refused), (method, path, body)
    # nothing changed: the request still waits for the laptop, the switch and the release are the owner's
    assert scene.requests() == [(operation, 1, "waiting", None, False)]
    assert [row[3] for row in scene.audits("host.switch")] == [{"enabled": True}]
    assert [row[3] for row in scene.audits("host.release")] == [{"enabled": True}]
    # the session's agent still reads the view (a read changes nothing)
    assert session_agent.get("/v1/me/host").status_code == 200
    # the person's browser releases, the personal agent tool switches, polls and answers
    assert scene.release(False).status_code == 200
    assert cast(Any, scene.bridge).put(f"/v1/workgroups/{scene.wg}/host", json={"enabled": True}).status_code == 200
    assert scene.poll()["request"]["operation_id"] == operation
    assert scene.answer(operation, reason="denied").json() == {"recorded": True}


def test_the_release_needs_the_owners_private_workgroup(scene: Scene) -> None:
    desk = scene.desk
    team = desk.world.public_org(scene.owner).default_wg  # the owner alone writes, but no private organization
    response = scene.release(wg=team)
    assert (response.status_code, response.json()) == (
        403,
        {"error": "forbidden", "detail": {"reason": "not_owner_only"}},
    )
    # taking a release back is always possible
    assert scene.release(False, wg=team).status_code == 200
    # a reader of the private workgroup may not release it
    response = scene.release(actor=desk.scene.stranger)
    assert response.status_code in (403, 404)
    found = scene.release()
    assert found.status_code == 200
    assert found.json() == {"wg_id": scene.wg, "enabled": True, "set_at": found.json()["set_at"]}
    assert [row[3] for row in scene.audits("host.release")] == [{"enabled": False}, {"enabled": True}]


def test_the_owner_reads_the_bridge_as_the_hub_holds_it(scene: Scene) -> None:
    view = cast(Any, scene.owner.client).get("/v1/me/host")
    assert view.json() == {"enabled": False, "seen_at": None, "online": False, "releases": []}
    _ready(scene)
    found = cast(Any, scene.owner.client).get("/v1/me/host").json()
    assert (found["enabled"], found["online"]) == (True, True)
    assert [(item["wg_id"], item["org_id"], item["enabled"]) for item in found["releases"]] == [
        (scene.wg, scene.draft.id, True)
    ]
    scene.desk.hub.clock.advance(service.ONLINE.total_seconds() + 1)
    assert cast(Any, scene.owner.client).get("/v1/me/host").json()["online"] is False
    # the read log keeps the first read of a key and counts its repeats in their window
    assert scene.desk.world.rows("SELECT count(*) FROM hub.audit WHERE action = 'read.me.host'") == [(1,)]


def test_the_rows_stay(scene: Scene) -> None:
    """Rule E-66: nothing of the bridge is deleted; a switch and a release keep their rows."""
    _ready(scene)
    scene.switch(False)
    assert scene.release(False).status_code == 200
    rows = scene.desk.world.rows("SELECT enabled FROM hub.host_bridge UNION ALL SELECT enabled FROM hub.host_release")
    assert rows == [(False,), (False,)]
    assert timedelta(seconds=service.MAX_WAIT_SECONDS) > service.TAKE


def test_polls_of_two_agents_write_no_history_and_a_switch_keeps_one_row(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #998 at 4652180, defect 2: a poll marks the bridge seen with the polling agent; two agents of one
    owner polling in turn must not write a history row per look (the append-only history would grow without end),
    while a real switch is still kept."""
    monkeypatch.setattr(routes, "HOLD", 0.0)
    _ready(scene)
    scene.desk.fleet.execute("UPDATE hub.device SET features = array_append(features, 'log.agents_alongside')")
    second = own_agent(scene.desk.hub, scene.owner, [scene.draft], gen=2)
    count = "SELECT count(*) FROM hub.row_history WHERE table_name = 'host_bridge'"
    [(before,)] = scene.desk.world.rows(count)
    agents = [scene.bridge, cast(Any, second.actor.client)]
    for turn in range(20):
        response = agents[turn % 2].post("/v1/me/host/poll", json={})
        assert (response.status_code, response.json()) == (200, {"enabled": True, "request": None}), response.text
    assert scene.desk.world.rows("SELECT agent_id::text FROM hub.host_bridge") == [(second.actor.id,)]
    assert scene.desk.world.rows(count) == [(before,)]
    scene.switch(False)
    [(after,)] = scene.desk.world.rows(count)
    assert after == before + 1
    [(old,)] = scene.desk.world.rows(
        "SELECT old_values FROM hub.row_history WHERE table_name = 'host_bridge' ORDER BY changed_at DESC LIMIT 1"
    )
    assert old["enabled"] is True


def test_the_operation_must_have_run_on_an_own_device_of_the_tasks_organization(scene: Scene) -> None:
    """`OPERATION`'s `d.owner_org = o.org_id`: an own device of another organization (of the same owner) is no own
    device of the task's organization (decision 5)."""
    _ready(scene)
    other_org = scene.desk.world.private_org(scene.desk.world.user())
    foreign = scene.desk.fleet.org_device(other_org)
    # the operation's session runs on the own device of the other organization
    session = _session(scene.desk, scene.task, foreign.id)
    operation = scene.operation(session)
    found = scene.ask(operation, session=session, device=foreign)
    if found.status_code != 200:
        # the device route admits only a device of the session's organization: refused before the hub's own check
        assert found.status_code in (403, 404), found.text
    else:
        assert found.json() == {"outcome": "failed", "code": "rights_denied", "message": service.NOT_OWN_DEVICE}
    assert scene.requests() == []
    # the hub's own check on its own: the same operation, asked for by the service directly
    with (
        scene.desk.hub.pool.connection() as connection,
        connection.transaction(),
        pytest.raises(service.Refused) as refused,
    ):
        service.admit(
            connection,
            cast(Any, foreign.id),
            service.Request(cast(Any, operation), cast(Any, session), 1, 0),
            scene.desk.hub.clock(),
        )
    assert (refused.value.code, refused.value.message) == ("rights_denied", service.NOT_OWN_DEVICE)


def test_only_the_owners_agent_records_an_answer(scene: Scene) -> None:
    """`answer` reads the request with `owner = user`: an agent of another user never answers it (`404`)."""
    _ready(scene)
    operation = scene.operation()
    scene.answered(operation)
    scene.poll()
    stranger = scene.desk.world.user()
    stranger_org = scene.desk.world.private_org(stranger)
    foreign = own_agent(scene.desk.hub, stranger, [stranger_org])
    response = cast(Any, foreign.actor.client).post(
        "/v1/me/host/answer", json={"operation_id": operation, "attempt": 1, "reason": "denied"}
    )
    assert (response.status_code, response.json()) == (404, {"error": "not_found"}), response.text
    assert scene.requests() == [(operation, 1, "taken", None, False)]


@pytest.mark.parametrize("change", ["operation_failed", "session_ended", "task_closed"])
def test_the_bridge_never_takes_a_request_whose_operation_closed(scene: Scene, change: str) -> None:
    """Review 1 of #998, defect 2: the hub checks again at the poll that the operation is open, its session running and
    its task open; such a request ends `closed` (audited) and is never handed over."""
    _ready(scene)
    operation = scene.operation()
    assert scene.answered(operation) == {"outcome": "pending"}
    statements = {
        "operation_failed": ("UPDATE hub.operation SET state = 'failed' WHERE id = %s", operation),
        "session_ended": ("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE id = %s", scene.session),
        "task_closed": ("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", scene.task),
    }
    scene.desk.fleet.execute(*statements[change])
    assert scene.poll() == {"enabled": True, "request": None}
    assert scene.requests() == [(operation, 1, "failed", "closed", False)]
    *_rest, (result, kind, _target, detail) = scene.audits()
    assert (result, kind, detail["outcome"]) == ("failed", "user", "closed")
    assert service.REASONS["closed"] == ("rights_denied", service.NOT_OPEN)


def test_abandoned_requests_never_block_the_bridge_or_the_owners_limit(scene: Scene) -> None:
    """Review 1 of #998, defect 5: requests whose device never asks again end when their time ran out - not taken by
    `take_by` (`host_offline`), taken and not answered within `ANSWER` (`timeout`) - at the next poll and at the next
    admission, each audited, so they no longer count against the owner's limit."""
    _ready(scene)
    abandoned = [scene.operation() for _ in range(service.MAX_OPEN_OWNER)]
    for operation in abandoned:
        assert scene.answered(operation) == {"outcome": "pending"}
    taken = scene.poll()["request"]["operation_id"]
    scene.desk.hub.clock.advance(service.TAKE.total_seconds() + 1)
    # the next admission ends the three waiting ones; the taken one still counts, so there is room for three
    assert scene.answered(scene.operation()) == {"outcome": "pending"}
    outcomes = {row[0]: row[3] for row in scene.requests()}
    assert [outcomes[operation] for operation in abandoned if operation != taken] == ["host_offline"] * 3
    assert outcomes[taken] is None
    # the taken one ends `timeout` at a poll once `ANSWER` ran out (the fifth, not taken in time, `host_offline`)
    scene.desk.hub.clock.advance(service.ANSWER.total_seconds() - service.TAKE.total_seconds())
    assert scene.poll() == {"enabled": True, "request": None}
    assert {row[0]: row[3] for row in scene.requests()}[taken] == "timeout"
    ended = [detail["outcome"] for *_rest, detail in scene.audits() if detail["outcome"] in ("host_offline", "timeout")]
    assert sorted(ended) == ["host_offline"] * 4 + ["timeout"]
    # nothing is open any more: a new request is admitted and handed over
    fresh = scene.operation()
    assert scene.answered(fresh) == {"outcome": "pending"}
    assert scene.poll()["request"]["operation_id"] == fresh


def test_a_late_allowed_command_with_the_longest_timeout_still_answers(scene: Scene) -> None:
    """Review 1 of #998, defect 6: the owner allows at the end of the question (185 s) and the command runs its longest
    timeout (600 s); with the transport the answer arrives after 815 s and is still taken - `ANSWER` keeps a margin."""
    _ready(scene)
    operation = scene.operation()
    scene.answered(operation)
    scene.poll()
    scene.desk.hub.clock.advance(185 + 600 + 30)
    assert scene.answered(operation) == {"outcome": "pending"}
    assert scene.answer(operation, answer=scene.envelope(operation)).json() == {"recorded": True}
    assert scene.answered(operation)["outcome"] == "ok"
    assert service.ANSWER.total_seconds() >= 185 + 600 + 60


def test_another_device_never_asks_for_an_operation(scene: Scene) -> None:
    """Review 1 of #998, defect 8: an operation is asked for only by the device it ran on (`OPERATION`: the device
    binding); another device of the same organization and workgroup gets nothing and no request is stored."""
    _ready(scene)
    operation = scene.operation()
    other = scene.desk.fleet.org_device(scene.draft)
    # the session moved to the other device after the operation was registered on the first one: the other device
    # passes the route's session check, and only the operation's device binding refuses it
    scene.desk.fleet.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", other.id, scene.session)
    response = scene.ask(operation, device=other)
    assert (response.status_code, response.json()) == (404, {"error": "not_found"}), response.text
    assert scene.requests() == []
    scene.desk.fleet.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", scene.device.id, scene.session)
    assert scene.answered(operation) == {"outcome": "pending"}  # its own device still may


# -- the hub stores no content (owner decision of 2026-12-12) ----------------------------------------------------------


def test_a_request_without_sealed_parameters_is_refused(scene: Scene) -> None:
    """A runner older than the rule sends no parameters (or parameters of another kind): nothing is admitted."""
    _ready(scene)
    operation = scene.operation()
    assert scene.answered(operation, params=False) == {
        "outcome": "failed",
        "code": "upstream_error",
        "message": service.NO_PARAMS,
    }
    other = scene.operation()
    wrong = scene.envelope(other, kind="host.answer")
    assert scene.answered(other, params=wrong, checked=False)["message"] == service.NO_PARAMS
    assert scene.requests() == []
    assert [detail["outcome"] for *_rest, detail in scene.audits()] == ["upstream_error"] * 2


def test_an_older_bridge_gets_no_request_and_the_request_ends_outdated(scene: Scene) -> None:
    """A bridge before the rule polls without `relay` and would read the stored form of a command from the event: it
    never gets the request, which ends `outdated` without running."""
    _ready(scene)
    operation = scene.operation()
    assert scene.answered(operation) == {"outcome": "pending"}
    assert scene.poll(relay=False) == {"enabled": True, "request": None}
    assert scene.requests() == [(operation, 1, "failed", "outdated", False)]
    assert scene.answered(operation) == {
        "outcome": "failed",
        "code": "upstream_error",
        "message": service.REASONS["outdated"][1],
    }
    assert relay.RELAY.take_params((UUID(operation), 1)) is None  # dropped with the request


def test_a_restart_of_the_hub_loses_what_it_held_and_says_so(scene: Scene) -> None:
    """The hub holds parameters and answers in memory only: after a restart a waiting request ends `params_lost`
    (nothing ran), an answered one `answer_lost` (it ran)."""
    _ready(scene)
    waiting = scene.operation()
    assert scene.answered(waiting) == {"outcome": "pending"}
    relay.RELAY.drop((UUID(waiting), 1))  # what a restart does
    assert scene.poll() == {"enabled": True, "request": None}
    assert scene.answered(waiting)["message"] == service.REASONS["params_lost"][1]
    answered = scene.operation()
    assert scene.answered(answered) == {"outcome": "pending"}
    scene.poll()
    assert scene.answer(answered, answer=scene.envelope(answered)).json() == {"recorded": True}
    assert relay.RELAY.take_answer((UUID(answered), 1)) is not None  # a restart: the answer is gone
    assert scene.answered(answered) == {
        "outcome": "failed",
        "code": "upstream_error",
        "message": service.REASONS["answer_lost"][1],
    }
    assert [row[3] for row in scene.requests()] == ["params_lost", "ok"]


def test_a_poll_that_fails_before_its_commit_keeps_the_parameters(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The poll takes the parameters out of the hub's memory only once the request is marked taken and audited for
    good: a poll whose writes roll back leaves them, and the next poll hands the still waiting request over."""
    _ready(scene)
    operation = scene.operation()
    assert scene.answered(operation) == {"outcome": "pending"}
    original = service._audit

    def failing(*args: Any, **kwargs: Any) -> None:
        if kwargs.get("detail", {}).get("outcome") == "taken":
            raise RuntimeError("the transaction of the poll fails")
        original(*args, **kwargs)

    monkeypatch.setattr(service, "_audit", failing)
    # the hub answers a route that failed 503 (`agent_hub.http.pipeline`)
    assert scene.bridge.post("/v1/me/host/poll", json={"relay": True}).status_code == 503
    monkeypatch.setattr(service, "_audit", original)
    assert scene.requests() == [(operation, 1, "waiting", None, False)]  # rolled back
    taken = scene.poll()
    assert (taken["request"]["operation_id"], taken["request"]["params"]["header"]["ref"]) == (operation, operation)
    assert relay.RELAY.take_params((UUID(operation), 1)) is None  # taken once the poll committed
    assert scene.requests() == [(operation, 1, "taken", None, False)]


def test_handed_takes_nothing_without_a_request() -> None:
    held = relay.RELAY.held()
    service.handed({"enabled": True, "request": None})
    assert relay.RELAY.held() == held


def test_a_row_answered_before_the_change_still_delivers_its_stored_answer(scene: Scene) -> None:
    """E-66 keeps the `sealed` answer of a row written before the owner decision of 2026-12-12: a request answered
    before the deploy and asked after gets that answer instead of `answer_lost`; a new row never gets one."""
    _ready(scene)
    operation = scene.operation()
    assert scene.answered(operation) == {"outcome": "pending"}
    scene.poll()
    envelope = scene.envelope(operation)
    assert scene.answer(operation, answer=envelope).json() == {"recorded": True}
    assert scene.requests() == [(operation, 1, "answered", "ok", False)]  # written without content
    # the row as the hub before the change wrote it, and a deploy in between that emptied the hub's memory
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.host_request SET sealed = %s WHERE operation_id = %s",
            (Jsonb(envelope), operation),
        )
    relay.RELAY.drop((UUID(operation), 1))
    assert scene.answered(operation) == {"outcome": "ok", "answer": envelope}
    assert scene.requests() == [(operation, 1, "answered", "ok", True)]  # read only, nothing deleted


def test_no_row_of_the_hub_holds_the_parameters_or_the_answer(scene: Scene) -> None:
    """The sealed parameters and the sealed answer pass the hub without a trace in its tables."""
    _ready(scene)
    operation = scene.operation()
    params = scene.envelope(operation, kind="host.params", author=scene.device.id, salt="P" * 42 + "A")
    params["ct"] = b64(b"parameters-of-the-command")
    assert scene.answered(operation, params=params) == {"outcome": "pending"}
    assert scene.poll()["request"]["params"] == params
    answer = scene.envelope(operation, salt="Q" * 42 + "A")
    answer["ct"] = b64(b"answer-of-the-bridge-content")
    assert scene.answer(operation, answer=answer).json() == {"recorded": True}
    assert scene.answered(operation) == {"outcome": "ok", "answer": answer}
    dump = str(scene.desk.world.rows("SELECT to_jsonb(r)::text FROM hub.host_request r"))
    dump += str(scene.desk.world.rows("SELECT detail::text FROM hub.audit WHERE action = 'host.use'"))
    for text in (params["ct"], answer["ct"], "P" * 42, "Q" * 42):
        assert text not in dump


def test_the_relay_forgets_what_nobody_takes() -> None:
    held = relay.Relay()
    key, now = (UUID(uuid7()), 1), datetime(2026, 12, 12, tzinfo=UTC)
    held.put_params(key, {"ct": "a"}, now)
    held.put_answer(key, {"ct": "b"}, now)
    assert held.held() == 2
    other = (UUID(uuid7()), 1)
    held.put_params(other, {"ct": "c"}, now + relay.KEEP + timedelta(seconds=1))  # prunes the old ones
    assert held.held() == 1
    assert held.take_params(key) is None
    held.put_answer(other, {"ct": "d"}, now + relay.KEEP + timedelta(seconds=1))
    held.drop(other)
    assert (held.held(), held.take_params(other), held.take_answer(other)) == (0, None, None)
