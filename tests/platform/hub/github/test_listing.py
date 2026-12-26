"""U-HUB-github (the paged list, 03-api.md section 4.8, contracts/changes/LISTS-ACCOUNT.md):
`GET /v1/me/github-identities` with `owner`, `before` or `limit` answers one page of the same rows newest change first
with their total, and the defaults and enablement of the page's identities alone."""

from __future__ import annotations

from typing import Any

import pytest

from tests.platform.hub.github.support import NO_CONTRACT, Studio
from tests.platform.hub.orgs.support import Actor

PATH = "/v1/me/github-identities"


def _get(actor: Actor, **params: str) -> dict[str, Any]:
    response = actor.browser.get(PATH, params=params)
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    return answer


def _ids(answer: dict[str, Any]) -> list[str]:
    return [item["id"] for item in answer["identities"]]


def _scene(studio: Studio) -> tuple[list[str], list[str]]:
    """Three own records of the writer and two company records, both enabled for the workgroup, the second its default
    and the first the organization's; and a record of a stranger."""
    scene = studio.scene
    studio.announce()
    own = [studio.created(scene.writer)["header"]["id"] for _ in range(3)]
    company = [studio.created_company()["header"]["id"] for _ in range(2)]
    for record in company:
        assert studio.enable(record).status_code == 200
    for scope, scope_id, record in (("wg", scene.wg, company[1]), ("org", studio.org, company[0])):
        put = scene.admin.browser.put(f"/v1/github-defaults/{scope}/{scope_id}", json={"identity_id": record})
        assert put.status_code == 200, put.text
    studio.raw_identity(scene.stranger.id)
    return own, company


def test_the_pages_read_on_and_name_the_total(studio: Studio) -> None:
    own, company = _scene(studio)
    writer = studio.scene.writer
    whole = _get(writer)
    assert sorted(_ids(whole)) == sorted(own + company)
    read: list[dict[str, Any]] = []
    before: dict[str, str] = {}
    while True:
        page = _get(writer, limit="2", **before)
        assert set(page) == {"identities", "defaults", "enablement", "next_before", "total"}
        assert page["total"] == 5
        read += page["identities"]
        if page["next_before"] is None:
            break
        before = {"before": page["next_before"]}
    assert read == whole["identities"]


def test_an_owner_has_its_own_list(studio: Studio) -> None:
    own, company = _scene(studio)
    writer = studio.scene.writer
    mine = _get(writer, owner=writer.id, limit="2")
    assert (_ids(mine), mine["total"], mine["defaults"], mine["enablement"]) == (own[:0:-1], 3, [], [])
    whole = _get(writer)
    theirs = _get(writer, owner=studio.org)
    assert (sorted(_ids(theirs)), theirs["total"], theirs["next_before"]) == (sorted(company), 2, None)
    assert (theirs["defaults"], theirs["enablement"]) == (whole["defaults"], whole["enablement"])


def test_a_page_names_the_defaults_and_enablement_of_its_identities(studio: Studio) -> None:
    _own, _company = _scene(studio)
    writer, wg = studio.scene.writer, studio.scene.wg
    page = _get(writer, owner=studio.org, limit="1")
    (shown,) = _ids(page)
    whole = _get(writer)
    assert page["defaults"] == [entry for entry in whole["defaults"] if entry["identity_id"] == shown]
    assert len(page["defaults"]) == 1
    assert page["enablement"] == [{"identity_id": shown, "wg_id": wg}]


@pytest.mark.parametrize(("params", "pointer"), [({"limit": "0"}, "/limit"), ({"before": "x"}, "/before")])
def test_other_values_are_refused(studio: Studio, params: dict[str, str], pointer: str) -> None:
    response = studio.scene.writer.browser.get(PATH, params=params, extensions=NO_CONTRACT)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert response.json()["detail"]["pointers"] == [pointer]


def test_a_foreign_owner_is_not_found(studio: Studio) -> None:
    scene = studio.scene
    studio.created(scene.writer)
    for caller, owner in ((scene.reader, scene.writer.id), (scene.stranger, studio.org)):
        response = caller.browser.get(PATH, params={"owner": owner})
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    # a malformed ID is no owner either, as in the paths of the identities
    malformed = scene.writer.browser.get(PATH, params={"owner": "x"}, extensions=NO_CONTRACT)
    assert (malformed.status_code, malformed.json()) == (404, {"error": "not_found"})
