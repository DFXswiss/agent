"""The two agent programs as the tests of the resume after a login drive them (ADR-079 section 4, ADR-2431): the
credential kind the owner stores, the combination a task is pinned to and the reason its session fails with for want of
that credential. Every test of the resume runs with `FIRST` and `SECOND`, so both programs are held to one behaviour."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import b64u_decode, canonical, format_time
from agent_hub.crypto.keys import Identity
from agent_hub.db.arrays import uuid_array
from agent_hub.device.features import AGENT_CODEX, OWN_RECORDS, PROGRAM_PERSONAL
from tests.platform.hub.conftest import admin_params
from tests.platform.hub.orgs.support import REGISTERED, new_id
from tests.platform.hub.tasks.support import Desk

WITHOUT_PIN = "model_access_unavailable"
PINNED = "combination_unavailable"


@dataclass(frozen=True)
class Case:
    """The stored kind that serves the task, the task's pin (None: not pinned) and the reason of its failure."""

    kind: str
    pin: tuple[str, str, str] | None = None

    @property
    def reason(self) -> str:
        return WITHOUT_PIN if self.pin is None else PINNED


FIRST = Case("anthropic_api_key")
FIRST_SUBSCRIPTION = Case("claude_subscription")
FIRST_PINNED = Case("claude_subscription", ("claude-code", "claude", "subscription"))
FIRST_PINNED_KEY = Case("anthropic_api_key", ("claude-code", "claude", "api_key"))
SECOND = Case("openai_subscription", ("codex-app-server", "openai", "subscription"))
SECOND_KEY = Case("openai_api_key", ("codex-app-server", "openai", "api_key"))
PROGRAMS = {"first program": FIRST, "second program": SECOND}
CASES = {
    **PROGRAMS,
    "first program, subscription": FIRST_SUBSCRIPTION,
    "first program, pinned": FIRST_PINNED,
    "first program, pinned key": FIRST_PINNED_KEY,
    "second program, key": SECOND_KEY,
}


def stored(desk: Desk, owner: str, kind: str, at: datetime) -> None:
    """A stored credential row of the owner (the record's content does not matter to the hub's continuation)."""
    desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, %s, %s, true)"
        " ON CONFLICT (owner_id, kind) WHERE is_primary DO UPDATE SET updated_at = EXCLUDED.updated_at",
        new_id(),
        owner,
        kind,
        b"ct",
        secrets.token_bytes(64),
        at,
        at,
    )


RELEASES = {
    "to nobody": None,
    "to another organization": "other",
    "to the task's organization": "own",
    "to the own sessions": "person",
}
"""To whom a further subscription of the owner is released (`further`); only the last two serve the owner's tasks."""
WALKS = {"first program": FIRST_SUBSCRIPTION, "first program, pinned": FIRST_PINNED, "second program": SECOND}


def walked(release: str | None) -> bool:
    """Whether the access decision gives a session of either program the owner's further subscription (`further`):
    released to the task's organization, whose devices open it, or used for the owner's own sessions."""
    return release in ("own", "person")


def further(desk: Desk, case: Case, owner: str, at: datetime, release: str | None, *, forged: bool = False) -> str:
    """A further subscription of the owner of the case's program (never the owner's own access) and its release
    (`RELEASES`), sealed under the owner's `CK` epoch 1 and signed by the owner, so the hub's verdict verifies it
    (`agent_hub.subscriptions.verdict`); `forged`: signed by a stranger instead. Every device opens a
    person's released one of the second program and those of the own sessions too."""
    record = new_id()
    for feature in (PROGRAM_PERSONAL, OWN_RECORDS):
        desk.execute(
            "UPDATE hub.device SET features = array_append(features, %s) WHERE NOT %s = ANY(features)", feature, feature
        )
    desk.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
        " ON CONFLICT DO NOTHING",
        owner,
        at,
    )
    fields = credential_format.new_header(
        id=record, owner=owner, kind=case.kind, version=1, epoch=1, author=owner, ts=format_time(at)
    )
    signer = Identity.generate() if forged else REGISTERED[owner]
    sealed = credential_format.seal_credential(secrets.token_bytes(32), fields, b"{}", signer.sig)
    desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary) VALUES (%s, %s, %s, 1, 1, %s, %s, %s, %s, %s, false)",
        record,
        owner,
        case.kind,
        canonical(sealed["header"]).decode("ascii"),
        b64u_decode(str(sealed["ct"])),
        b64u_decode(str(sealed["sig"])),
        at,
        at,
    )
    if release is not None:
        desk.execute(
            "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
            " VALUES (%s, %s, false, %s, %s)",
            record,
            owner,
            Jsonb([{"own": desk.org, "person": owner}.get(release) or new_id()]),
            at,
        )
    return record


def unpinned(desk: Desk, *tasks: str) -> None:
    """The tasks as ones from before the switch `multi_agent`: the hub pins every new task while it is on. The hub's own
    role never removes a pin, so the test server's superuser does."""
    with desk.hub.pool.connection() as connection:
        name = connection.info.dbname
    with psycopg.connect(**{**admin_params(), "dbname": name}, autocommit=True) as admin:
        admin.execute("DELETE FROM hub.task_combination WHERE task_id = ANY(%s::uuid[])", (list(tasks),))


def started(desk: Desk, case: Case) -> tuple[str, str]:
    """A task of the case and its main session; for a pinned one both devices run every program."""
    if case.pin is None:
        found = desk.started()
        unpinned(desk, found[0])
        return found
    desk.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE NOT %s = ANY(features)",
        AGENT_CODEX,
        AGENT_CODEX,
    )
    writer, task = desk.scene.writer, new_id()
    program, family, kind = case.pin
    body: dict[str, Any] = {
        "task_id": task,
        "wg_id": desk.wg,
        "events": desk.task_events(writer, task),
        "agent_program": program,
        "provider_family": family,
        "access_kind": kind,
    }
    response = writer.browser.post("/v1/tasks", json=body)
    assert response.status_code == 200, response.text
    return task, response.json()["session"]["session_id"]


def lacking(desk: Desk, case: Case, *sessions: str, detail: str = "credential") -> None:
    """The access decision of the sessions names what a pinned task is missing (`hub.session_access.cause`)."""
    if case.pin is None:
        return
    desk.execute(
        "INSERT INTO hub.session_access AS a (session_id, seq, cause, applied, decided_at)"
        " SELECT id, 1, jsonb_build_object('trigger', 'start', 'reason', %s::text, 'detail', %s::text), false, %s"
        " FROM unnest(%s::uuid[]) k(id) ON CONFLICT (session_id) DO UPDATE SET cause = EXCLUDED.cause",
        case.reason,
        detail,
        desk.hub.clock(),
        uuid_array(list(sessions)),
    )


def fail_again(desk: Desk, case: Case, task: str, session: str) -> None:
    """The task's newest main session failed for want of its access once more, written as data."""
    ended = "UPDATE hub.{} SET state = 'failed', state_reason = %s WHERE id = %s"
    desk.execute(ended.format("session"), case.reason, session)
    desk.execute(ended.format("task"), case.reason, task)
    lacking(desk, case, session)
