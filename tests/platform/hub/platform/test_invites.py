"""Platform invitations of inviters (03-api.md section 4.2, ADR-005, ADR-026): the right `platform:inviter` from the
platform log, create (idempotent, expiry bounds, ID conflicts), list (states, newest first) and revoke."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.events import paging, views
from agent_hub.platform import invites as platform_invites
from agent_hub.platform.invites import state_of
from tests.platform.hub.auth.authenticator import INVITES, new_invite
from tests.platform.hub.conftest import HubHarness, SignedClient
from tests.platform.hub.core.test_read_log_wait import audit_lock_held
from tests.platform.hub.events.explained import Explained, searches
from tests.platform.hub.platform.conftest import Platform, new_org


def new_invite_id() -> str:
    return new_invite().invite_id


def inviter(plat: Platform, hub: HubHarness) -> SignedClient:
    client = hub.browser()
    assert client.key is not None
    plat.append("role_grant", subject=str(client.key.principal.principal_id), role="inviter")
    return client


def create(
    client: SignedClient, hub: HubHarness, invite_id: str, hours: float = 72, pk_inv: str | None = None, **kwargs: Any
) -> Any:
    """`POST /v1/platform/invites` with the `pk_inv` of the remembered code (or the given key)."""
    expires = format_time(hub.clock() + timedelta(hours=hours))
    key = pk_inv or (INVITES[invite_id].pk_inv if invite_id in INVITES else new_invite().pk_inv)
    return client.post(
        "/v1/platform/invites",
        json={"invite_id": invite_id, "pk_inv": key, "kind": "user", "expires_at": expires},
        **kwargs,
    )


def test_the_list_pages_and_is_capped(plat: Platform, hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-086 section 2 (KOR-35): `before`/`limit` page newest first (ties by ID); without them at most
    `MAX_LISTED` with `truncated: true` when cut."""
    client = inviter(plat, hub)
    assert client.get("/v1/platform/invites", params={"limit": "3"}).json() == {
        "invites": [],
        "next_before": None,
        "total": 0,
    }
    older = new_invite_id()
    create(client, hub, older)
    hub.clock.advance(1)
    same = [new_invite_id() for _ in range(3)]
    for invite_id in same:
        create(client, hub, invite_id)
    order = [*sorted(same, reverse=True), older]
    first = client.get("/v1/platform/invites", params={"limit": "3"}).json()
    assert [item["invite_id"] for item in first["invites"]] == order[:3]
    rest = client.get("/v1/platform/invites", params={"before": first["next_before"]}).json()
    assert ([item["invite_id"] for item in rest["invites"]], rest["next_before"]) == (order[3:], None)
    assert (first["total"], rest["total"]) == (4, 4)  # every page names the hub's total of the list
    assert set(client.get("/v1/platform/invites").json()) == {"invites"}
    # the other way round, the ID deciding between those of one moment (LISTS-VIEWS)
    back = client.get("/v1/platform/invites", params={"sort": "oldest", "limit": "3"}).json()
    asked = {"sort": "oldest", "before": back["next_before"]}
    end = client.get("/v1/platform/invites", params=asked).json()
    assert [item["invite_id"] for item in (*back["invites"], *end["invites"])] == order[::-1]
    monkeypatch.setattr(platform_invites, "MAX_LISTED", 2)
    capped = client.get("/v1/platform/invites").json()
    assert ([item["invite_id"] for item in capped["invites"]], capped["truncated"]) == (order[:2], True)
    # the last one has more digits than Python converts
    refused = [("before", value) for value in ("", "x", b64u_encode(b"[" * 12000))]
    refused += [("limit", value) for value in ("", "0", "1" * 4301)]
    # the address takes no search text (LISTS-VIEWS)
    refused += [("sort", "state"), ("q", "x"), ("before", back["next_before"])]
    for name, value in refused:
        response = client.get("/v1/platform/invites", params={name: value}, extensions={"contract": False})
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    # a cursor of null is none: it would begin the list again. It is refused before any search statement
    made = searches(monkeypatch)
    for name, given in (("q", " "), ("sort", "state"), ("before", back["next_before"]), ("before", None)):
        body = {"q": "x", name: given}
        response = client.post("/v1/platform/invites/search", json=body, extensions={"contract": False})
        assert (response.status_code, response.json()["detail"], made) == (400, {"pointers": [f"/{name}"]}, [])
    assert client.post("/v1/platform/invites/search", json={"q": older}).status_code == 200
    assert len(made) == 1


def test_an_inviter_creates_lists_and_revokes(plat: Platform, hub: HubHarness) -> None:
    client = inviter(plat, hub)
    assert client.key is not None
    user = str(client.key.principal.principal_id)
    first = new_invite_id()
    response = create(client, hub, first)
    assert (response.status_code, response.json()) == (200, {"expires_at": "2026-11-24T12:00:00.123Z"})
    assert create(client, hub, first).json() == {"expires_at": "2026-11-24T12:00:00.123Z"}  # identical repeat
    hub.clock.advance(1)
    second = new_invite_id()
    create(client, hub, second, hours=1)
    listed = client.get("/v1/platform/invites").json()["invites"]
    assert [item["invite_id"] for item in listed] == [second, first]
    assert listed[1] == {
        "invite_id": first,
        "kind": "user",
        "state": "open",
        "created_by": user,
        "created_at": "2026-11-21T12:00:00.123Z",
        "expires_at": "2026-11-24T12:00:00.123Z",
        "registered": False,
        "used_at": None,
        "revoked_at": None,
    }
    assert client.post(f"/v1/platform/invites/{first}/revoke", json={}).json() == {}
    assert client.post(f"/v1/platform/invites/{first}/revoke", json={}).status_code == 200
    hub.clock.advance(3600)
    states = {item["invite_id"]: item["state"] for item in client.get("/v1/platform/invites").json()["invites"]}
    assert states == {first: "revoked", second: "expired"}
    actions = plat.query(
        "SELECT action, actor_id::text, target_id, detail FROM hub.audit WHERE action LIKE 'invite.%%'"
    )
    assert actions == [
        ("invite.create", user, first, {"invite_id": first, "kind": "user"}),
        ("invite.create", user, second, {"invite_id": second, "kind": "user"}),
        ("invite.revoke", user, first, {"invite_id": first, "kind": "user"}),
    ]
    hub.flush_read_log()
    # the same read twice in one window: one row and its repeat (ADR-063 section 3)
    assert plat.query("SELECT count(*) FROM hub.audit WHERE action = 'read.platform.invites'") == [(1,)]
    assert plat.query("SELECT detail->>'repeats' FROM hub.audit WHERE action = 'audit.repeat'") == [("1",)]


def test_operator_invitations_are_listed_and_used_ones_cannot_be_revoked(plat: Platform, hub: HubHarness) -> None:
    client = inviter(plat, hub)
    operator = plat.invite_user()
    with hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.invite SET registered_user = %s, registered_at = %s, used_at = %s WHERE id = %s",
            (plat.hub.keys.session().principal.principal_id, hub.clock(), hub.clock(), operator),
        )
    listed = client.get("/v1/platform/invites").json()["invites"]
    assert [(item["created_by"], item["state"], item["registered"]) for item in listed] == [(None, "used", True)]
    response = client.post(f"/v1/platform/invites/{operator}/revoke", json={})
    assert (response.status_code, response.json()["error"]) == (400, "invite_consumed")


def test_without_the_role_everything_is_forbidden(plat: Platform, hub: HubHarness) -> None:
    client = inviter(plat, hub)
    assert client.key is not None
    plat.append("role_revoke", subject=str(client.key.principal.principal_id), role="inviter")
    invite_id = new_invite_id()
    for response in (
        create(client, hub, invite_id),
        client.get("/v1/platform/invites"),
        client.post("/v1/platform/invites/search", json={"q": invite_id}),
        client.post(f"/v1/platform/invites/{invite_id}/revoke", json={}),
        create(hub.browser(), hub, invite_id),
    ):
        assert (response.status_code, response.json()["error"]) == (403, "forbidden")
    assert create(hub.device(), hub, invite_id).status_code == 403
    assert create(hub.anon, hub, invite_id).status_code == 401


def test_the_open_switch_lets_every_user_invite_with_their_own_list(plat: Platform, hub: HubHarness) -> None:
    """ADR-079 section 3: with `open_platform_invites` on, a user without the role creates invitations and lists and
    revokes only its own; the role still sees and revokes every invitation; switched off, the user is refused again."""
    holder = inviter(plat, hub)
    plat.append("platform_policy", name="open_platform_invites", on=True)
    alice, bob = hub.browser(), hub.browser()
    mine, theirs = new_invite_id(), new_invite_id()
    assert create(alice, hub, mine).status_code == 200
    hub.clock.advance(1)
    assert create(bob, hub, theirs).status_code == 200
    assert [item["invite_id"] for item in alice.get("/v1/platform/invites").json()["invites"]] == [mine]
    assert [item["invite_id"] for item in holder.get("/v1/platform/invites").json()["invites"]] == [theirs, mine]
    # the total counts what the caller may list: another user's invitation shows in no number either
    totals = [client.get("/v1/platform/invites", params={"limit": "1"}).json()["total"] for client in (alice, holder)]
    assert totals == [1, 2]
    # neither does a search or an order tell of another user's invitation (LISTS-VIEWS)
    for client, listed in ((alice, [mine]), (holder, [mine, theirs])):
        body = client.get("/v1/platform/invites", params={"sort": "oldest"}).json()
        assert ([item["invite_id"] for item in body["invites"]], body["next_before"]) == (listed, None)
        assert body["total"] == len(listed)
    for client, text, listed in ((alice, theirs, []), (alice, mine.lower(), [mine]), (holder, theirs, [theirs])):
        body = client.post("/v1/platform/invites/search", json={"q": text}).json()
        assert [item["invite_id"] for item in body["invites"]] == listed
        assert (body["next_before"], "total" in body) == (None, False)  # a search names no number (E-101)
    refused = alice.post(f"/v1/platform/invites/{theirs}/revoke", json={})
    assert (refused.status_code, refused.json()["error"]) == (404, "not_found")  # another user's invitation
    assert alice.post(f"/v1/platform/invites/{mine}/revoke", json={}).status_code == 200
    assert holder.post(f"/v1/platform/invites/{theirs}/revoke", json={}).status_code == 200
    plat.append("platform_policy", name="open_platform_invites", on=False)
    closed = create(alice, hub, new_invite_id())
    assert (closed.status_code, closed.json()["error"]) == (403, "forbidden")


def test_a_search_stores_no_text_and_never_waits_for_the_audit_lock(plat: Platform, hub: HubHarness) -> None:
    """LISTS-VIEWS: a search reads only, so its audit is the write log's row, which holds the route and never the text.
    While another transaction holds the audit lock that row waits for its place, and the answer for nothing."""
    client, text = inviter(plat, hub), "Jane Doe"
    with audit_lock_held(hub.pool):
        response = client.post("/v1/platform/invites/search", json={"q": text})
        assert (response.status_code, response.json()) == (200, {"invites": [], "next_before": None})
        [(route,)] = plat.query("SELECT detail->>'route' FROM hub.audit_read_wait WHERE action = 'request.write'")
        assert route == "/v1/platform/invites/search"
    hub.flush_read_log()
    for table in ("hub.audit", "hub.audit_read_wait"):
        assert plat.query(f"SELECT count(*) FROM {table} AS kept WHERE kept::text LIKE '%%{text}%%'") == [(0,)]


READ = re.compile(r"Scan (?:Backward )?using (\w+) on invite [^\n]*actual rows=(\d+)[^\n]*((?:\n(?!\s*->)[^\n]*)*)")
"""The scan of the invitations in a plan: its index, the rows it gave, and the lines that say how it found them."""


@pytest.mark.parametrize(("every", "index"), [(True, "invite_platform_order"), (False, "invite_platform_by_order")])
def test_a_search_reads_no_more_than_its_window(
    plat: Platform, hub: HubHarness, owner: psycopg.Connection[Any], every: bool, index: str
) -> None:
    """The bound of a search is one of the rows read, not only of those answered. Of 40,000 invitations of five users,
    half of them made at four moments, every page reads `SCAN`: the index gives exactly the rows behind the cursor (and
    of the user), in their order, so none is sorted and none read and thrown away, at the first page as at the last
    one. Nothing but the hub's own settings (`views.PINNED`) leads the planner there."""
    users = [hub.keys.session().principal.principal_id for _ in range(5)]
    now, source = hub.clock(), platform_invites.source(every)
    owner.execute(
        "INSERT INTO hub.invite (id, scope, kind, created_by, created_at, expires_at)"
        " SELECT translate(rtrim(encode(decode(md5(i::text), 'hex'), 'base64'), '='), '+/', '-_'), 'platform', 'user',"
        " (%(users)s::uuid[])[1 + i %% 5], %(now)s - CASE WHEN i %% 2 = 0 THEN i * interval '1 second'"
        " ELSE (i / 2 %% 4) * interval '3 hours' END, %(now)s + interval '1 day' FROM generate_series(1, 40000) AS i",
        {"users": users, "now": now},
    )
    owner.execute("ANALYZE hub.invite")
    values = {"user": users[0]}
    listed = 40_000 if every else 8_000
    for sort, way in ((views.NEWEST, "DESC"), (views.OLDEST, "ASC")):
        asked = views.view(sort, "no such ID")
        # behind the first page, in the middle, and where the last full window begins
        for place in (None, 200, listed // 2, listed - views.SCAN - 1):
            before = None
            if place is not None:
                row = owner.execute(
                    f"SELECT created_at, id FROM hub.invite WHERE {source.where} ORDER BY {source.order(way)}"
                    f" LIMIT 1 OFFSET {place}",
                    values,
                ).fetchone()
                assert row is not None
                before = paging.encode_cursor(row[0], f"{asked.mark}{row[1]}")
            window = views.window(asked, before, "200", platform_invites.MAX_LISTED)
            with hub.pool.connection() as connection:
                explained: Any = Explained(connection)
                page = views.read(explained, source, values, window, asked)
            assert (page.rows, page.last is None) == ([], False)
            [plan] = explained.plans
            [(used, rows, how)] = READ.findall(plan)
            assert (used, rows) == (index, str(views.SCAN)), plan
            assert ("ROW(created_at" in how) == (before is not None), plan
            assert ("created_by = " in how) == (not every), plan
            # the condition is the index's: no row is read and left out, and none is sorted
            assert "Filter" not in how, plan
            assert plan.count("Seq Scan") + plan.count("Bitmap") == 0, plan


def by_hours(client: SignedClient, invite_id: str, body: dict[str, Any], **kwargs: Any) -> Any:
    """`POST /v1/platform/invites` in the current form: the validity in hours, the hub sets the expiry."""
    key = INVITES[invite_id].pk_inv if invite_id in INVITES else new_invite().pk_inv
    sent = {"invite_id": invite_id, "pk_inv": key, "kind": "user", **body}
    return client.post("/v1/platform/invites", json=sent, **kwargs)


def test_the_hub_sets_the_expiry_from_the_hours(plat: Platform, hub: HubHarness) -> None:
    """03-api.md section 4.2: the hub sets `expires_at` = its own clock + `hours` (no client clock, no skew margin:
    720 h is the full 30 days) and answers it; an identical repeat later answers the stored expiry again, other hours
    for the same ID conflict."""
    client = inviter(plat, hub)
    invite_id = new_invite_id()
    response = by_hours(client, invite_id, {"hours": 720})
    expected = format_time(hub.clock() + timedelta(hours=720))
    assert (response.status_code, response.json()) == (200, {"expires_at": expected})
    hub.clock.advance(60)
    assert by_hours(client, invite_id, {"hours": 720}).json() == {"expires_at": expected}
    assert by_hours(client, invite_id, {"hours": 72}).json()["error"] == "id_conflict"
    listed = client.get("/v1/platform/invites").json()["invites"]
    assert [(item["invite_id"], item["expires_at"]) for item in listed] == [(invite_id, expected)]
    # exactly one of `hours` and `expires_at`
    for body in ({}, {"hours": 1, "expires_at": expected}):
        refused = by_hours(client, new_invite_id(), body, extensions={"contract": False})
        assert (refused.status_code, refused.json()) == (
            400,
            {"error": "request_invalid", "detail": {"pointers": ["/hours"]}},
        )
    for hours in (0, 721, "72", 1.5):
        refused = by_hours(client, new_invite_id(), {"hours": hours}, extensions={"contract": False})
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid"), hours


@pytest.mark.parametrize("hours", [-1, 0, 30 * 24 + 0.01])
def test_expiry_must_be_within_thirty_days(plat: Platform, hub: HubHarness, hours: float) -> None:
    response = create(inviter(plat, hub), hub, new_invite_id(), hours=hours)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/expires_at"]}},
    )


def test_an_existing_id_with_other_content_conflicts(plat: Platform, hub: HubHarness) -> None:
    client = inviter(plat, hub)
    invite_id = new_invite_id()
    create(client, hub, invite_id)
    assert create(client, hub, invite_id, hours=10).status_code == 409
    assert create(client, hub, invite_id, pk_inv=new_invite().pk_inv).status_code == 409
    assert create(client, hub, invite_id).status_code == 200
    other = inviter(plat, hub)
    assert create(other, hub, invite_id).json()["error"] == "id_conflict"
    org_invite = new_invite_id()
    with hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.invite (id, scope, kind, org_id, created_at, expires_at)"
            " VALUES (%s, 'org', 'user', %s, %s, %s)",
            (org_invite, new_org(hub), hub.clock(), hub.clock() + timedelta(days=1)),
        )
    assert create(client, hub, org_invite).json()["error"] == "id_conflict"
    assert client.post(f"/v1/platform/invites/{org_invite}/revoke", json={}).json()["error"] == "not_found"


def test_the_invitation_key_must_be_an_ed25519_public_key(plat: Platform, hub: HubHarness) -> None:
    """ADR-043: a key that can verify nothing would close the invitation for good; refused up front."""
    client = inviter(plat, hub)
    invite_id = new_invite_id()
    response = create(client, hub, invite_id, pk_inv=b64u_encode(bytes(32)))
    assert (response.status_code, response.json()) == (
        400,
        {"error": "params_invalid", "detail": {"pointers": ["/pk_inv"]}},
    )
    with hub.pool.connection() as connection:
        assert connection.execute("SELECT count(*) FROM hub.invite WHERE id = %s", (invite_id,)).fetchone() == (0,)


def test_the_stored_invitation_carries_the_key(plat: Platform, hub: HubHarness) -> None:
    found = new_invite()
    assert create(inviter(plat, hub), hub, found.invite_id).status_code == 200
    with hub.pool.connection() as connection:
        row = connection.execute("SELECT pk_inv FROM hub.invite WHERE id = %s", (found.invite_id,)).fetchone()
    assert row is not None
    assert b64u_encode(bytes(row[0])) == found.pk_inv


KEY = "AgAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


@pytest.mark.parametrize(
    "body",
    [
        {"invite_id": "short", "pk_inv": KEY, "kind": "user", "expires_at": "2026-11-22T12:00:00.000Z"},
        {
            "invite_id": "AAAAAAAAAAAAAAAAAAAAAA",
            "pk_inv": KEY,
            "kind": "device",
            "expires_at": "2026-11-22T12:00:00.000Z",
        },
        {"invite_id": "AAAAAAAAAAAAAAAAAAAAAA", "pk_inv": KEY, "kind": "user", "expires_at": "2026-11-22"},
        {
            "invite_id": "AAAAAAAAAAAAAAAAAAAAAA",
            "pk_inv": KEY,
            "kind": "user",
            "expires_at": "2026-11-22T12:00:00.000Z",
            "x": 1,
        },
        {"invite_id": "AAAAAAAAAAAAAAAAAAAAAA", "kind": "user", "expires_at": "2026-11-22T12:00:00.000Z"},
        {
            "invite_id": "AAAAAAAAAAAAAAAAAAAAAA",
            "pk_inv": "AA",
            "kind": "user",
            "expires_at": "2026-11-22T12:00:00.000Z",
        },
    ],
)
def test_malformed_requests_are_refused(plat: Platform, hub: HubHarness, body: dict[str, Any]) -> None:
    response = inviter(plat, hub).post("/v1/platform/invites", json=body, extensions={"contract": False})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_invitation_states_have_a_precedence() -> None:
    t = datetime(2026, 1, 1, tzinfo=UTC)
    assert state_of(t, t, t, t) == "used"
    assert state_of(None, t, t, t) == "revoked"
    assert state_of(None, None, t, t) == "expired"
    assert state_of(None, None, t + timedelta(seconds=1), t) == "open"
