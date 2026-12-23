"""U-HUB-ghmirror: the mapping of a GitHub owner to a platform organization (ADR-2032 S3b, `agent_hub.ghmirror.owners`,
`agent_hub.ghmirror.routes`): an admin of the organization asks for it, a platform operator confirms it, either ends it;
one open request or mapping per owner, every step audited and answered as its contract says; nobody else may take a
step, and the routes do not exist while the switch `github_owner_map` is off."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.features import FEATURES, GITHUB_OWNER_MAP, Switches
from agent_hub.ghmirror import owners
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.tasks.support import audit_rows

OWNER = "acme-github"


def path(org: str, owner: str = OWNER) -> str:
    return f"/v1/orgs/{org}/github-owners/{owner}"


def confirm_path(owner: str = OWNER) -> str:
    return f"/v1/platform/github-owners/{owner}/confirm"


def rows(watch: Watch) -> list[tuple[Any, ...]]:
    return watch.desk.rows(
        "SELECT owner, org_id, confirmed_at IS NOT NULL, ended_at IS NOT NULL FROM hub.gh_owner_map"
        " ORDER BY requested_at, ended_at NULLS LAST"
    )


def test_an_admin_asks_an_operator_confirms_and_the_admin_ends(watch: Watch) -> None:
    org = watch.mine.id
    asked = watch.admin.browser.put(path(org, "Acme-GitHub"), json={})  # a login is taken in lower case
    assert asked.status_code == 200, asked.text
    assert asked.json() == {"owner": OWNER, "org_id": org, "confirmed": False}
    again = watch.admin.browser.put(path(org), json={})  # the same request of the same organization
    assert again.json() == asked.json()
    assert rows(watch) == [(OWNER, UUID(org), False, False)]
    operator = admin(watch)
    confirmed = operator.browser.post(confirm_path(), json={})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json() == {"owner": OWNER, "org_id": org, "confirmed": True}
    assert operator.browser.post(confirm_path(), json={}).json() == confirmed.json()  # confirmed once
    ended = watch.admin.browser.delete(path(org))
    assert ended.status_code == 200, ended.text
    assert ended.json() == {"owner": OWNER, "org_id": org, "confirmed": True, "ended": True}
    assert rows(watch) == [(OWNER, UUID(org), True, True)]
    assert [row[3] for row in audit_rows(watch.desk, "github_owner.request")] == [
        {"owner": OWNER, "confirmed": False}
    ]
    assert [(row[1], row[3]) for row in audit_rows(watch.desk, "github_owner.confirm")] == [
        (UUID(operator.id), {"owner": OWNER, "confirmed": True})
    ]
    assert [row[3] for row in audit_rows(watch.desk, "github_owner.end")] == [{"owner": OWNER, "confirmed": True}]
    # ended, the owner may be asked for again, by another organization as well
    other = watch.other.founder.browser.put(path(watch.other.id), json={})
    assert other.status_code == 200, other.text
    assert other.json() == {"owner": OWNER, "org_id": watch.other.id, "confirmed": False}


def test_one_open_request_or_mapping_per_owner(watch: Watch) -> None:
    assert watch.admin.browser.put(path(watch.mine.id), json={}).status_code == 200
    refused = watch.other.founder.browser.put(path(watch.other.id), json={})
    assert (refused.status_code, refused.json()["error"]) == (409, "conflict")
    # the other organization cannot end it either
    gone = watch.other.founder.browser.delete(path(watch.other.id))
    assert (gone.status_code, gone.json()["error"]) == (404, "not_found")
    assert rows(watch) == [(OWNER, UUID(watch.mine.id), False, False)]


def test_a_request_that_loses_the_race_for_the_owner_is_a_conflict(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`owners.request` read no open row of the owner, and another transaction committed one before its insert: the
    insert writes nothing (`ON CONFLICT ... DO NOTHING`), so the request is `409 conflict`, with no row and no audit
    row of its own. The read that finds nothing stands for the read before the other transaction's commit."""
    assert watch.admin.browser.put(path(watch.mine.id), json={}).status_code == 200  # the other, committed transaction
    monkeypatch.setattr(owners, "OPEN", owners.OPEN.replace("WHERE owner = %s", "WHERE false AND owner = %s"))
    lost = watch.other.founder.browser.put(path(watch.other.id), json={})
    assert (lost.status_code, lost.json()["error"]) == (409, "conflict")
    assert rows(watch) == [(OWNER, UUID(watch.mine.id), False, False)]
    assert [row[3] for row in audit_rows(watch.desk, "github_owner.request")] == [{"owner": OWNER, "confirmed": False}]


def test_only_an_admin_asks_only_an_operator_confirms(watch: Watch) -> None:
    org = watch.mine.id
    assert watch.member.browser.put(path(org), json={}).status_code == 403  # a member, no admin
    # an admin of another organization, to whom this one is unknown or forbidden
    assert watch.other.founder.browser.put(path(org), json={}).status_code in (403, 404)
    assert watch.admin.browser.put(path(org), json={}).status_code == 200
    assert watch.admin.browser.post(confirm_path(), json={}).status_code == 403  # the organization's admin
    assert watch.member.browser.delete(path(org)).status_code == 403
    assert rows(watch) == [(OWNER, UUID(org), False, False)]
    # an operator may end a request it does not confirm
    ended = admin(watch).browser.delete(path(org))
    assert ended.status_code == 200, ended.text
    assert ended.json()["confirmed"] is False


def test_a_confirm_without_a_request_and_a_malformed_owner(watch: Watch) -> None:
    operator = admin(watch)
    missing = operator.browser.post(confirm_path(), json={})
    assert (missing.status_code, missing.json()["error"]) == (404, "not_found")
    assert watch.admin.browser.put(path(watch.mine.id, "-not-a-login"), json={}).status_code in (400, 422)
    assert watch.admin.browser.put(path(watch.mine.id, "a" * 40), json={}).status_code in (400, 422)
    assert rows(watch) == []


OWNER_MAP_OFF = Switches("local", frozenset(FEATURES) - {GITHUB_OWNER_MAP})


@pytest.mark.parametrize("switches", [OWNER_MAP_OFF], ids=["owner-map-off"])
def test_the_routes_do_not_exist_while_the_switch_is_off(watch: Watch) -> None:
    assert watch.admin.browser.put(path(watch.mine.id), json={}).status_code == 404
    assert admin(watch).browser.post(confirm_path(), json={}).status_code == 404
    assert watch.admin.browser.delete(path(watch.mine.id)).status_code == 404
    assert rows(watch) == []
