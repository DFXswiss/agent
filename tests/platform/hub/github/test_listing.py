"""U-HUB-github (the paged list, 03-api.md section 4.8, contracts/changes/LISTS-ACCOUNT.md):
`GET /v1/me/github-identities` with `owner`, `before` or `limit` answers one page of the same rows with their total: the
primary record first, then the defaults, each group newest change first. It names the defaults and enablement of the
page's identities alone."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.crypto.encoding import b64u_encode
from agent_hub.events import paging
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.github.support import NO_CONTRACT, Studio
from tests.platform.hub.orgs.support import Actor

PATH = "/v1/me/github-identities"
UNRANKED = paging.encode_cursor(paging.EPOCH, "01930051-0000-7000-8000-000000000051")
"""A cursor without the rank of its row, as the lists without one have."""
LONG_RANK = paging.encode_cursor(paging.EPOCH, f"{'9' * 400}:01930051-0000-7000-8000-000000000051")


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
    places = {own[0]: 0, company[0]: 1, company[1]: 2}
    assert read == sorted(whole["identities"], key=lambda item: places.get(item["id"], 3))


def test_an_owner_has_its_own_list(studio: Studio) -> None:
    own, company = _scene(studio)
    writer = studio.scene.writer
    mine = _get(writer, owner=writer.id, limit="2")
    assert (_ids(mine), mine["total"], mine["defaults"], mine["enablement"]) == ([own[0], own[2]], 3, [], [])
    rest = _get(writer, owner=writer.id, limit="2", before=mine["next_before"])
    assert (_ids(rest), rest["total"], rest["next_before"]) == ([own[1]], 3, None)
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


def test_a_short_list_shows_the_primary_record_and_the_defaults(studio: Studio) -> None:
    """Each is older than ten others of its owner, so by its time alone it would stand behind the first ten."""
    own, company = _scene(studio)
    scene = studio.scene
    for owner, kind in ((scene.writer.id, "user"), (studio.org, "org")):
        for _ in range(11):
            studio.raw_identity(owner, owner_kind=kind)
    studio.execute(
        "UPDATE hub.credential SET updated_at = updated_at - interval '1 day' WHERE id = ANY(%s::uuid[])",
        [own[0], *company],
    )
    mine = _get(scene.writer, owner=scene.writer.id, limit="10")
    assert (_ids(mine)[0], len(mine["identities"]), mine["total"]) == (own[0], 10, 14)
    theirs = _get(scene.writer, owner=studio.org, limit="10")
    # the organization's default before the workgroup's, both named in `defaults`
    assert (_ids(theirs)[:2], len(theirs["identities"]), theirs["total"]) == (company, 10, 13)
    assert [entry["identity_id"] for entry in theirs["defaults"]] == company
    rest = _get(scene.writer, owner=studio.org, limit="10", before=theirs["next_before"])
    assert (len(rest["identities"]), rest["defaults"], rest["next_before"]) == (3, [], None)
    assert len({*_ids(theirs), *_ids(rest)}) == 13


def test_the_primary_record_stands_before_more_newer_defaults_than_a_page_holds(studio: Studio) -> None:
    """Without `owner` the defaults of organizations are shown only as far as they fit, the primary record always."""
    writer = studio.scene.writer
    own = studio.created(writer)["header"]["id"]
    defaults: list[str] = []
    for _ in range(11):
        studio.hub.clock.advance(1)
        draft = studio.desk.world.org(writer)
        created = draft.create()
        assert created.status_code == 200, created.text
        defaults.insert(0, studio.raw_identity(draft.id, owner_kind="org"))
        studio.execute(
            "INSERT INTO hub.github_default (scope, scope_id, identity_id, set_by, set_at)"
            " VALUES ('org', %s, %s, %s, %s)",
            draft.id,
            defaults[0],
            writer.id,
            studio.hub.clock(),
        )
    first = _get(writer, limit="10")
    assert (_ids(first), first["total"]) == ([own, *defaults[:9]], 12)
    assert {entry["identity_id"] for entry in first["defaults"]} == set(defaults[:9])
    rest = _get(writer, limit="10", before=first["next_before"])
    assert (_ids(rest), rest["total"], rest["next_before"]) == (defaults[9:], 12, None)
    # the page ends right behind the primary record: its place in the cursor is its own
    alone = _get(writer, limit="1")
    assert _ids(alone) == [own]
    assert _ids(_get(writer, limit="1", before=alone["next_before"])) == [defaults[0]]


def test_a_page_goes_on_when_the_default_changed_meanwhile(studio: Studio) -> None:
    """The cursor carries the place of the row the reader saw: no other record is left out."""
    _own, company = _scene(studio)
    admin = studio.scene.admin
    page = _get(admin, owner=studio.org, limit="1")
    assert _ids(page) == [company[0]]
    put = admin.browser.put(f"/v1/github-defaults/org/{studio.org}", json={"identity_id": None})
    assert put.status_code == 200, put.text
    assert _ids(_get(admin, owner=studio.org, limit="1", before=page["next_before"])) == [company[1]]


def test_a_page_ends_where_its_enablement_would_pass_the_contract(studio: Studio, migrated_db: HubDatabase) -> None:
    """21 records of 1,000 workgroups each: the page shows the 20 whose 20,000 entries one answer holds, the next one
    the last record; the order and the total are those of a page that is not cut."""
    admin = studio.scene.admin
    own = studio.raw_identity(admin.id, primary=True)
    records = [studio.raw_identity(studio.org, owner_kind="org") for _ in range(21)]
    with migrated_db.admin() as connection:
        connection.execute(
            "INSERT INTO hub.github_enablement (identity_id, wg_id, set_by, set_at)"
            " SELECT record, ('01930000-0000-7000-8000-' || lpad(to_hex(n), 12, '0'))::uuid, %s, %s"
            " FROM unnest(%s::uuid[]) AS record, generate_series(1, 1000) AS n",
            (admin.id, studio.hub.clock(), records),
        )
    newest = sorted(records, reverse=True)
    first = _get(admin, limit="200")
    assert (_ids(first), first["total"], len(first["enablement"])) == ([own, *newest[:20]], 22, 20_000)
    assert {entry["identity_id"] for entry in first["enablement"]} == set(newest[:20])
    rest = _get(admin, limit="200", before=first["next_before"])
    assert (_ids(rest), rest["total"], rest["next_before"]) == ([newest[20]], 22, None)
    assert len(rest["enablement"]) == 1000


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"limit": ""}, None),
        ({"limit": "0"}, None),
        ({"limit": "9" * 5000}, None),
        ({"before": ""}, "/before"),
        ({"before": "x"}, "/before"),
        ({"before": UNRANKED}, "/before"),
        ({"before": LONG_RANK}, "/before"),
        # longer than the contract allows, the second one nested too deep to read
        ({"before": "A" * 257}, "/before"),
        ({"before": b64u_encode(b"[" * 15_000)}, "/before"),
    ],
)
def test_other_values_are_refused(studio: Studio, params: dict[str, str], pointer: str | None) -> None:
    response = studio.scene.writer.browser.get(PATH, params=params, extensions=NO_CONTRACT)
    named: dict[str, Any] = {} if pointer is None else {"detail": {"pointers": [pointer]}}
    assert (response.status_code, response.json()) == (400, {"error": "request_invalid", **named})


def test_an_organization_with_a_persons_id_shows_none_of_their_records(studio: Studio) -> None:
    """The founder names a new organization's ID, so it may be another user's: the kind of owner tells them apart."""
    scene = studio.scene
    own = studio.created(scene.writer)["header"]["id"]
    draft = studio.desk.world.org(scene.stranger)
    draft.id = scene.writer.id
    created = draft.create()
    assert created.status_code == 200, created.text
    company = studio.raw_identity(draft.id, owner_kind="org")
    for caller, record in ((scene.stranger, company), (scene.writer, own)):
        assert _ids(_get(caller)) == [record]
        for page in (_get(caller, limit="10"), _get(caller, owner=scene.writer.id)):
            assert (_ids(page), page["total"], page["next_before"]) == ([record], 1, None)


def test_a_foreign_owner_is_not_found(studio: Studio) -> None:
    scene = studio.scene
    studio.created(scene.writer)
    for caller, owner in ((scene.reader, scene.writer.id), (scene.stranger, studio.org)):
        response = caller.browser.get(PATH, params={"owner": owner})
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    # a malformed ID is no owner either, as in the paths of the identities
    malformed = scene.writer.browser.get(PATH, params={"owner": "x"}, extensions=NO_CONTRACT)
    assert (malformed.status_code, malformed.json()) == (404, {"error": "not_found"})
