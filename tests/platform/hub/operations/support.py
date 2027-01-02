"""Test support of the operations suites (U-HUB-operations): registrations signed by the device's own key.

`Ops` wraps the outbox helper (`tests/platform/hub/outbox/support.py`: the tasks desk with an org, the users `writer`
(task owner, write access), `reader`, `stranger`, the org devices `device` and `other_device` assigned to `wg`, both
online and bound to the org). `request` builds a contract-shaped registration with a real `operation.params` event
sealed by the device; `register` posts it (the test client validates request and response against the contracts).
"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import Any
from unittest import mock
from uuid import UUID

import httpx

from agent_hub.attention import store as attention_store
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.operations import register
from agent_hub.operations.placement import CHILD_MIB
from agent_hub.scheduler import diskroom, sessionvms
from agent_hub.sessions.effects import Effects
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import Outbox, item

CHILD_NEED = diskroom.footprint_mib(CHILD_MIB)
"""The RAM of one child: its session VM and that VM's host share (ADR-5880 section 4)."""
CHILD_ROOM = 6
"""The children a requesting device of these suites has room for unless the test says otherwise (`Ops.child_room`)."""
FULL = {"memory_free_mib": 1024, "memory_measured_free_mib": 1024}
"""A device's capacity without room for a child: its capacity warning on (the scenes of the fixture `placed`)."""
NOT_CONTRACT = {"contract": False}
NO_IDENTITY = {"github_identity": None, "triggered_by": None}
"""The identity fields of an `operation.*` audit detail of a registration without them (ADR-078 section 6)."""
LABEL_TYPES = frozenset({"github.create_issue", "github.update_issue", "github.update_pull_request", "web.request"})
NO_CI = {"requested": False, "present": None, "review1": None, "person": False}
"""`label_ci` of a registration whose labels leave out `ci` and name no person (ADR-983, ADR-1517 section 8)."""
LABELS_UNTOUCHED = object()
"""`request(label_ci=...)` or `request(review_once=...)` not given: the facts a current runner names (`NO_CI` for a type
that sets labels, `NO_REVIEW` for a type that can write a review comment)."""
MERGE_TARGET = {
    "repo": "DFXswiss/agent",
    "number": 1893,
    "head_sha": "a" * 40,
    "pull": {"epoch": 1, "tag": b64u_encode(hashlib.sha256(b"pull-1893").digest())},
}
"""`merge_target` a current runner names for a `github.merge` (ADR-1905): a pull request the hub of a test keeps no
row of unless the test inserts one."""
REVIEW_TYPES = frozenset({"github.comment", "web.request"})
NO_REVIEW = {
    "review": False,
    "run": None,
    "head": None,
    "defects": None,
    "blocks_merge": None,
    "posted": None,
    "pull": None,
}
"""`review_once` of a registration of a comment that is no review record (ADR-1145)."""


def tag(name: str) -> str:
    """A dedupe tag (b64u of 32 bytes) derived from a name."""
    return b64u_encode(hashlib.sha256(name.encode()).digest())


class Ops:
    """Registrations and operation steps of the scene's devices (module docstring)."""

    def __init__(self, outbox: Outbox, fleet: Fleet) -> None:
        self.outbox = outbox
        self.fleet = fleet

    @property
    def desk(self) -> Any:
        return self.outbox.desk

    @property
    def scene(self) -> Any:
        return self.outbox.scene

    @property
    def hub(self) -> Any:
        return self.outbox.hub

    @property
    def device(self) -> Actor:
        return self.outbox.device

    def session(self, device: Actor | None = None) -> tuple[str, str]:
        """A task of `writer` and its `working` main session on the device."""
        return self.outbox.session(device)

    def unawaited(self) -> None:
        """The sessions placed so far wait longer for their VM than others wait to join it (`sessionvms.AWAIT`,
        ADR-3028): the next one asks for a VM of its own, while theirs stay booked."""
        self.desk.execute(
            "UPDATE hub.session SET placed_at = %s WHERE vm_id IS NULL AND device_id IS NOT NULL",
            self.hub.clock() - sessionvms.AWAIT - timedelta(seconds=1),
        )

    def occupy(self, device: Actor, count: int) -> None:
        """`count` working main sessions of other tasks on the device (ADR-1452): it counts that much more occupied, so
        a child stays with a parent on a less occupied device as the scene intends."""
        for _ in range(count):
            self.desk.execute(
                "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, 0, 'working', %s)",
                new_id(),
                new_id(),
                self.desk.org,
                self.desk.wg,
                self.desk.scene.writer.id,
                device.id,
                self.desk.hub.clock(),
            )

    def request(
        self,
        session: str,
        op_type: str = "github.comment",
        /,
        *,
        dedupe: str | None = None,
        epoch: int = 1,
        local_check: str = "passed",
        error_code: str | None = None,
        operation: str | None = None,
        device: Actor | None = None,
        label_ci: Json | object | None = LABELS_UNTOUCHED,
        review_once: Json | object | None = LABELS_UNTOUCHED,
        merge_release: Json | object | None = LABELS_UNTOUCHED,
        merge_target: Json | object | None = LABELS_UNTOUCHED,
        ready_target: Json | object | None = LABELS_UNTOUCHED,
        pull_page: Json | None = None,
        mirror_target: str | None = None,
        rerun_target: Json | None = None,
        **header: Any,
    ) -> Json:
        task, wg = self.scene.sessions[session]
        operation_id = operation or new_id()
        fields = {"task": task, "session": session, "ref": operation_id, **header}
        event = self.scene.wg_event(device or self.device, "operation.params", epoch=epoch, **fields)
        body: Json = {
            "operation_id": operation_id,
            "session_id": session,
            "task_id": task,
            "wg_id": wg,
            "type": op_type,
            "requested_at": format_time(self.hub.clock() - timedelta(milliseconds=50)),
            "local_check": local_check,
            "dedupe": None if dedupe is None else {"epoch": epoch, "tag": tag(dedupe)},
            "params_event": event,
        }
        if error_code is not None:
            body["error_code"] = error_code
        if label_ci is LABELS_UNTOUCHED:
            # a current runner names the facts of the label `ci` for every type that sets labels (ADR-983)
            label_ci = dict(NO_CI) if op_type in LABEL_TYPES and local_check == "passed" else None
        if label_ci is not None:
            body["label_ci"] = label_ci
        if review_once is LABELS_UNTOUCHED:
            # a current runner names the facts of the review comments for every type that can write one (ADR-1145)
            review_once = dict(NO_REVIEW) if op_type in REVIEW_TYPES and local_check == "passed" else None
        if review_once is not None:
            body["review_once"] = review_once
        if merge_release is LABELS_UNTOUCHED:
            # a current runner names the release facts of every `github.merge` (ADR-695 addendum of 2026-12-14)
            no_release = {"base_release": False, "head_release": False}
            merge_release = no_release if op_type == "github.merge" and local_check == "passed" else None
        if merge_release is not None:
            body["merge_release"] = merge_release
        if merge_target is LABELS_UNTOUCHED:
            # a current runner names the pull request and head of every `github.merge` (ADR-1905)
            merge_target = dict(MERGE_TARGET) if op_type == "github.merge" and local_check == "passed" else None
        if merge_target is not None:
            body["merge_target"] = merge_target
        if ready_target is LABELS_UNTOUCHED:
            # a current runner names the target of a Ready of every update of a pull request (WP-29b of ADR-1932)
            wanted = op_type == "github.update_pull_request" and local_check == "passed"
            ready_target = {"wanted": False} if wanted else None
        if ready_target is not None:
            body["ready_target"] = ready_target
        # PR-2279, ADR-2032 S9 and ADR-3800: only where a test names them
        named = {"pull_page": pull_page, "mirror_target": mirror_target, "rerun_target": rerun_target}
        return body | {key: value for key, value in named.items() if value is not None}

    def register(self, body: Json, device: Actor | None = None, **options: Any) -> httpx.Response:
        if body.get("type") == "subagent.request":
            self.child_room(device or self.device)
        return self.fleet.client(device or self.device).post("/v1/device/operations", json=body, **options)

    def child_room(self, device: Actor) -> None:
        """The requesting device reports the free RAM of `CHILD_ROOM` children - only while the scene never stated its
        RAM (`memory_free_mib`): every runner at or above the minimum runner version reports it, and without it the hub
        finds no room for a child anywhere and names no device (rule E-92, `agent_hub.operations.placement.Waits`). A
        test that sets the device's capacity itself keeps it. The scene's other device keeps its default (no room), so
        the order, not the parent's location, puts such a child on the requesting device."""
        self.desk.execute(
            "UPDATE hub.device SET capacity = capacity || jsonb_build_object('memory_free_mib', %s::int)"
            " WHERE id = %s AND NOT (capacity ? 'memory_free_mib')",
            CHILD_ROOM * CHILD_NEED,
            device.id,
        )

    def decide(self, session: str, op_type: str = "github.comment", **options: Any) -> tuple[str, Json]:
        """Register an operation that must be answered 200; its ID and the answer."""
        body = self.request(session, op_type, **options)
        response = self.register(body)
        assert response.status_code == 200, response.text
        return str(body["operation_id"]), dict(response.json())

    def asked(self, session: str, op_type: str = "human.question") -> str:
        """A question of the session as a hub before ADR-2911 accepted it (check H4a refuses every new one): such rows
        exist, are shown and can be answered."""
        with mock.patch.object(register, "HUMAN_TYPES", frozenset()):
            operation, answer = self.decide(session, op_type)
        assert answer == {"state": "accepted"}
        return operation

    # --- rows ---

    def operation(self, operation: str) -> tuple[Any, ...]:
        rows = self.desk.rows(
            "SELECT state, error_code, duplicate_of::text, dedupe_epoch, dedupe_tag FROM hub.operation WHERE id = %s",
            operation,
        )
        return tuple(rows[0])

    def state(self, operation: str) -> str:
        return str(self.operation(operation)[0])

    def transitions(self, operation: str) -> list[tuple[Any, ...]]:
        return [
            tuple(row)
            for row in self.desk.rows(
                "SELECT seq, state, error_code, by_id::text FROM hub.operation_transition WHERE operation_id = %s"
                " ORDER BY seq",
                operation,
            )
        ]

    def slot_holder(self, name: str, epoch: int = 1) -> str | None:
        rows = self.desk.rows(
            "SELECT operation_id::text FROM hub.dedupe_slot WHERE wg_id = %s AND epoch = %s AND tag = %s",
            self.desk.wg,
            epoch,
            tag(name),
        )
        return str(rows[0][0]) if rows else None

    def audit(self, operation: str) -> list[tuple[Any, ...]]:
        return [
            tuple(row)
            for row in self.desk.rows(
                "SELECT action, result, actor_kind, actor_id::text, detail FROM hub.audit"
                " WHERE target_kind = 'operation' AND target_id = %s ORDER BY seq",
                operation,
            )
        ]

    # --- runner steps through the outbox ---

    def finish(self, operation: str, state: str = "succeeded", **extra: Any) -> str | None:
        """Report `executing` and a final state through the outbox (with an `operation.result` event); the result
        event ID for `succeeded`/`failed`."""
        seq = self.outbox.position() + 1
        items: list[Json] = [item(seq, "operation_transition", self._step(operation, "executing"))]
        result_id = None
        if state in ("succeeded", "failed"):
            event = self.scene.wg_event(self.device, "operation.result", ref=operation)
            result_id = str(event["header"]["id"])
            items.append(self.outbox.event(seq + 1, event))
            extra = {"result_event_id": result_id, **extra}
            if state == "failed":
                extra = {"error_code": "upstream_error", "retryable": True, **extra}
        else:
            extra = {"error_code": "timeout", **extra}
        items.append(item(seq + len(items), "operation_transition", self._step(operation, state, **extra)))
        statuses = self.outbox.statuses(*items)
        assert all(status == "ok" for _seq, status, _error in statuses), statuses
        return result_id

    def step(self, operation: str, state: str, **extra: Any) -> list[tuple[int, str, str | None]]:
        """One `operation_transition` item; the push's statuses."""
        seq = self.outbox.position() + 1
        return self.outbox.statuses(item(seq, "operation_transition", self._step(operation, state, **extra)))

    def _step(self, operation: str, state: str, **extra: Any) -> Json:
        return {"operation_id": operation, "state": state, "at": self.outbox.now(-0.01), **extra}


def open_step(ops: Ops, session: str, person: str, *, urgency: str = "normal") -> str:
    """The task of an open step `session` recorded for `person` with `person.request` before the hub refused that
    (ADR-2911 as amended by #3282), as the hub kept it: captured for the owner of the asking task, waiting for the
    person, who is told."""
    operation, _answer = ops.decide(session, "github.comment")
    ops.desk.execute("UPDATE hub.operation SET type = 'person.request' WHERE id = %s", operation)
    task, now = new_id(), ops.hub.clock()
    ops.desk.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, assignee_id, state, status, urgency, handling, created_at,"
        " state_at, last_activity_at, request_operation_id) SELECT %s, org_id, wg_id, owner_id, %s, 'idle', 'todo', %s,"
        " 'todo', %s, %s, %s, %s FROM hub.task WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)",
        task,
        person,
        urgency,
        now,
        now,
        now,
        operation,
        session,
    )
    ops.desk.execute(
        "INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id)"
        " SELECT id, 1, 'idle', NULL, created_at, owner_id FROM hub.task WHERE id = %s",
        task,
    )
    effects = Effects()
    with ops.hub.pool.connection() as connection, connection.transaction():
        attention_store.refresh(connection, UUID(task), now, effects)
    effects.flush()
    return task
