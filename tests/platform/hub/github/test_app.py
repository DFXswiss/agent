"""U-HUB-github (ADR-681): a company record that holds a GitHub App. An admin stores the App's public part, `app
{app_id, slug}`, with the record's `PUT`; the hub keeps it in `github_app`, names it in the metadata of the record
(`GET /v1/me/github-identities`, `GET /v1/device/github-identities`) and in `GET /v1/github-identities/{id}`, and in
the `credential.put` audit. A later version without `app` removes it, and it goes with its record. A personal record
and a record of a private organization never hold an App (`403 identity_forbidden`); while an active device of the
organization has not announced `github.app` the write is `409 peer_outdated`."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from agent_hub.device.features import GITHUB_APP, GITHUB_ENABLEMENT, GITHUB_IDENTITIES
from tests.platform.hub.github.support import NO_CONTRACT, Studio
from tests.platform.hub.orgs.support import Actor

APP = {"app_id": 123456, "slug": "acme-agent"}
ALL_FEATURES = (GITHUB_IDENTITIES, GITHUB_ENABLEMENT, GITHUB_APP)


def _put(
    studio: Studio,
    record: dict[str, Any],
    expected: int,
    app: dict[str, Any] | None,
    *,
    caller: Actor | None = None,
    key: bool = True,
    **options: Any,
) -> httpx.Response:
    """`PUT /v1/github-identities/{id}` with `app` (left out when None) and, for a company record, a fresh key."""
    body: dict[str, Any] = {"owner_id": record["header"]["owner"], "record": record, "expected_version": expected}
    if key:
        body["key"] = studio.key(record["header"]["epoch"])
    if app is not None:
        body["app"] = app
    found = caller or studio.scene.admin
    return found.browser.put(f"/v1/github-identities/{record['header']['id']}", json=body, **options)


def _apps(studio: Studio) -> list[tuple[str, int, str, str]]:
    return [
        (str(record), app_id, slug, str(set_by))
        for record, app_id, slug, set_by in studio.rows(
            "SELECT identity_id, app_id, slug, set_by FROM hub.github_app ORDER BY identity_id"
        )
    ]


def test_an_admin_stores_a_company_record_with_its_app(studio: Studio) -> None:
    admin, writer, device = studio.scene.admin, studio.scene.writer, studio.scene.device
    studio.announce(features=ALL_FEATURES)
    record = studio.company()
    record_id = record["header"]["id"]
    response = _put(studio, record, 0, APP)
    assert (response.status_code, response.json()) == (200, {"version": 1})
    assert _apps(studio) == [(record_id, 123456, "acme-agent", admin.id)]
    [(_kind, _actor, _device, _target_kind, target_id, detail)] = studio.audit("credential.put")
    assert target_id == record_id
    assert detail == {"kind": "github", "version": 1, "owner_kind": "org", "app_id": 123456, "app_slug": "acme-agent"}
    # every reader sees it: a member's list and record, the device list of the organization
    listed = writer.browser.get("/v1/me/github-identities").json()["identities"]
    assert [(item["id"], item["app"]) for item in listed] == [(record_id, APP)]
    got = writer.browser.get(f"/v1/github-identities/{record_id}").json()
    assert (got["owner_kind"], got["app"], got["record"]) == ("org", APP, record)
    devices = studio.desk.client(device).get("/v1/device/github-identities", params={"owner_id": studio.org}).json()
    assert [(item["id"], item["app"]) for item in devices["identities"]] == [(record_id, APP)]
    # a personal record next to it shows no App
    own = studio.created(writer)["header"]["id"]
    listed = writer.browser.get("/v1/me/github-identities").json()["identities"]
    assert sorted((item["id"], item["app"] is None) for item in listed) == sorted([(record_id, False), (own, True)])


def test_a_later_version_changes_or_removes_the_app_and_the_record_takes_it_along(studio: Studio) -> None:
    admin = studio.scene.admin
    studio.announce(features=ALL_FEATURES)
    record = studio.company()
    record_id = record["header"]["id"]
    assert _put(studio, record, 0, APP).status_code == 200
    # an identical retry keeps everything; the same bytes with another App, or without it, are refused
    assert _put(studio, record, 0, APP).json() == {"version": 1}
    assert len(studio.audit("credential.put")) == 1
    for other in ({"app_id": 7, "slug": "acme-agent"}, None):
        refused = _put(studio, record, 0, other)
        assert (refused.status_code, refused.json()) == (
            400,
            {"error": "request_invalid", "detail": {"pointers": ["/app"]}},
        )
    assert _apps(studio) == [(record_id, 123456, "acme-agent", admin.id)]
    # version 2 names another App
    second = studio.company(record_id=record_id, version=2)
    assert _put(studio, second, 1, {"app_id": 99, "slug": "acme-two"}).json() == {"version": 2}
    assert _apps(studio) == [(record_id, 99, "acme-two", admin.id)]
    # version 3 holds a token again: the App goes, the audit names none
    third = studio.company(record_id=record_id, version=3)
    assert _put(studio, third, 2, None).json() == {"version": 3}
    assert _apps(studio) == []
    assert studio.audit("credential.put")[-1][5] == {"kind": "github", "version": 3, "owner_kind": "org"}
    assert studio.scene.writer.browser.get(f"/v1/github-identities/{record_id}").json()["app"] is None
    # the App goes with its record
    fourth = studio.company(record_id=record_id, version=4)
    assert _put(studio, fourth, 3, APP).status_code == 200
    assert admin.browser.delete(f"/v1/github-identities/{record_id}").status_code == 200
    assert _apps(studio) == []


@pytest.mark.parametrize("case", ["personal", "private", "outdated", "member", "slug"])
def test_refused_app_writes(studio: Studio, case: str) -> None:
    admin, writer, other = studio.scene.admin, studio.scene.writer, studio.scene.other_device
    studio.announce(features=ALL_FEATURES)
    record = studio.company()
    expected: tuple[int, dict[str, Any]]
    if case == "personal":
        response = _put(studio, studio.personal(admin), 0, APP, key=False)
        expected = (403, {"error": "identity_forbidden"})
    elif case == "private":
        studio.execute("UPDATE hub.org SET private = true WHERE id = %s", studio.org)
        response = _put(studio, record, 0, APP)
        expected = (403, {"error": "identity_forbidden"})
    elif case == "outdated":
        studio.announce(other, features=(GITHUB_IDENTITIES, GITHUB_ENABLEMENT))
        response = _put(studio, record, 0, APP)
        expected = (409, {"error": "peer_outdated", "detail": {"devices": [other.id]}})
    elif case == "member":
        forged = studio.company(author=writer)
        response = _put(studio, forged, 0, APP, caller=writer)
        expected = (403, {"error": "forbidden"})
    else:
        response = _put(studio, record, 0, {"app_id": 1, "slug": "Acme Agent"}, extensions=NO_CONTRACT)
        expected = (400, {"error": "request_invalid", "detail": {"pointers": ["/app/slug"]}})
    assert (response.status_code, response.json()) == expected
    assert studio.rows("SELECT count(*) FROM hub.credential") == [(0,)]
    assert _apps(studio) == []


def test_a_record_without_app_needs_no_feature(studio: Studio) -> None:
    """Old runners keep working: a company record without `app` is stored without `github.app`."""
    studio.announce(features=(GITHUB_IDENTITIES,))
    assert _put(studio, studio.company(), 0, None).json() == {"version": 1}
    assert _apps(studio) == []
