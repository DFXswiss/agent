"""U-HUB-dfx-app (ADR-1759 section 1): the organization's own binding of the one GitHub App (`dfx_app.binding`).

Access is a decision of the organization: the hub acts for an organization through the App only while that
organization holds the App in a company record (ADR-681), which only its active admin stores. Covered on the real
database: no record, a record without the App, the admin's record with the App, another App, a second organization
with its own record (each bound only for itself, never the other's), a private organization, and the record's removal.
"""

from __future__ import annotations

from typing import Any

from agent_hub.device.features import GITHUB_APP, GITHUB_ENABLEMENT, GITHUB_IDENTITIES
from agent_hub.dfx_app.binding import org_bound
from agent_hub.dfx_app.identity import load
from tests.platform.hub.github.support import Studio

APP_ID: int = load().app_id
SLUG: str = load().slug
APP: dict[str, Any] = {"app_id": APP_ID, "slug": SLUG}


def _put(studio: Studio, record: dict[str, Any], expected: int, app: dict[str, Any] | None) -> None:
    body: dict[str, Any] = {
        "owner_id": record["header"]["owner"],
        "record": record,
        "expected_version": expected,
        "key": studio.key(record["header"]["epoch"]),
    }
    if app is not None:
        body["app"] = app
    response = studio.scene.admin.browser.put(f"/v1/github-identities/{record['header']['id']}", json=body)
    assert response.status_code == 200, response.text


def _org_of(studio: Studio, user: str) -> str:
    [(org_id,)] = studio.rows("SELECT org_id FROM hub.org_member WHERE principal_id = %s AND removed_seq IS NULL", user)
    return str(org_id)


def test_only_the_organization_that_holds_the_app_is_bound(studio: Studio) -> None:
    bound = org_bound(studio.hub.pool)
    app_id = APP_ID
    other = _org_of(studio, studio.scene.stranger.id)
    assert not bound(studio.org, app_id)  # no record at all
    studio.announce(features=(GITHUB_IDENTITIES, GITHUB_ENABLEMENT, GITHUB_APP))
    record = studio.company()
    _put(studio, record, 0, None)
    assert not bound(studio.org, app_id)  # a company record without the App
    second = studio.company(record_id=record["header"]["id"], version=2)
    _put(studio, second, 1, APP)  # the organization's admin decides
    assert bound(studio.org, app_id)
    assert not bound(studio.org, app_id + 1)  # another App
    assert not bound(other, app_id)  # another organization never rides on this one's decision
    # the other organization decides for itself; each binding holds for its own organization only
    other_record = studio.raw_identity(other, owner_kind="org")
    studio.execute(
        "INSERT INTO hub.github_app (identity_id, app_id, slug, set_by, set_at) VALUES (%s, %s, %s, %s, %s)",
        other_record,
        app_id,
        SLUG,
        studio.scene.stranger.id,
        studio.hub.clock(),
    )
    assert bound(other, app_id)
    assert bound(studio.org, app_id)
    # a private organization never holds an App, also not by a row written around the hub's own checks
    studio.execute("UPDATE hub.org SET private = true WHERE id = %s", other)
    assert not bound(other, app_id)
    assert bound(studio.org, app_id)
    # the removal of the record ends the binding
    response = studio.scene.admin.browser.delete(f"/v1/github-identities/{record['header']['id']}")
    assert response.status_code == 200, response.text
    assert not bound(studio.org, app_id)


def test_a_personal_record_never_binds(studio: Studio) -> None:
    """A person's record is no organization's decision, even with the organization's ID as a row written directly."""
    bound = org_bound(studio.hub.pool)
    personal = studio.raw_identity(studio.org, owner_kind="user")
    studio.execute(
        "INSERT INTO hub.github_app (identity_id, app_id, slug, set_by, set_at) VALUES (%s, %s, %s, %s, %s)",
        personal,
        APP_ID,
        SLUG,
        studio.scene.admin.id,
        studio.hub.clock(),
    )
    assert not bound(studio.org, APP_ID)
