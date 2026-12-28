"""U-HUB-credentials (HOT-39, ADR-081 section 8): the upload of an own Claude subscription may name its account
(`account_ref`). An account that is already a subscription of one of the owner's organizations is refused with `409
subscription_duplicate_account` and nothing is stored; any other account is stored as before and named with the
record; a write without a reference forgets the naming; the field belongs to `claude_subscription` only."""

from __future__ import annotations

import secrets
from typing import Any

from psycopg.types.json import Jsonb

from agent_hub.crypto.ids import uuid7
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor
from tests.platform.kind_cases import each_kind, outcome

ONE_ACCOUNT = each_kind(
    works="claude_subscription",
    because="part B: the upload of a login names its account for one kind only (credentials/routes.py)",
)
REF, OTHER = "a" * 64, "b" * 64
UNNAMED = (400, {"error": "params_invalid"})
"""The answer to an upload of a kind that may not name its account."""


def _org_subscription(desk: Desk, ref: str, kind: str, *, orgs: list[str], pool: bool = False) -> str:
    """A further subscription of the scene's organization whose mirrored use names `orgs` and whose measured account is
    `ref`. An organization may own a further record of every kind (`credential_primary_check`), a person may not."""
    owner = desk.scene.org
    record = uuid7()
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " created_at, owner_kind, is_primary) VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, 'org', false)",
            (record, owner, kind, secrets.token_bytes(32), secrets.token_bytes(64), now, now),
        )
        if orgs or pool:
            connection.execute(
                "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (record, owner, pool, Jsonb(orgs), now),
            )
        connection.execute(
            "INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)"
            " VALUES (%s, %s, %s, %s, 'measured')",
            (record, owner, ref, now),
        )
    return record


def _upload(desk: Desk, owner: Actor, ref: str | None, kind: str, *, version: int = 1) -> Any:
    stored = desk.stored(owner, kind)
    record_id = str(stored[0][0]) if stored else None  # a new version keeps the record's ID
    record = desk.record(owner, kind, version=version, body={"token": "login-token"}, record_id=record_id)
    payload: dict[str, Any] = {"record": record, "expected_version": version - 1}
    if ref is not None:
        payload["account_ref"] = ref
    return owner.browser.put(f"/v1/me/credentials/{kind}", json=payload)


def _named(desk: Desk, owner: Actor) -> list[tuple[Any, ...]]:
    return desk.world.rows(
        "SELECT a.account_ref, a.source FROM hub.subscription_account a JOIN hub.credential c ON c.id = a.credential_id"
        " WHERE c.id = hub.subscription_unnamed(%s, 'claude_subscription')",
        owner.id,
    )


@ONE_ACCOUNT
def test_an_account_of_an_organization_subscription_is_refused_and_nothing_is_stored(
    desk: Desk, subscription_kind: str
) -> None:
    scene = desk.scene
    _org_subscription(desk, REF, subscription_kind, orgs=[scene.org])
    response = _upload(desk, scene.writer, REF, subscription_kind)
    refused = (409, {"error": "subscription_duplicate_account"})
    outcome((response.status_code, response.json()), refused, apart=UNNAMED)
    assert desk.stored(scene.writer, subscription_kind) == []
    assert _named(desk, scene.writer) == []


@ONE_ACCOUNT
def test_another_account_is_stored_and_named_as_before(desk: Desk, subscription_kind: str) -> None:
    scene = desk.scene
    _org_subscription(desk, REF, subscription_kind, orgs=[scene.org])
    response = _upload(desk, scene.writer, OTHER, subscription_kind)
    outcome((response.status_code, response.json()), (200, {"version": 1}), apart=UNNAMED)
    assert _named(desk, scene.writer) == [(OTHER, "upload")]
    # a write without a reference (an older client) forgets the naming until the next measurement
    assert _upload(desk, scene.writer, None, subscription_kind, version=2).status_code == 200
    assert _named(desk, scene.writer) == [(None, "upload")]


@ONE_ACCOUNT
def test_only_a_subscription_of_one_of_the_owners_organizations_counts(desk: Desk, subscription_kind: str) -> None:
    scene = desk.scene
    # the stranger is no member of the scene's organization
    _org_subscription(desk, REF, subscription_kind, orgs=[scene.org])
    response = _upload(desk, scene.stranger, REF, subscription_kind)
    outcome((response.status_code, response.json()), (200, {"version": 1}), apart=UNNAMED)
    # measured only, or only the operator's pool: no organization's subscription
    _org_subscription(desk, OTHER, subscription_kind, orgs=[])
    _org_subscription(desk, OTHER, subscription_kind, orgs=[], pool=True)
    assert _upload(desk, scene.writer, OTHER, subscription_kind).status_code == 200
    # the owner's own record never counts against itself
    assert _upload(desk, scene.writer, OTHER, subscription_kind, version=2).status_code == 200


def test_the_reference_belongs_to_the_subscription_kind_only(desk: Desk) -> None:
    response = _upload(desk, desk.scene.writer, REF, "github")
    assert (response.status_code, response.json()) == UNNAMED
    assert desk.stored(desk.scene.writer) == []
