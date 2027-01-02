"""Notification of the user for account-changing actions of an agent (11-agent-access.md section 8, ADR-056 §5).

Under the owner's decision an agent may do everything its user may; a stolen agent key would be a full account access.
So that such a key cannot change the account unnoticed, every account-changing action taken by an agent writes an in-app
notification of the kind `agent.account_change` for the user (`org_id` NULL: it belongs to the account). `ref` =
`<action>:<acting agent ID>:<target>` (`ACTIONS`; the target names what changed: the paired or revoked agent, the
removed passkey, the organization, the credential kind, the bundle slot's passkey, the device of a request; empty where
there is none). Nothing is written for the actions of a browser session, except `recovery_finished` (`recovery_notice`):
an anonymous recovery that added a passkey (target), with an empty agent field - a stolen recovery code is as dangerous
as a stolen agent key -, `agent_paired_remote` (`remote_notice`): the browser session confirmed a pairing from another
computer (target: the new agent; ADR-067 section 4.4), and `passkey_added` (`passkey_notice`): a signed-in session added
a further passkey (target), with an empty agent field - a further passkey signs in on its own, so the user learns of it
outside the passkey list. `agent_act` tells of an act the agent took on its own proof in place of a passkey
(`agent_hub.agents.proof`, ADR-4880; target: `<act>:<target>`), and `github_request` of a request that may change
something on GitHub, which an agent with full access sends through the user's own account
(`agent_hub.githubrequests.store`, ADR-5867; target: the device request).

The rows are published after the commit by `agent_hub.notifications.rules.publish_rows` as the stream frame
`notification`; only streams opened with `account=1` receive them, and `GET /v1/notifications` lists them only with
`account=1`, so a web client of before KOR-24 never sees them (decisions KOR-24).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import ACTING_AGENT
from agent_hub.db.arrays import uuid_array
from agent_hub.notifications.rules import COLUMNS, Notification, new_id, row
from agent_hub.notifications.view import ACCOUNT_ACTIONS, ACCOUNT_TARGET_RE

KIND = "agent.account_change"
ACTIONS = ACCOUNT_ACTIONS
"""The account-changing actions (one list with the hub's split of the reference, `agent_hub.notifications.view`)."""
_TARGET_RE = ACCOUNT_TARGET_RE


def _insert(
    connection: psycopg.Connection[Any], user: UUID, action: str, now: datetime, *, agent: UUID | None, target: str
) -> list[Notification]:
    return _insert_many(connection, user, action, now, agent=agent, targets=[target])


def _insert_many(
    connection: psycopg.Connection[Any],
    user: UUID,
    action: str,
    now: datetime,
    *,
    agent: UUID | None,
    targets: Sequence[str],
) -> list[Notification]:
    """One row per target, in their order, in one statement however many they are (ADR-1191); none without a target."""
    if action not in ACTIONS or any(_TARGET_RE.fullmatch(target) is None for target in targets):
        raise ValueError("unknown account change")
    if not targets:
        return []
    acting = "" if agent is None else agent
    found = connection.execute(
        "INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, task_id, ref, created_at)"
        " SELECT k.id, %s, %s, NULL, NULL, NULL, k.ref, %s FROM unnest(%s::uuid[], %b::text[]) WITH ORDINALITY"
        f" AS k(id, ref, n) ORDER BY k.n RETURNING {COLUMNS}",
        (
            user,
            KIND,
            now,
            uuid_array(new_id(now) for _ in targets),
            [f"{action}:{acting}:{target}" for target in targets],
        ),
    ).fetchall()
    return [row(item) for item in found]


def account_change(
    connection: psycopg.Connection[Any],
    user: UUID,
    action: str,
    now: datetime,
    *,
    target: object = "",
    agent_id: UUID | None = None,
) -> list[Notification]:
    """The notification row of `action` on `target` when an agent (`agent_id`, else the agent of the current
    request) takes it; nothing for a browser session."""
    agent = agent_id or ACTING_AGENT.get()
    if agent is None:
        return []
    return _insert(connection, user, action, now, agent=agent, target=str(target))


def account_changes(
    connection: psycopg.Connection[Any], user: UUID, action: str, now: datetime, *, targets: Iterable[object]
) -> list[Notification]:
    """`account_change` of `action` on each of the targets by the agent of the current request."""
    agent = ACTING_AGENT.get()
    if agent is None:
        return []
    return _insert_many(connection, user, action, now, agent=agent, targets=[str(target) for target in targets])


def agent_act(  # noqa: PLR0917 - the parts of one notification
    connection: psycopg.Connection[Any], user: UUID, agent: UUID, act: str, target: str, now: datetime
) -> list[Notification]:
    """`agent_act` for the user: its agent took an act that a person proves with a passkey, on its own proof
    (`agent_hub.agents.proof`, ADR-4880). The target is `<act>:<target>`; one this reference cannot hold is left out
    (`<act>:`), so informing the person never stops the act."""
    named = f"{act}:{target}"
    return _insert(
        connection, user, "agent_act", now, agent=agent, target=named if _TARGET_RE.fullmatch(named) else f"{act}:"
    )


def recovery_notice(connection: psycopg.Connection[Any], user: UUID, now: datetime, passkey: str) -> list[Notification]:
    """`recovery_finished` for the user: an anonymous recovery added the passkey `passkey`, or - for an account
    without a passkey (KOR-62) - made the agent `passkey` (its ID) the main orchestrator (no acting agent)."""
    return _insert(connection, user, "recovery_finished", now, agent=None, target=passkey)


def passkey_notice(connection: psycopg.Connection[Any], user: UUID, now: datetime, passkey: str) -> list[Notification]:
    """`passkey_added` for the user: a signed-in session added the passkey `passkey` (no agent)."""
    return _insert(connection, user, "passkey_added", now, agent=None, target=passkey)


def remote_notice(connection: psycopg.Connection[Any], user: UUID, now: datetime, agent_id: UUID) -> list[Notification]:
    """`agent_paired_remote` for the user: a browser session confirmed the remote pairing `agent_id` (no agent)."""
    return _insert(connection, user, "agent_paired_remote", now, agent=None, target=str(agent_id))
