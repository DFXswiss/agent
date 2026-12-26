"""U-HUB-dfx-app (ADR-1759 section 1): the organization's own binding of the one GitHub App and of its installation
(`dfx_app.binding`, `PUT /v1/github-identities/{id}/installation`).

Access is a decision of the organization: the hub acts for an organization through the App only while that
organization holds the App in a company record (ADR-681) and has chosen there the installation and the GitHub account
the hub acts with; only its active admin stores either. Covered on the real database: no record, a record without the
App, the App without a chosen installation, the admin's choice, another App, a second organization with its own choice
(each bound only for itself), two records with different choices, a private organization, a personal record, a new App
on the record (the choice goes), clearing, the record's removal, and every refusal of the route (a member who is no
admin, a stranger, one value without the other, a record without an App, a personal record, a private organization).
"""

from __future__ import annotations

from typing import Any

from agent_hub.device.features import GITHUB_APP, GITHUB_ENABLEMENT, GITHUB_IDENTITIES
from agent_hub.dfx_app.binding import Binding, further_bound, org_bound
from agent_hub.dfx_app.identity import load
from agent_hub.github.identities import MAX_FURTHER
from tests.platform.hub.github.support import Studio

APP_ID: int = load().app_id
SLUG: str = load().slug
APP: dict[str, Any] = {"app_id": APP_ID, "slug": SLUG}
CHOICE: dict[str, Any] = {"installation_id": 4242, "account_id": 1001}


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


def _choose(
    studio: Studio, record_id: str, choice: dict[str, Any], *, caller: Any = None, contract: bool = True
) -> Any:
    found = caller or studio.scene.admin
    path = f"/v1/github-identities/{record_id}/installation"
    return found.browser.put(path, json=choice, extensions={"contract": contract})


def _org_of(studio: Studio, user: str) -> str:
    [(org_id,)] = studio.rows("SELECT org_id FROM hub.org_member WHERE principal_id = %s AND removed_seq IS NULL", user)
    return str(org_id)


def _company_with_app(studio: Studio) -> str:
    studio.announce(features=(GITHUB_IDENTITIES, GITHUB_ENABLEMENT, GITHUB_APP))
    record = studio.company()
    _put(studio, record, 0, APP)
    return str(record["header"]["id"])


def _raw_app(studio: Studio, owner: str, *, owner_kind: str = "org", choice: tuple[int, int] | None = None) -> str:
    record = studio.raw_identity(owner, owner_kind=owner_kind)
    studio.execute(
        "INSERT INTO hub.github_app (identity_id, app_id, slug, set_by, set_at, installation_id, account_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        record,
        APP_ID,
        SLUG,
        studio.scene.admin.id,
        studio.hub.clock(),
        None if choice is None else choice[0],
        None if choice is None else choice[1],
    )
    return record


def test_only_the_organizations_own_choice_binds_the_installation(studio: Studio) -> None:
    bound = org_bound(studio.hub.pool)
    other = _org_of(studio, studio.scene.stranger.id)
    assert bound(studio.org, APP_ID) is None  # no record at all
    record_id = _company_with_app(studio)
    assert bound(studio.org, APP_ID) == Binding()  # the App, but no installation chosen yet: unbound
    response = _choose(studio, record_id, CHOICE)
    assert (response.status_code, response.json()) == (200, {"app_id": APP_ID, **CHOICE, "further": []})
    assert bound(studio.org, APP_ID) == Binding(4242, 1001)
    assert bound(studio.org, APP_ID + 1) is None  # another App
    assert bound(other, APP_ID) is None  # another organization never rides on this one's choice
    [(_kind, _actor, _device, target_kind, target_id, detail)] = studio.audit("github.installation")
    assert (target_kind, target_id, detail) == ("credential", record_id, {"app_id": APP_ID, **CHOICE})
    # an identical repeat changes nothing and records nothing
    assert _choose(studio, record_id, CHOICE).json() == {"app_id": APP_ID, **CHOICE, "further": []}
    assert len(studio.audit("github.installation")) == 1
    # the other organization chooses for itself; each binding holds for its own organization only
    _raw_app(studio, other, choice=(5353, 2002))
    assert bound(other, APP_ID) == Binding(5353, 2002)
    assert bound(studio.org, APP_ID) == Binding(4242, 1001)
    # a private organization never holds an App, also not by a row written around the hub's own checks
    studio.execute("UPDATE hub.org SET private = true WHERE id = %s", other)
    assert bound(other, APP_ID) is None
    # clearing the choice unbinds; the record's removal ends the binding
    cleared = _choose(studio, record_id, {"installation_id": None, "account_id": None})
    assert cleared.json() == {"app_id": APP_ID, "installation_id": None, "account_id": None, "further": []}
    assert bound(studio.org, APP_ID) == Binding()
    assert _choose(studio, record_id, CHOICE).status_code == 200
    response = studio.scene.admin.browser.delete(f"/v1/github-identities/{record_id}")
    assert response.status_code == 200, response.text
    assert bound(studio.org, APP_ID) is None


def test_a_new_app_on_the_record_drops_the_choice_and_the_same_app_keeps_it(studio: Studio) -> None:
    bound = org_bound(studio.hub.pool)
    record_id = _company_with_app(studio)
    assert _choose(studio, record_id, CHOICE).status_code == 200
    # a new version with the same App keeps the choice
    _put(studio, studio.company(record_id=record_id, version=2), 1, APP)
    assert bound(studio.org, APP_ID) == Binding(4242, 1001)
    # a version naming another App clears it: a choice never carries over to another App
    _put(studio, studio.company(record_id=record_id, version=3), 2, {"app_id": APP_ID + 1, "slug": "other-app"})
    _put(studio, studio.company(record_id=record_id, version=4), 3, APP)
    assert bound(studio.org, APP_ID) == Binding()


def test_two_records_with_different_choices_are_ambiguous_whatever_the_number_of_records(studio: Studio) -> None:
    bound = org_bound(studio.hub.pool)
    for _ in range(9):  # many records with the same choice and many without: still one choice
        _raw_app(studio, studio.org, choice=(4242, 1001))
        _raw_app(studio, studio.org)
    assert bound(studio.org, APP_ID) == Binding(4242, 1001)
    # one more record with another choice, behind all of them: ambiguous, never one of the two
    _raw_app(studio, studio.org, choice=(9999, 9001))
    assert bound(studio.org, APP_ID) == Binding(ambiguous=True)
    _raw_app(studio, studio.org, choice=(1, 1))  # also with a choice that sorts first
    assert bound(studio.org, APP_ID) == Binding(ambiguous=True)


def test_a_personal_record_never_binds(studio: Studio) -> None:
    """A person's record is no organization's decision, even with the organization's ID as a row written directly."""
    _raw_app(studio, studio.org, owner_kind="user", choice=(4242, 1001))
    assert org_bound(studio.hub.pool)(studio.org, APP_ID) is None


def test_only_the_organizations_admin_chooses_and_only_for_its_record_with_an_app(studio: Studio) -> None:
    record_id = _company_with_app(studio)
    # a member who is no admin
    refused = _choose(studio, record_id, CHOICE, caller=studio.scene.writer)
    assert (refused.status_code, refused.json()["error"]) == (403, "forbidden")
    # a stranger does not even see the record
    refused = _choose(studio, record_id, CHOICE, caller=studio.scene.stranger)
    assert (refused.status_code, refused.json()["error"]) == (404, "not_found")
    # one without the other
    refused = _choose(studio, record_id, {"installation_id": 4242, "account_id": None})
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    # a company record without an App
    plain = studio.company()
    _put(studio, plain, 0, None)
    refused = _choose(studio, str(plain["header"]["id"]), CHOICE)
    assert (refused.status_code, refused.json()["error"]) == (403, "identity_forbidden")
    # a personal record
    own = studio.created(studio.scene.admin)["header"]["id"]
    refused = _choose(studio, own, CHOICE)
    assert (refused.status_code, refused.json()["error"]) == (403, "identity_forbidden")
    # the company record with its App of an organization that is private (set around the hub's own checks)
    studio.execute("UPDATE hub.org SET private = true WHERE id = %s", studio.org)
    refused = _choose(studio, record_id, CHOICE)
    assert (refused.status_code, refused.json()["error"]) == (403, "identity_forbidden")
    studio.execute("UPDATE hub.org SET private = false WHERE id = %s", studio.org)
    assert studio.audit("github.installation") == []
    assert org_bound(studio.hub.pool)(studio.org, APP_ID) == Binding()


def _item(installation_id: int, account_id: int) -> dict[str, int]:
    return {"installation_id": installation_id, "account_id": account_id}


def test_the_admin_names_further_installations_on_other_accounts(studio: Studio) -> None:
    """ADR-2842: the whole list with the choice; kept without `further`, emptied with the choice and by another App."""
    further = further_bound(studio.hub.pool)
    record_id = _company_with_app(studio)
    assert _choose(studio, record_id, CHOICE).status_code == 200
    assert further(studio.org, APP_ID) == ()
    named = [_item(7373, 3003), _item(5353, 2002)]
    response = _choose(studio, record_id, {**CHOICE, "further": named})
    stored = [_item(5353, 2002), _item(7373, 3003)]
    assert (response.status_code, response.json()) == (200, {"app_id": APP_ID, **CHOICE, "further": stored})
    assert further(studio.org, APP_ID) == (Binding(5353, 2002), Binding(7373, 3003))
    assert org_bound(studio.hub.pool)(studio.org, APP_ID) == Binding(4242, 1001)
    # the same list in another order and a request without the list change nothing
    assert _choose(studio, record_id, {**CHOICE, "further": stored}).json()["further"] == stored
    assert _choose(studio, record_id, CHOICE).json()["further"] == stored
    # only the organization itself and only for this App
    assert further(_org_of(studio, studio.scene.stranger.id), APP_ID) == ()
    assert further(studio.org, APP_ID + 1) == ()
    # a new version with the same App keeps the list
    _put(studio, studio.company(record_id=record_id, version=2), 1, APP)
    assert len(further(studio.org, APP_ID)) == 2
    assert _choose(studio, record_id, {**CHOICE, "further": []}).json()["further"] == []
    assert further(studio.org, APP_ID) == ()
    assert _choose(studio, record_id, {**CHOICE, "further": named}).status_code == 200
    cleared = _choose(studio, record_id, {"installation_id": None, "account_id": None})
    assert cleared.json()["further"] == []
    details = [row[-1] for row in studio.audit("github.installation")]
    both = "5353:2002,7373:3003"
    assert details == [
        {"app_id": APP_ID, **CHOICE},
        {"app_id": APP_ID, **CHOICE, "further": both},
        {"app_id": APP_ID, **CHOICE, "further": ""},
        {"app_id": APP_ID, **CHOICE, "further": both},
        {"app_id": APP_ID, "installation_id": None, "account_id": None, "further": ""},
    ]
    # another App on the record empties the list with the choice
    assert _choose(studio, record_id, {**CHOICE, "further": named}).status_code == 200
    _put(studio, studio.company(record_id=record_id, version=3), 2, {"app_id": APP_ID + 1, "slug": "other-app"})
    assert further(studio.org, APP_ID + 1) == ()


def test_a_list_that_names_an_installation_twice_or_the_choice_again_is_refused(studio: Studio) -> None:
    record_id = _company_with_app(studio)
    kept = [_item(7373, 3003)]
    assert _choose(studio, record_id, {**CHOICE, "further": kept}).status_code == 200
    unbound = {"installation_id": None, "account_id": None}
    refused: list[dict[str, Any]] = [
        {**CHOICE, "further": [_item(4242, 3003)]},
        {**CHOICE, "further": [_item(7373, 1001)]},
        {**CHOICE, "further": [_item(7373, 3003), _item(7373, 5005)]},
        {**CHOICE, "further": [_item(7373, 3003), _item(8484, 3003)]},
        {**CHOICE, "further": [_item(100 + n, 200 + n) for n in range(MAX_FURTHER + 1)]},
        {**CHOICE, "further": None},
        {**unbound, "further": kept},
        {"installation_id": 7373, "account_id": 1001},  # the new choice is on the kept list
    ]
    for body in refused:
        response = _choose(studio, record_id, body, contract=False)
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid"), body
    # a member who is no admin names none
    response = _choose(studio, record_id, {**CHOICE, "further": []}, caller=studio.scene.writer)
    assert (response.status_code, response.json()["error"]) == (403, "forbidden")
    assert further_bound(studio.hub.pool)(studio.org, APP_ID) == (Binding(7373, 3003),)
    assert len(studio.audit("github.installation")) == 1


def test_two_records_with_different_lists_are_ambiguous(studio: Studio) -> None:
    further = further_bound(studio.hub.pool)
    records = [_raw_app(studio, studio.org, choice=(4242, 1001)) for _ in range(3)]
    fill = "UPDATE hub.github_app SET further_installations = %s::jsonb WHERE identity_id = %s"
    one = '[{"installation_id": 7373, "account_id": 3003}]'
    studio.execute(fill, one, records[0])
    studio.execute(fill, one, records[1])
    assert further(studio.org, APP_ID) == (Binding(7373, 3003),)  # the same list twice, and a record without one
    studio.execute(fill, '[{"installation_id": 8484, "account_id": 4004}]', records[1])
    assert further(studio.org, APP_ID) == (Binding(ambiguous=True),)
