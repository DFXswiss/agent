"""Test support of the start tree suites (U-HUB-starts, ADR-715): rows written directly for the read suites - tasks
with sessions on several levels, the `task.meta` that names a task's creator, agent accounts bound to an orchestrator
session - and the calls of the routes, on top of the situation helper of the attention suites."""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta
from typing import Any

import httpx

from agent_hub.crypto.encoding import b64u_encode
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.orgs.support import Actor, new_id

OPUS, FABLE = "claude-opus-5-5", "claude-fable-5-2"
REFUSED_LIMITS = ("", "0", "201", "-1", "1.5", "010", "9" * 4400)
"""Texts of `limit` both lists refuse at `/limit`; the last is beyond the 4300 digits Python's `int()` converts."""


def refused_cursors(place: dict[str, Any]) -> list[str]:
    """Texts of `before` that no list wrote, each refused at `/before`: an empty one, nested brackets (closed and
    open), and `place`, the fields of the list's cursor, with a time of more than a hundred digits (one within the
    longest cursor, one beyond it)."""
    texts = ["[" * 90 + "]" * 90, "[" * 180]
    for digits in (120, 500):
        texts.append(json.dumps({**place, "at": 0}, separators=(",", ":")).replace('"at":0', '"at":' + "9" * digits))
    return ["", *(b64u_encode(text.encode()) for text in texts)]


def session(
    situation: Situation,
    task: str,
    *,
    parent: str | None = None,
    model: str | None = OPUS,
    at: datetime | None = None,
    wg: str | None = None,
) -> str:
    """A session of `task` (a child of `parent`, else a main session) with `model`, started at `at`."""
    target = wg or situation.desk.wg
    depth = 0
    if parent is not None:
        depth = int(situation.desk.rows("SELECT depth FROM hub.session WHERE id = %s", parent)[0][0]) + 1
    created = new_id()
    situation.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " model_id, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'working', %s, %s)",
        created,
        task,
        situation.desk.org,
        target,
        situation.scene.writer.id,
        situation.scene.device.id,
        parent,
        depth,
        model,
        at or situation.hub.clock(),
    )
    return created


def task(
    situation: Situation,
    *,
    wg: str | None = None,
    state: str = "working",
    at: datetime | None = None,
    closed: datetime | None = None,
) -> str:
    """A task without sessions (its activity and creation at `at`; a closed one closed at `closed`, default `at`)."""
    target = wg or situation.desk.wg
    now = at or situation.hub.clock()
    created = new_id()
    situation.desk.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        created,
        situation.desk.org,
        target,
        situation.scene.writer.id,
        state,
        now,
        now,
        now,
        (closed or now) if state == "closed" else None,
    )
    return created


def meta(situation: Situation, task_id: str, author: str, *, kind: str = "user", scope: str | None = None) -> None:
    """A `task.meta` event of the task written by `author` (`author_kind` `kind`), the newest of its scope (the task's
    workgroup, or the workgroup `scope`)."""
    wg = scope or situation.desk.rows("SELECT wg_id::text FROM hub.task WHERE id = %s", task_id)[0][0]
    seq = int(
        situation.desk.rows("SELECT coalesce(max(scope_seq), 0) + 1 FROM hub.event WHERE scope_id = %s", wg)[0][0]
    )
    now = situation.hub.clock()
    situation.desk.execute(
        "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, author_id, author_kind, kind,"
        " ref, epoch, ts, lh, header_text, ct, sig, size, received_at) VALUES (%s, %s, %s, 'wg', %s, %s, %s, %s, %s,"
        " 'task.meta', '', 1, %s, 0, '{}', '\\x00'::bytea, %s, 1, %s)",
        wg,
        seq,
        new_id(),
        situation.desk.org,
        wg,
        task_id,
        author,
        kind,
        now,
        bytes(64),
        now,
    )


def captured(situation: Situation, task_id: str, asking: str) -> None:
    """Marks `task_id` as captured by the `person.request` of the session `asking` (`task.request_operation_id`)."""
    operation = new_id()
    situation.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, 'person.request', 'succeeded', %s"
        " FROM hub.session WHERE id = %s",
        operation,
        situation.hub.clock(),
        asking,
    )
    situation.desk.execute("UPDATE hub.task SET request_operation_id = %s WHERE id = %s", operation, task_id)


def agent(situation: Situation, user: str, bound: str | None = None) -> str:
    """An active agent account of `user`, bound as main orchestrator to the session `bound` (none without)."""
    created = new_id()
    now = situation.hub.clock()
    situation.desk.execute(
        "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, bundle_ct, label_ct, claim_hash, created_at,"
        " expires_at, confirmed_at, claimed_at, session_id, device_id, device_sig) VALUES (%s, %s, %s, %s, 'active',"
        " %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        created,
        user,
        secrets.token_bytes(32),
        secrets.token_bytes(32),
        secrets.token_bytes(140),
        secrets.token_bytes(80),
        secrets.token_bytes(32),
        now - timedelta(seconds=1),
        now + timedelta(minutes=10),
        now,
        now,
        bound,
        None if bound is None else situation.scene.device.id,
        None if bound is None else secrets.token_bytes(64),
    )
    return created


def starts(
    actor: Actor, org: str, params: dict[str, str] | None = None, *, extensions: dict[str, Any] | None = None
) -> httpx.Response:
    return actor.browser.get(f"/v1/orgs/{org}/session-starts", params=params or {}, extensions=extensions or {})


def tree(situation: Situation, actor: Actor, **params: str) -> dict[str, Any]:
    """The answer of the start tree read (checked against its contract by the test client)."""
    response = starts(actor, situation.desk.org, params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def pin(actor: Actor, task_id: str) -> httpx.Response:
    return actor.browser.put(f"/v1/tasks/{task_id}/pin", json={})


def unpin(actor: Actor, task_id: str) -> httpx.Response:
    return actor.browser.delete(f"/v1/tasks/{task_id}/pin")
