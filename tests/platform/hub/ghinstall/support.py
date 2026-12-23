"""What the tests of the mirror's installations share (ADR-2032 S5a): the hooks of both kinds, the deliveries of an
App's installations in GitHub's documented shape (webhook-facts.md table G), stored as the webhook route stores them,
the walk run to its end and the rows it wrote. The accounts, repositories and IDs are invented."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.ghinstall import walk
from agent_hub.webhooks import deliveries, store

Connection = psycopg.Connection[Any]
APP_ID = 9001
OTHER_APP_ID = 9002
INSTALLATION = 4242
ACCOUNT_ID = 70
ACCOUNT = "invented-org"
APP_HOOK = UUID("01a2a000-0000-7000-8000-0000000000c1")
"""The webhook of the App `APP_ID`."""
OTHER_APP_HOOK = UUID("01a2a000-0000-7000-8000-0000000000c2")
"""The webhook of another App, `OTHER_APP_ID`."""
OWNER_HOOK = UUID("01a2a000-0000-7000-8000-0000000000c3")
"""The organization's own webhook (kind `owner`)."""
CREATOR = UUID("01a2a000-0000-7000-8000-0000000000c9")


def hooks(connection: Connection, now: datetime) -> None:
    """The three hooks as an operator creates them (`hub.github_hook`)."""
    for hook_id, kind, app_id in (
        (APP_HOOK, "app", APP_ID),
        (OTHER_APP_HOOK, "app", OTHER_APP_ID),
        (OWNER_HOOK, "owner", None),
    ):
        connection.execute(
            "INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by, kind, app_id)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (hook_id, ACCOUNT, bytes(32), now, CREATOR, kind, app_id),
        )


def repo(number: int, owner: str = ACCOUNT) -> dict[str, Any]:
    """A repository entry as an installation's payload lists it."""
    return {
        "id": 500 + number,
        "node_id": f"R_{number}",
        "name": f"repo-{number}",
        "full_name": f"{owner}/Repo-{number}",
        "private": True,
    }


def installation_object(
    *, updated_at: str | int = "2026-11-21T10:00:00Z", selection: str = "selected", app_id: int = APP_ID, **change: Any
) -> dict[str, Any]:
    """GitHub's installation object (`installation.*`)."""
    found: dict[str, Any] = {
        "id": INSTALLATION,
        "account": {"login": "Invented-Org", "id": ACCOUNT_ID, "type": "Organization"},
        "app_id": app_id,
        "target_id": ACCOUNT_ID,
        "target_type": "Organization",
        "repository_selection": selection,
        "permissions": {"metadata": "read", "pull_requests": "write", "checks": "read"},
        "events": ["pull_request", "push", "check_run"],
        "created_at": "2026-11-01T10:00:00Z",
        "updated_at": updated_at,
        "suspended_at": None,
    }
    return {**found, **change}


def installation(action: str, repositories: Sequence[dict[str, Any]] | None = None, **change: Any) -> dict[str, Any]:
    """An `installation` payload; `repositories` None leaves the list out."""
    payload: dict[str, Any] = {
        "action": action,
        "installation": installation_object(**change),
        "sender": {"login": "admin-one", "id": 11, "type": "User"},
    }
    if repositories is not None:
        payload["repositories"] = list(repositories)
    return payload


def installation_repositories(
    action: str,
    added: Sequence[dict[str, Any]] = (),
    removed: Sequence[dict[str, Any]] = (),
    *,
    selection: str = "selected",
    **change: Any,
) -> dict[str, Any]:
    """An `installation_repositories` payload."""
    return {
        "action": action,
        "installation": installation_object(selection=selection, **change),
        "repository_selection": selection,
        "repositories_added": list(added),
        "repositories_removed": list(removed),
        "requester": None,
        "sender": {"login": "admin-one", "id": 11, "type": "User"},
    }


def installation_target(login: str) -> dict[str, Any]:
    """An `installation_target` `renamed` payload: the account's new login."""
    return {
        "action": "renamed",
        "account": {"login": login, "id": ACCOUNT_ID, "type": "Organization"},
        "changes": {"login": {"from": ACCOUNT}},
        "installation": {"id": INSTALLATION, "node_id": "MDIzOkludGVncmF0aW9u"},
        "target_type": "Organization",
        "sender": {"login": "admin-one", "id": 11, "type": "User"},
    }


def repository(action: str, number: int, *, owner: str = ACCOUNT, installed: bool = True) -> dict[str, Any]:
    """A `repository` payload, through an App's webhook (`installed`) with the installation it was sent for."""
    entry = repo(number, owner)
    payload: dict[str, Any] = {
        "action": action,
        "repository": {
            **entry,
            "owner": {"login": owner, "id": ACCOUNT_ID, "type": "Organization"},
            "updated_at": "2026-11-21T10:00:00Z",
        },
        "sender": {"login": "admin-one", "id": 11, "type": "User"},
    }
    if installed:
        payload["installation"] = {"id": INSTALLATION, "node_id": "MDIzOkludGVncmF0aW9u"}
    return payload


def stored(connection: Connection, event: str, payload: Mapping[str, Any] | bytes, now: datetime, hook: UUID) -> int:
    """Store a delivery as the webhook route does (`agent_hub.webhooks.store.store_raw`); its `seq`."""
    if isinstance(payload, bytes):
        body, action, owner, repository_name = payload, None, None, None
    else:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        action = deliveries.action_of(payload)
        owner, repository_name = deliveries.owner_of(payload), deliveries.repo_of(payload)
    raw = store.Raw(
        str(uuid.uuid4()),
        hook,
        event,
        action,
        owner,
        repository_name,
        {"x-github-event": event},
        body,
        store.body_digest(body),
    )
    seq = store.store_raw(connection, raw, now)
    assert seq is not None
    return seq


def walk_all(connection: Connection, now: datetime) -> list[walk.Step]:
    """Walk every stored delivery of the installations' events in the caller's transaction, one step each."""
    steps: list[walk.Step] = []
    while (step := walk.walk_one(connection, now)) is not None:
        assert step is not walk.BUSY
        steps.append(step)
    return steps


def deliver(connection: Connection, sent: Sequence[tuple[str, Any]], now: datetime, hook: UUID = APP_HOOK) -> list[str]:
    """Store each `(event, payload)` through `hook` and walk them; the outcomes."""
    with connection.transaction():
        for event, payload in sent:
            stored(connection, event, payload, now, hook)
        return [step.outcome for step in walk_all(connection, now)]


def installation_row(connection: Connection, installation_id: int = INSTALLATION) -> dict[str, Any] | None:
    """The installation's row by its column names, without `written_at`."""
    with connection.cursor(row_factory=psycopg.rows.dict_row) as cursor:
        found = cursor.execute("SELECT * FROM hub.gh_installation WHERE id = %s", (installation_id,)).fetchone()
    if found is None:
        return None
    found.pop("written_at")
    return dict(found)


def held(connection: Connection, installation_id: int = INSTALLATION) -> dict[int, str]:
    """The repositories the mirror holds for the installation now."""
    rows = connection.execute(
        "SELECT repository_id, full_name FROM hub.gh_installation_repo WHERE installation_id = %s AND NOT removed",
        (installation_id,),
    ).fetchall()
    return {int(row[0]): str(row[1]) for row in rows}


def owners(connection: Connection) -> list[tuple[int, str, str]]:
    return [tuple(row) for row in connection.execute("SELECT id, login, kind FROM hub.gh_owner ORDER BY id")]
