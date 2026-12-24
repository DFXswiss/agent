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
NO_REQUEST = "01a2a000-0000-7000-8000-0000000000f1"
"""A request ID no row holds."""
WINNER = "01a2a000-0000-7000-8000-0000000000f2"
"""The request another transaction commits in a race (`test_a_request_that_loses_the_race_for_the_owner`)."""


def path(org: str, owner: str = OWNER) -> str:
    return f"/v1/orgs/{org}/github-owners/{owner}"


def confirm_path(owner: str = OWNER) -> str:
    return f"/v1/platform/github-owners/{owner}/confirm"


def confirming(request_id: str) -> dict[str, str]:
    """The body of a confirmation of the request `request_id`."""
    return {"request_id": request_id}


def rows(watch: Watch) -> list[tuple[Any, ...]]:
    return watch.desk.rows(
        "SELECT owner, org_id, confirmed_at IS NOT NULL, ended_at IS NOT NULL FROM hub.gh_owner_map"
        " ORDER BY requested_at, ended_at NULLS LAST"
    )


def test_an_admin_asks_an_operator_confirms_and_the_admin_ends(watch: Watch) -> None:
    org = watch.mine.id
    asked = watch.admin.browser.put(path(org, "Acme-GitHub"), json={})  # a login is taken in lower case
    assert asked.status_code == 200, asked.text
    request_id = asked.json()["id"]
    assert watch.desk.rows("SELECT id::text FROM hub.gh_owner_map") == [(request_id,)]
    assert asked.json() == {"id": request_id, "owner": OWNER, "org_id": org, "confirmed": False}
    again = watch.admin.browser.put(path(org), json={})  # the same request of the same organization
    assert again.json() == asked.json()
    assert rows(watch) == [(OWNER, UUID(org), False, False)]
    operator = admin(watch)
    confirmed = operator.browser.post(confirm_path(), json=confirming(request_id))
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json() == {"id": request_id, "owner": OWNER, "org_id": org, "confirmed": True}
    assert operator.browser.post(confirm_path(), json=confirming(request_id)).json() == confirmed.json()  # once
    ended = watch.admin.browser.delete(path(org))
    assert ended.status_code == 200, ended.text
    assert ended.json() == {"id": request_id, "owner": OWNER, "org_id": org, "confirmed": True, "ended": True}
    assert rows(watch) == [(OWNER, UUID(org), True, True)]
    assert [row[3] for row in audit_rows(watch.desk, "github_owner.request")] == [{"owner": OWNER, "confirmed": False}]
    assert [(row[1], row[3]) for row in audit_rows(watch.desk, "github_owner.confirm")] == [
        (UUID(operator.id), {"owner": OWNER, "confirmed": True})
    ]
    assert [row[3] for row in audit_rows(watch.desk, "github_owner.end")] == [{"owner": OWNER, "confirmed": True}]
    # ended, the owner may be asked for again, by another organization as well
    other = watch.other.founder.browser.put(path(watch.other.id), json={})
    assert other.status_code == 200, other.text
    assert other.json() == {"id": other.json()["id"], "owner": OWNER, "org_id": watch.other.id, "confirmed": False}
    assert other.json()["id"] != request_id


def test_a_confirmation_confirms_only_the_request_it_names(watch: Watch) -> None:
    """The operator verified the first organization's request; it ends, another organization asks for the same owner,
    and the operator's confirmation of the first request arrives late: it is `409 conflict` and confirms nothing, and
    only a confirmation that names the second request confirms it."""
    operator = admin(watch)
    first = watch.admin.browser.put(path(watch.mine.id), json={}).json()
    assert watch.admin.browser.delete(path(watch.mine.id)).status_code == 200
    second = watch.other.founder.browser.put(path(watch.other.id), json={}).json()
    late = operator.browser.post(confirm_path(), json=confirming(first["id"]))
    assert (late.status_code, late.json()["error"]) == (409, "conflict")
    assert rows(watch) == [(OWNER, UUID(watch.mine.id), False, True), (OWNER, UUID(watch.other.id), False, False)]
    assert audit_rows(watch.desk, "github_owner.confirm") == []
    confirmed = operator.browser.post(confirm_path(), json=confirming(second["id"]))
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json() == {**second, "confirmed": True}
    again = operator.browser.post(confirm_path(), json=confirming(first["id"]))  # a delayed retry of the first
    assert (again.status_code, again.json()["error"]) == (409, "conflict")


def test_one_open_request_or_mapping_per_owner(watch: Watch) -> None:
    assert watch.admin.browser.put(path(watch.mine.id), json={}).status_code == 200
    refused = watch.other.founder.browser.put(path(watch.other.id), json={})
    assert (refused.status_code, refused.json()["error"]) == (409, "conflict")
    # the other organization cannot end it either
    gone = watch.other.founder.browser.delete(path(watch.other.id))
    assert (gone.status_code, gone.json()["error"]) == (404, "not_found")
    assert rows(watch) == [(OWNER, UUID(watch.mine.id), False, False)]


@pytest.mark.parametrize("winner", ["same", "other", "ended"])
def test_a_request_that_loses_the_race_for_the_owner(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, winner: str
) -> None:
    """`owners.request` read no open row of the owner, and another, independent transaction (`Desk.execute`, its own
    connection, committed) opened one before this request's insert: the insert writes nothing (`ON CONFLICT ... DO
    NOTHING`) and the request reads the winner's row once more. The winner of the same organization is the same request
    (its answer, no audit row of this request); another organization's winner is `409 conflict`; a winner that ended
    before that read leaves nothing open, `409 conflict` as well. No case writes a row or an audit row of its own."""
    org = watch.other.id if winner == "other" else watch.mine.id
    real = owners._open
    reads: list[str] = []

    def racing(connection: Any, owner: str) -> owners.OwnerMap | None:
        reads.append(owner)
        if len(reads) == 1:  # the read before the other transaction's commit: it found nothing
            watch.desk.execute(
                "INSERT INTO hub.gh_owner_map (id, owner, org_id, requested_by, requested_at)"
                " VALUES (%s, %s, %s, %s, now())",
                UUID(WINNER),
                owner,
                UUID(org),
                UUID(watch.admin.id),
            )
            return None
        if winner == "ended":  # the winner ends before this request reads it again
            watch.desk.execute(
                "UPDATE hub.gh_owner_map SET ended_by = requested_by, ended_at = now() WHERE id = %s", UUID(WINNER)
            )
        return real(connection, owner)

    monkeypatch.setattr(owners, "_open", racing)
    lost = watch.admin.browser.put(path(watch.mine.id), json={})
    assert len(reads) == 2
    if winner == "same":
        assert lost.status_code == 200, lost.text
        assert lost.json() == {"id": WINNER, "owner": OWNER, "org_id": watch.mine.id, "confirmed": False}
    else:
        assert (lost.status_code, lost.json()["error"]) == (409, "conflict")
    assert rows(watch) == [(OWNER, UUID(org), False, winner == "ended")]
    assert audit_rows(watch.desk, "github_owner.request") == []


def test_only_an_admin_asks_only_an_operator_confirms(watch: Watch) -> None:
    org = watch.mine.id
    assert watch.member.browser.put(path(org), json={}).status_code == 403  # a member, no admin
    # an admin of another organization, to whom this one is unknown or forbidden
    assert watch.other.founder.browser.put(path(org), json={}).status_code in (403, 404)
    asked = watch.admin.browser.put(path(org), json={})
    assert asked.status_code == 200, asked.text
    refused = watch.admin.browser.post(confirm_path(), json=confirming(asked.json()["id"]))
    assert refused.status_code == 403  # the organization's admin
    assert watch.member.browser.delete(path(org)).status_code == 403
    assert rows(watch) == [(OWNER, UUID(org), False, False)]
    # an operator may end a request it does not confirm
    ended = admin(watch).browser.delete(path(org))
    assert ended.status_code == 200, ended.text
    assert ended.json()["confirmed"] is False


def test_a_confirm_without_a_request_and_a_malformed_owner(watch: Watch) -> None:
    operator = admin(watch)
    missing = operator.browser.post(confirm_path(), json=confirming(NO_REQUEST))
    assert (missing.status_code, missing.json()["error"]) == (404, "not_found")
    for body in ({}, {"request_id": "not-a-request"}, {"request_id": NO_REQUEST, "org": "x"}):  # its body's form
        refused = operator.browser.post(confirm_path(), json=body, extensions={"contract": False})
        assert refused.status_code in (400, 422), body
    assert watch.admin.browser.put(path(watch.mine.id, "-not-a-login"), json={}).status_code in (400, 422)
    assert watch.admin.browser.put(path(watch.mine.id, "a" * 40), json={}).status_code in (400, 422)
    assert rows(watch) == []


OWNER_MAP_OFF = Switches("local", frozenset(FEATURES) - {GITHUB_OWNER_MAP})


@pytest.mark.parametrize("switches", [OWNER_MAP_OFF], ids=["owner-map-off"])
def test_the_routes_do_not_exist_while_the_switch_is_off(watch: Watch) -> None:
    assert watch.admin.browser.put(path(watch.mine.id), json={}).status_code == 404
    assert admin(watch).browser.post(confirm_path(), json=confirming(NO_REQUEST)).status_code == 404
    assert watch.admin.browser.delete(path(watch.mine.id)).status_code == 404
    assert rows(watch) == []
