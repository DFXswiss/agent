"""Routes of a person's consent to the isolated review tasks (ADR-1882 as amended on 2026-12-23; 03-api.md section
4.15b), all of the feature `review_isolated`: while it is off in the hub's environment the app is built without them
and their paths answer `404 not_found`.

- `GET /v1/orgs/{org}/review-consent` (`org:member`, read resource `org.review_consent`): the caller's own standing
  consent of each family and whether the caller holds a record of it, and how many members of the organization consent
  (`answer`).
- `PUT /v1/orgs/{org}/review-consent` (`org:member`): `{family, given}` → the answer of `GET`. With `given` true the
  caller consents that the isolated review tasks of the organization run on the caller's own record of the family
  (`give`; `409 conflict` with `detail.reason` `no_record` while the caller holds no primary record of the family);
  with `given` false the caller revokes it (`revoke`): an isolated task that runs on it already goes on, no new one
  starts on it. A repetition changes nothing.

Only the person gives and revokes the own consent; nobody consents for another person. Every change is audited
`review.consent {family, step}` on the organization by the person. Each statement reads by the indexes of
`hub.review_consent` and `hub.credential` (ADR-1191).
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.auth.fields import Strict
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.features import REVIEW_ISOLATED
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.workgroups.routes import path_id

from . import store

router = HubRouter()
Connection = psycopg.Connection[Any]
Family = Literal["openai"]
CREDENTIAL_KINDS = {"openai": ("openai_subscription", "openai_api_key")}
"""The record kinds of each family a consent may name (`store.FAMILIES`): subscription first, then API key."""


class ConsentBody(Strict):
    """Body of `PUT /v1/orgs/{org}/review-consent`: the family and whether the caller gives (true) or revokes (false)
    the consent."""

    family: Family
    given: bool


def _holds(connection: Connection, user: UUID, family: str) -> bool:
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM hub.credential WHERE owner_id = %s AND kind = ANY(%s) AND is_primary)",
        (user, list(CREDENTIAL_KINDS[family])),
    ).fetchone()
    return bool(row is not None and row[0])


def answer(connection: Connection, org: UUID, user: UUID) -> dict[str, Any]:
    """`{consents: [{family, given_at, holds_record}], consenting}` (module docstring)."""
    from agent_hub.crypto.encoding import format_time  # noqa: PLC0415 - a leaf module

    found = []
    for family in store.FAMILIES:
        row = connection.execute(
            "SELECT given_at FROM hub.review_consent WHERE org_id = %s AND user_id = %s AND family = %s"
            " AND revoked_at IS NULL",
            (org, user, family),
        ).fetchone()
        found.append(
            {
                "family": family,
                "given_at": None if row is None else format_time(row[0]),
                "holds_record": _holds(connection, user, family),
            }
        )
    counted = connection.execute(
        "SELECT count(*) FROM hub.review_consent WHERE org_id = %s AND revoked_at IS NULL", (org,)
    ).fetchone()
    return {"consents": found, "consenting": int(cast(tuple[int], counted)[0])}


def _audit(connection: Connection, org: UUID, user: UUID, *, family: str, step: str, now: datetime) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=store.CONSENT_AUDIT,
            result="ok",
            org_id=org,
            target_kind="org",
            target_id=str(org),
            detail={"family": family, "step": step},
        ),
    )


def give(connection: Connection, org: UUID, user: UUID, family: str, now: datetime) -> dict[str, Any]:
    """The caller's consent (module docstring); the answer of `GET`."""
    if not _holds(connection, user, family):
        raise HubError("conflict", detail={"reason": "no_record"})
    inserted = connection.execute(
        "INSERT INTO hub.review_consent (id, org_id, user_id, family, given_at) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (org_id, user_id, family) WHERE revoked_at IS NULL DO NOTHING RETURNING id",
        (uuid7(), org, user, family, now),
    ).fetchone()
    if inserted is None:
        unchanged()
    else:
        _audit(connection, org, user, family=family, step="given", now=now)
    return answer(connection, org, user)


def revoke(connection: Connection, org: UUID, user: UUID, family: str, now: datetime) -> dict[str, Any]:
    """The caller revokes the own consent (module docstring); the answer of `GET`."""
    revoked = connection.execute(
        "UPDATE hub.review_consent SET revoked_at = %s WHERE org_id = %s AND user_id = %s AND family = %s"
        " AND revoked_at IS NULL RETURNING id",
        (now, org, user, family),
    ).fetchone()
    if revoked is None:
        unchanged()
    else:
        _audit(connection, org, user, family=family, step="revoked", now=now)
    return answer(connection, org, user)


def _read(context: HubContext, user: UUID, org: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return answer(connection, org, user)


def _write(context: HubContext, user: UUID, org: UUID, family: str, *, given: bool) -> dict[str, Any]:
    with transaction(context.pool) as connection:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org, write=True)
        work = give if given else revoke
        return work(connection, org, user, family, context.clock())


@router.get(
    "/v1/orgs/{org}/review-consent",
    auth="browser",
    right="org:member",
    read_resource="org.review_consent",
    feature=REVIEW_ISOLATED,
)
async def get_review_consent(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_read, context, user, path_id(org))


@router.put("/v1/orgs/{org}/review-consent", auth="browser", right="org:member", feature=REVIEW_ISOLATED)
async def put_review_consent(
    context: Context, principal: CurrentPrincipal, org: str, body: ConsentBody
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_write, context, user, path_id(org), body.family, given=body.given)
