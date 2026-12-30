"""U-HUB-orgs access: `GET /v1/orgs/{org}/access` (03-api.md section 4.3, ADR-1811), one member's entries of it page by
page and the number of the members.

An admin of the organization reads the accounts and access of its current user members: sign-in passkeys, active agent
pairings and valid browser sessions, the inactive items apart, the organization's devices by kind. Every response is
validated against `contracts/api/org-access.response.json` by the test client. The times of account-wide activity are
given only for the reader's own account; the registration of another account only when an invitation of this
organization registered it.

Every user of the harness (`World.user`) starts with one passkey and one valid browser session of it (the test
browser's own session, `KeyRing.session`).
"""

from __future__ import annotations

import secrets
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.events import ordered, views
from agent_hub.events.chosen import CHOSEN_MAX
from agent_hub.orgs import access, access_entries, access_totals, member_count
from tests.platform.hub.orgs.support import Actor, OrgDraft, World, insert_invite, new_id, new_invite_id
from tests.platform.hub.seeding import storing
from tests.platform.hub.walking import refused, walk

POINT = b"\x04" + bytes(64)


def org_with(world: World, *members: tuple[Actor, str]) -> OrgDraft:
    draft = world.public_org()
    for actor, role in members:
        world.join(draft, actor, role=role)
    return draft


NO_CONTRACT = {"contract": False}
"""A deliberately invalid request is not validated against its schema by the test client."""


def read(actor: Actor, org: str, query: str = "", *, valid: bool = True) -> Any:
    return actor.browser.get(f"/v1/orgs/{org}/access{query}", extensions={} if valid else NO_CONTRACT)


def ok(actor: Actor, org: str, query: str = "") -> dict[str, Any]:
    response = read(actor, org, query)
    assert response.status_code == 200, response.text
    return dict(response.json())


def run_job(world: World) -> int:
    """One pass of the job `orgs.access_totals` with the hub's pool and clock."""
    return access_totals.count_totals(SimpleNamespace(pool=world.hub.pool, clock=world.hub.clock))


def counted(world: World, actor: Actor, org: str) -> dict[str, Any]:
    """The first page after the job counted what that page asked for."""
    ok(actor, org)
    run_job(world)
    body = ok(actor, org)
    assert body["counting"] is False, body
    return body


def member(body: dict[str, Any], actor: Actor) -> dict[str, Any]:
    (found,) = [row for row in body["members"] if row["user_id"] == actor.id]
    return dict(found)


def execute(world: World, query: str, *params: object) -> None:
    with storing(world.hub.pool) as connection:
        connection.execute(query, params)


def add_passkey(world: World, actor: Actor, at: datetime, *, removed: bool = False) -> bytes:
    credential = secrets.token_bytes(16)
    execute(
        world,
        "INSERT INTO hub.passkey (credential_id, user_id, public_key, created_at, last_used_at, removed_at)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        credential,
        actor.id,
        POINT,
        at,
        at + timedelta(minutes=5),
        at + timedelta(minutes=10) if removed else None,
    )
    return credential


def add_session(
    world: World, actor: Actor, credential: bytes, started: datetime, expires: datetime, *, ended: bool = False
) -> None:
    execute(
        world,
        "INSERT INTO hub.browser_session (key_id, user_id, credential_id, public_key, statement, created_at,"
        " expires_at, ended_at) VALUES (%s, %s, %s, %s, 'test', %s, %s, %s)",
        "session." + secrets.token_hex(16),
        actor.id,
        credential,
        POINT,
        started,
        expires,
        started + timedelta(minutes=1) if ended else None,
    )


def add_agent(
    world: World, actor: Actor, state: str, at: datetime, *, remote: bool = False, hosted: bool = False
) -> None:
    sealed = state in ("confirmed", "active")
    execute(
        world,
        "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, bundle_ct, label_ct, claim_hash, created_at,"
        " expires_at, confirmed_at, claimed_at, last_used_at, revoked_at, remote, nonce, session_id, device_id,"
        " device_sig) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        uuid.uuid4(),
        actor.id,
        bytes(32),
        secrets.token_bytes(32),
        state,
        bytes(64) if sealed else None,
        bytes(64),
        bytes(32),
        at,
        at + timedelta(hours=1),
        at,
        at + timedelta(minutes=1) if state == "active" else None,
        at + timedelta(minutes=2) if state == "active" else None,
        at + timedelta(minutes=3) if state == "revoked" else None,
        remote,
        secrets.token_bytes(16) if remote else None,
        uuid.uuid4() if hosted else None,
        uuid.uuid4() if hosted else None,
        bytes(64) if hosted else None,
    )


def first_passkey(world: World, actor: Actor) -> bytes:
    ((credential,),) = world.rows("SELECT credential_id FROM hub.passkey WHERE user_id = %s", actor.id)
    return bytes(credential)


# --- rights -----------------------------------------------------------------------------------------------------------


def test_only_an_admin_of_the_organization_reads_it(world: World) -> None:
    plain, outsider = world.user(), world.user()
    draft = org_with(world, (plain, "member"))
    other = world.public_org(outsider)
    assert (read(plain, draft.id).status_code, read(plain, draft.id).json()) == (404, {"error": "not_found"})
    # an admin of another organization reads nothing of this one, and this one's admin nothing of the other
    assert read(outsider, draft.id).status_code == 404
    assert read(draft.founder, other.id).status_code == 404
    assert read(draft.founder, new_id()).status_code == 404
    assert read(draft.founder, "not-an-id", valid=False).status_code == 404
    # a refused reader asks the job for nothing
    assert world.rows("SELECT count(*) FROM hub.org_access_totals WHERE org_id = %s", draft.id) == [(0,)]
    assert ok(draft.founder, draft.id)["org_id"] == draft.id
    assert counted(world, outsider, other.id)["totals"]["accounts"] == {"total": 1, "admins": 1, "members": 0}


def test_an_admin_who_lost_the_role_or_left_reads_nothing_more(world: World) -> None:
    admin, leaving = world.user(), world.user()
    draft = org_with(world, (admin, "admin"), (leaving, "admin"))
    assert counted(world, admin, draft.id)["totals"]["accounts"] == {"total": 3, "admins": 3, "members": 0}
    founder = draft.founder
    draft.add("role", founder, subject=admin.id, role="member")
    draft.add("remove", founder, subject=leaving.id)
    draft.add("rotate", founder, scope="org", scope_id=draft.id, epoch=2)
    draft.add("rotate", founder, scope="wg", scope_id=draft.default_wg, epoch=2)
    readers = [founder, admin]
    wraps = draft.wraps(founder, "org", draft.id, 2, readers) + draft.wraps(founder, "wg", draft.default_wg, 2, readers)
    changed = draft.post(founder, wraps)
    assert changed.status_code == 200, changed.text
    assert read(admin, draft.id).status_code == 404
    assert read(leaving, draft.id).status_code == 404
    world.hub.clock.advance(access_totals.RECOUNT_SECONDS + 1)
    body = counted(world, draft.founder, draft.id)
    # a member who left is no account of the organization any more
    assert body["totals"]["accounts"] == {"total": 2, "admins": 1, "members": 1}
    assert {row["user_id"] for row in body["members"]} == {draft.founder.id, admin.id}
    assert member(body, admin)["role"] == "member"


def test_the_read_is_logged_and_changes_nothing(world: World) -> None:
    draft = org_with(world)
    before = world.rows("SELECT count(*) FROM hub.passkey")
    ok(draft.founder, draft.id)
    world.hub.flush_read_log()
    rows = world.rows("SELECT actor_id, org_id FROM hub.audit WHERE action = 'read.org.access'")
    assert rows == [(uuid.UUID(draft.founder.id), uuid.UUID(draft.id))]
    assert world.rows("SELECT count(*) FROM hub.passkey") == before


# --- counting ---------------------------------------------------------------------------------------------------------


def test_the_access_of_every_account_is_counted_once(world: World) -> None:
    now = world.hub.clock()
    rich, bare, gone = world.user(), world.user(), world.user()
    draft = org_with(world, (rich, "member"), (bare, "member"), (gone, "member"))
    # rich: a second passkey with two valid sessions, an ended and an expired one; a removed passkey whose session
    # still runs; an approval passkey; agents: local, remote and hosted active, one confirmed, one revoked
    second = add_passkey(world, rich, now - timedelta(days=3))
    add_session(world, rich, second, now - timedelta(hours=2), now + timedelta(days=30))
    add_session(world, rich, second, now - timedelta(hours=1), now + timedelta(days=30))
    add_session(world, rich, second, now - timedelta(hours=3), now + timedelta(days=30), ended=True)
    add_session(world, rich, second, now - timedelta(days=40), now - timedelta(days=10))
    removed = add_passkey(world, rich, now - timedelta(days=5), removed=True)
    add_session(world, rich, removed, now - timedelta(hours=1), now + timedelta(days=30))
    execute(
        world,
        "INSERT INTO hub.approval_passkey (credential_id, user_id, public_key, created_at) VALUES (%s, %s, %s, %s)",
        secrets.token_bytes(16),
        rich.id,
        POINT,
        now,
    )
    add_agent(world, rich, "active", now - timedelta(days=2))
    add_agent(world, rich, "active", now - timedelta(days=1), remote=True)
    add_agent(world, rich, "active", now - timedelta(hours=5), hosted=True)
    add_agent(world, rich, "confirmed", now - timedelta(hours=4))
    add_agent(world, rich, "revoked", now - timedelta(days=6), hosted=True)
    # bare: no access at all (the harness's passkey removed, its session ended)
    execute(world, "UPDATE hub.passkey SET removed_at = %s WHERE user_id = %s", now, bare.id)
    execute(world, "UPDATE hub.browser_session SET ended_at = %s WHERE user_id = %s", now, bare.id)
    # gone: a disabled account
    execute(world, "UPDATE hub.principal SET disabled_at = %s WHERE id = %s", now, gone.id)
    # a device of the organization and one of the platform: workspace devices, nobody's access
    device = world.device("org")
    world.join(draft, device)
    body = counted(world, draft.founder, draft.id)
    totals = body["totals"]
    assert totals["accounts"] == {"total": 3, "admins": 1, "members": 2}
    # founder 1 passkey + rich 2 passkeys; rich 3 active agents; sessions: founder 1 + rich (1 harness + 2)
    assert totals["access"] == {"permanent": 6, "passkeys": 3, "agents": 3, "sessions": 4}
    assert totals["inactive"] == {"passkeys": 2, "agents": 2}
    assert totals["devices"] == {"org": 1, "platform": 0}
    assert totals["as_of"] == format_time(now)
    assert len(body["members"]) == 4
    assert device.id not in {row["user_id"] for row in body["members"]}
    found = member(body, rich)
    assert found["counts"] == {"passkeys": 2, "agents": 3, "permanent": 5, "sessions": 3}
    assert found["inactive"] == {"passkeys": 1, "agents": 2}
    # numbered in the order they were set up: the second passkey is three days older than the harness's
    assert [(item["number"], item["sessions"], len(item["session_list"])) for item in found["passkeys"]] == [
        (1, 2, 2),
        (2, 1, 1),
    ]
    assert [item["kind"] for item in found["agents"]] == ["local", "remote", "hosted"]
    assert member(body, bare)["counts"] == {"passkeys": 0, "agents": 0, "permanent": 0, "sessions": 0}
    assert member(body, bare)["inactive"] == {"passkeys": 1, "agents": 0}
    disabled = member(body, gone)
    assert (disabled["enabled"], disabled["counts"], disabled["inactive"]) == (False, None, None)
    assert (found["sessions_unlisted"], disabled["sessions_unlisted"]) == (0, 0)
    assert (disabled["passkeys"], disabled["agents"]) == ([], [])


def test_an_account_of_an_agent_alone_counts_like_any_member(world: World) -> None:
    """Rule E-27 (ADR-071): an account without a passkey and without a browser session is a valid member; it counts
    once, with its agent as its permanent access."""
    now = world.hub.clock()
    alone = world.user()
    draft = org_with(world, (alone, "member"))
    execute(world, "DELETE FROM hub.browser_session WHERE user_id = %s", alone.id)
    execute(world, "DELETE FROM hub.passkey WHERE user_id = %s", alone.id)
    add_agent(world, alone, "active", now - timedelta(hours=1), remote=True)
    body = counted(world, draft.founder, draft.id)
    found = member(body, alone)
    assert found["counts"] == {"passkeys": 0, "agents": 1, "permanent": 1, "sessions": 0}
    assert (found["passkeys"], [item["kind"] for item in found["agents"]]) == ([], ["remote"])
    assert body["totals"]["accounts"]["total"] == 2
    assert body["totals"]["access"] == {"permanent": 2, "passkeys": 1, "agents": 1, "sessions": 1}


def test_nothing_identifies_a_key_a_session_or_a_pairing(world: World) -> None:
    now = world.hub.clock()
    other = world.user()
    draft = org_with(world, (other, "member"))
    add_agent(world, other, "active", now, remote=True)
    text = read(draft.founder, draft.id).text
    secrets_of = world.rows(
        "SELECT key_id FROM hub.browser_session UNION ALL SELECT id::text FROM hub.agent"
        " UNION ALL SELECT encode(credential_id, 'base64') FROM hub.passkey"
    )
    assert secrets_of
    for (value,) in secrets_of:
        assert str(value).rstrip("=") not in text
    assert "session." not in text


# --- privacy ----------------------------------------------------------------------------------------------------------


def test_the_times_of_another_account_stay_with_its_owner(world: World) -> None:
    now = world.hub.clock()
    other = world.user()
    draft = org_with(world, (other, "admin"))
    add_agent(world, other, "active", now - timedelta(days=1))
    add_agent(world, draft.founder, "active", now - timedelta(days=1))
    body = ok(draft.founder, draft.id)
    mine = member(body, draft.founder)
    assert (mine["own"], mine["restricted"]) == (True, [])
    assert mine["registered_at"] is not None
    assert mine["joined_at"] is not None
    (passkey,) = mine["passkeys"]
    assert passkey["created_at"] == format_time(now)
    assert passkey["session_list"][0]["expires_at"] == format_time(now + timedelta(hours=12))
    assert mine["agents"][0]["activated_at"] == format_time(now - timedelta(days=1) + timedelta(minutes=1))
    theirs = member(body, other)
    assert (theirs["own"], theirs["restricted"]) == (False, ["registered_at", "times"])
    assert theirs["registered_at"] is None
    assert theirs["joined_at"] is not None  # this organization's own fact
    (hidden,) = theirs["passkeys"]
    assert (hidden["created_at"], hidden["last_used_at"], hidden["sessions"]) == (None, None, 1)
    assert hidden["session_list"] == [{"started_at": None, "expires_at": None}]
    assert theirs["agents"] == [
        {"number": 1, "kind": "local", "created_at": None, "activated_at": None, "last_used_at": None}
    ]
    # the other admin sees its own times and the founder's withheld
    seen = ok(other, draft.id)
    assert member(seen, other)["agents"][0]["created_at"] is not None
    assert member(seen, draft.founder)["passkeys"][0]["created_at"] is None


def test_an_own_agent_never_used_has_no_last_use_and_nothing_withheld(world: World) -> None:
    """A null time of the own account is a time that does not exist (an agent never used), not a withheld one: the
    member names no restriction, so the client shows it as never used instead of private (ADR-1811 section 3)."""
    now = world.hub.clock()
    draft = org_with(world)
    add_agent(world, draft.founder, "active", now - timedelta(hours=1))
    execute(world, "UPDATE hub.agent SET last_used_at = NULL WHERE user_id = %s", draft.founder.id)
    mine = member(ok(draft.founder, draft.id), draft.founder)
    assert mine["restricted"] == []
    (agent,) = mine["agents"]
    assert agent["activated_at"] is not None
    assert agent["last_used_at"] is None


def test_the_registration_is_given_for_an_account_this_organization_invited(world: World) -> None:
    invited, elsewhere = world.user(), world.user()
    draft = org_with(world, (invited, "member"), (elsewhere, "member"))
    insert_invite(
        world.hub.pool, new_invite_id(), world.hub.clock(), scope="org", org_id=draft.id, registered_user=invited.id
    )
    other = world.public_org()
    insert_invite(
        world.hub.pool, new_invite_id(), world.hub.clock(), scope="org", org_id=other.id, registered_user=elsewhere.id
    )
    body = ok(draft.founder, draft.id)
    assert member(body, invited)["registered_at"] == format_time(world.hub.clock())
    assert member(body, invited)["restricted"] == ["times"]
    assert member(body, elsewhere)["registered_at"] is None
    assert member(body, elsewhere)["restricted"] == ["registered_at", "times"]


# --- paging -----------------------------------------------------------------------------------------------------------


def test_members_come_in_pages_with_the_totals_of_the_whole_organization(world: World) -> None:
    people = [world.user() for _ in range(4)]
    draft = org_with(world, *((person, "member") for person in people))
    counted(world, draft.founder, draft.id)
    first = ok(draft.founder, draft.id, "?limit=2")
    assert len(first["members"]) == 2
    assert first["totals"]["accounts"]["total"] == 5
    seen = [row["user_id"] for row in first["members"]]
    after = first["next_after"]
    while after is not None:
        page = ok(draft.founder, draft.id, f"?limit=2&after={after}")
        seen += [row["user_id"] for row in page["members"]]
        # the totals come with the first page only
        assert (page["totals"], page["counting"]) == (None, False)
        after = page["next_after"]
    assert seen == sorted({draft.founder.id, *(person.id for person in people)})
    assert ok(draft.founder, draft.id)["next_after"] is None


@pytest.mark.parametrize("query", ["?limit=0", "?limit=201", "?limit=x", "?after=nope", "?after=" + "0" * 32])
def test_a_malformed_page_is_refused(world: World, query: str) -> None:
    draft = org_with(world)
    response = read(draft.founder, draft.id, query, valid=False)
    assert response.status_code == 400
    assert response.json()["error"] == "request_invalid"


def test_the_listed_sessions_of_a_passkey_are_bounded_and_the_count_is_complete(world: World) -> None:
    now = world.hub.clock()
    draft = org_with(world)
    credential = first_passkey(world, draft.founder)
    for index in range(25):
        add_session(world, draft.founder, credential, now - timedelta(minutes=index + 1), now + timedelta(days=1))
    mine = member(ok(draft.founder, draft.id), draft.founder)
    (passkey,) = mine["passkeys"]
    assert (passkey["sessions"], len(passkey["session_list"])) == (26, 20)
    assert (mine["counts"]["sessions"], mine["sessions_unlisted"]) == (26, 6)
    starts = [item["started_at"] for item in passkey["session_list"]]
    assert starts == sorted(starts, reverse=True)


# --- the rows a page shows (contracts/changes/LISTS-MEMBERS.md) -------------------------------------------------------

ITEMS = ("passkeys", "agents", "sessions_unlisted")


def shown(*actors: Actor | str) -> str:
    return "?members=" + ",".join(actor if isinstance(actor, str) else actor.id for actor in actors)


def test_only_the_named_members_are_answered_with_the_totals_of_the_organization(world: World) -> None:
    people = [world.user() for _ in range(4)]
    draft = org_with(world, *((person, "member") for person in people))
    whole = counted(world, draft.founder, draft.id)
    page = ok(draft.founder, draft.id, shown(people[2], people[0], people[2]))
    named = sorted([people[0].id, people[2].id])
    assert [row["user_id"] for row in page["members"]] == named
    assert page["members"] == [row for row in whole["members"] if row["user_id"] in named]
    assert {key: value for key, value in page.items() if key != "members"} == {
        **{key: value for key, value in whole.items() if key != "members"},
        "total": 5,
    }
    assert (page["totals"]["accounts"]["total"], page["next_after"]) == (5, None)


def test_the_named_members_ask_for_the_totals_like_a_first_page(world: World) -> None:
    draft = org_with(world)
    first = ok(draft.founder, draft.id, shown(draft.founder))
    assert (first["totals"], first["counting"]) == (None, True)
    run_job(world)
    after = ok(draft.founder, draft.id, shown(draft.founder))
    assert (after["totals"]["accounts"]["total"], after["counting"]) == (1, False)


def test_an_id_that_names_no_current_member_is_left_out_whatever_it_names(world: World) -> None:
    """An account of another organization, one of nobody and one that left are answered alike: by nothing."""
    foreign, left, stays = world.user(), world.user(), world.user()
    other = org_with(world, (foreign, "member"))
    draft = org_with(world, (left, "member"), (stays, "member"))
    execute(
        world,
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
        draft.id,
        left.id,
    )
    for query in ("", "&detail=false"):
        unknown = [ok(draft.founder, draft.id, shown(actor) + query) for actor in (foreign, left, new_id(), other.id)]
        assert all(body == unknown[0] for body in unknown)
        assert unknown[0]["members"] == []
        mixed = ok(draft.founder, draft.id, shown(foreign, stays, left) + query)
        assert [row["user_id"] for row in mixed["members"]] == [stays.id]


def test_the_figures_alone_are_those_of_the_answer_with_the_items(world: World) -> None:
    """`detail=false`: the same members and figures, counted by the database, and none of the items."""
    now = world.hub.clock()
    busy, disabled = world.user(), world.user()
    draft = org_with(world, (busy, "member"), (disabled, "member"))
    second = add_passkey(world, busy, now - timedelta(days=2))
    gone = add_passkey(world, busy, now - timedelta(days=3), removed=True)
    add_session(world, busy, second, now - timedelta(hours=1), now + timedelta(days=1))
    add_session(world, busy, second, now - timedelta(hours=2), now + timedelta(days=1), ended=True)
    add_session(world, busy, second, now - timedelta(hours=3), now - timedelta(hours=1))
    add_session(world, busy, gone, now - timedelta(hours=4), now + timedelta(days=1))
    for state in ("active", "confirmed", "revoked"):
        add_agent(world, busy, state, now - timedelta(hours=1))
    execute(world, "UPDATE hub.principal SET disabled_at = %s WHERE id = %s", now, disabled.id)
    whole = counted(world, draft.founder, draft.id)
    without = {
        **whole,
        "members": [{key: value for key, value in row.items() if key not in ITEMS} for row in whole["members"]],
    }
    assert ok(draft.founder, draft.id, "?detail=false") == without
    row = member(ok(draft.founder, draft.id, shown(busy, disabled) + "&detail=false"), busy)
    assert row["counts"] == {"passkeys": 2, "agents": 1, "permanent": 3, "sessions": 2}
    assert row["inactive"] == {"passkeys": 1, "agents": 2}
    off = member(without, disabled)
    assert (off["enabled"], off["counts"], off["inactive"]) == (False, None, None)
    # the pages go on as with the items
    page = ok(draft.founder, draft.id, "?detail=false&limit=2")
    assert page["members"] == without["members"][:2]
    assert ok(draft.founder, draft.id, f"?detail=false&after={page['next_after']}")["members"] == without["members"][2:]


def test_a_page_of_figures_alone_holds_at_most_the_rows_a_list_shows(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert access.FIGURES_MAX == CHOSEN_MAX
    draft = org_with(world, *((world.user(), "member") for _ in range(2)))
    refused = read(draft.founder, draft.id, f"?detail=false&limit={access.FIGURES_MAX + 1}", valid=False)
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert len(ok(draft.founder, draft.id, f"?limit={access.FIGURES_MAX + 1}")["members"]) == 3
    # without `limit` the page is as large as the largest
    monkeypatch.setattr(access, "FIGURES_MAX", 2)
    page = ok(draft.founder, draft.id, "?detail=false")
    assert (len(page["members"]), page["next_after"]) == (2, page["members"][-1]["user_id"])


def test_only_an_admin_reads_the_named_members(world: World) -> None:
    plain, stranger = world.user(), world.user()
    draft = org_with(world, (plain, "member"))
    other = org_with(world, (stranger, "admin"))
    for actor in (plain, stranger, other.founder):
        answers = [read(actor, draft.id, query) for query in ("", shown(plain), shown(plain) + "&detail=false")]
        assert {(answer.status_code, answer.text) for answer in answers} == {(answers[0].status_code, answers[0].text)}
        assert answers[0].status_code in {403, 404}


@pytest.mark.parametrize(
    ("query", "pointer"),
    [
        ("?members=", "/members"),
        ("?members=nope", "/members"),
        ("?members=" + ",".join([str(uuid.UUID(int=0))] * 51), "/members"),
        (f"?members={uuid.UUID(int=0)}&limit=5", "/members"),
        (f"?members={uuid.UUID(int=0)}&after={uuid.UUID(int=0)}", "/members"),
        ("?detail=true", "/detail"),
        ("?detail=", "/detail"),
    ],
)
def test_malformed_members_or_detail_are_refused(world: World, query: str, pointer: str) -> None:
    draft = org_with(world)
    response = read(draft.founder, draft.id, query, valid=False)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": [pointer]}},
    )


# --- the totals of the job --------------------------------------------------------------------------------------------


def test_the_first_page_says_it_counts_until_the_job_counted(world: World) -> None:
    draft = org_with(world)
    first = ok(draft.founder, draft.id)
    assert (first["totals"], first["counting"]) == (None, True)
    (row,) = world.rows("SELECT requested_at, counted_at FROM hub.org_access_totals WHERE org_id = %s", draft.id)
    assert row == (world.hub.clock(), None)
    assert run_job(world) == 1
    body = ok(draft.founder, draft.id)
    assert body["counting"] is False
    assert body["totals"]["accounts"]["total"] == 1
    # fresh totals are not counted again; older ones are, and the page says so meanwhile with the stored ones
    assert run_job(world) == 0
    world.hub.clock.advance(access_totals.RECOUNT_SECONDS + 1)
    stale = ok(draft.founder, draft.id)
    assert (stale["counting"], stale["totals"]["as_of"]) == (True, body["totals"]["as_of"])
    assert run_job(world) == 1
    assert ok(draft.founder, draft.id)["totals"]["as_of"] == format_time(world.hub.clock())


def test_the_ask_is_renewed_at_most_once_a_minute_and_ends_after_its_window(world: World) -> None:
    draft = org_with(world)
    asked = world.hub.clock()
    ok(draft.founder, draft.id)
    world.hub.clock.advance(access_totals.REQUEST_SECONDS - 1)
    ok(draft.founder, draft.id)
    query = "SELECT requested_at FROM hub.org_access_totals WHERE org_id = %s"
    assert world.rows(query, draft.id) == [(asked,)]
    world.hub.clock.advance(2)
    ok(draft.founder, draft.id)
    assert world.rows(query, draft.id) == [(world.hub.clock(),)]
    # nobody looked for longer than the window: nothing is counted
    world.hub.clock.advance(access_totals.WINDOW_SECONDS + 1)
    assert run_job(world) == 0
    assert world.rows("SELECT counted_at FROM hub.org_access_totals WHERE org_id = %s", draft.id) == [(None,)]


def test_a_read_of_a_fresh_ask_neither_writes_nor_waits_for_the_row(world: World) -> None:
    """The row of a fresh ask stays the same version without a lock left on it, and a read answers while another
    transaction holds the row, as a step of the job does. A stale ask is renewed."""
    draft = org_with(world)
    whole = counted(world, draft.founder, draft.id)
    version = "SELECT ctid::text, xmin::text, xmax::text, requested_at FROM hub.org_access_totals WHERE org_id = %s"
    before = world.rows(version, draft.id)
    for query in ("", shown(draft.founder), "?detail=false"):
        assert ok(draft.founder, draft.id, query)["totals"] == whole["totals"]
    assert world.rows(version, draft.id) == before
    with world.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.org_access_totals WHERE org_id = %s FOR UPDATE", (draft.id,))
        assert ok(draft.founder, draft.id)["totals"] == whole["totals"]
    world.hub.clock.advance(access_totals.REQUEST_SECONDS + 1)
    ok(draft.founder, draft.id)
    ((*_, renewed),) = world.rows(version, draft.id)
    assert renewed == world.hub.clock()


def test_two_readers_of_a_stale_ask_renew_it_once_and_keep_the_totals(world: World) -> None:
    """Both find the ask stale; the second waits for the first's commit and then leaves the row as it is."""
    draft = org_with(world)
    whole = counted(world, draft.founder, draft.id)
    org, first = uuid.UUID(draft.id), world.hub.clock() + timedelta(seconds=access_totals.REQUEST_SECONDS + 1)
    second = first + timedelta(seconds=1)

    def ask() -> None:
        with world.hub.pool.connection() as connection, connection.transaction():
            access_totals.request(connection, org, second)

    with ThreadPoolExecutor(1) as pool:
        with world.hub.pool.connection() as connection, connection.transaction():
            access_totals.request(connection, org, first)
            other = pool.submit(ask)
            with pytest.raises(TimeoutError):  # it waits for the row
                other.result(timeout=0.05)
        other.result(timeout=10)
    assert world.rows("SELECT requested_at FROM hub.org_access_totals WHERE org_id = %s", draft.id) == [(first,)]
    assert ok(draft.founder, draft.id)["totals"] == whole["totals"]


def test_the_job_counts_in_steps_and_holds_the_moment_of_its_first_step(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    people = [world.user() for _ in range(4)]
    draft = org_with(world, *((person, "member") for person in people))
    monkeypatch.setattr(access_totals, "STEP_MEMBERS", 2)
    ok(draft.founder, draft.id)
    started = world.hub.clock()
    org = uuid.UUID(draft.id)
    with world.hub.pool.connection() as connection:
        assert access_totals.count_step(connection, org, started) is True
        (row,) = world.rows("SELECT run_at, run_counts, counted_at FROM hub.org_access_totals WHERE org_id = %s", org)
        assert (row[0], row[1][0], row[2]) == (started, 2, None)
        # the next steps count the rest with the first step's moment: a session valid then counts
        later = started + timedelta(hours=13)
        assert access_totals.count_step(connection, org, later) is True
        assert access_totals.count_step(connection, org, later) is False
    body = ok(draft.founder, draft.id)
    assert body["totals"]["accounts"]["total"] == 5
    assert body["totals"]["access"]["sessions"] == 5
    assert body["totals"]["as_of"] == format_time(started)
    assert world.rows("SELECT run_at FROM hub.org_access_totals WHERE org_id = %s", org) == [(None,)]


def test_a_page_of_disabled_accounts_reads_no_credential(world: World) -> None:
    """A page whose members are all disabled lists them without figures and reads no passkey, session or agent."""
    gone = world.user()
    draft = org_with(world, (gone, "member"))
    now = world.hub.clock()
    execute(world, "UPDATE hub.principal SET disabled_at = %s WHERE id = %s", now, gone.id)
    ordered = sorted([draft.founder.id, gone.id])
    after = ordered[0] if ordered[1] == gone.id else None
    query = "?limit=1" + ("" if after is None else f"&after={after}")
    page = ok(draft.founder, draft.id, query)
    (only,) = page["members"]
    assert (only["user_id"], only["enabled"], only["counts"]) == (gone.id, False, None)


def test_the_stored_totals_of_an_organization_nobody_asked_for_are_none_and_due(world: World) -> None:
    with world.hub.pool.connection() as connection:
        assert access_totals.read(connection, uuid.uuid4(), world.hub.clock()) == (None, True)


def test_a_step_waits_for_nothing_another_process_holds(world: World) -> None:
    draft = org_with(world)
    ok(draft.founder, draft.id)
    org = uuid.UUID(draft.id)
    with world.hub.pool.connection() as holder, holder.transaction():
        holder.execute(
            "SELECT pg_catalog.pg_advisory_xact_lock(%s, pg_catalog.hashtext(%s))",
            (access_totals.ACCESS_LOCK, draft.id),
        )
        with world.hub.pool.connection() as connection:
            assert access_totals.count_step(connection, org, world.hub.clock()) is False
    with world.hub.pool.connection() as connection:
        # an organization nobody asked for has no row: nothing to count
        assert access_totals.count_step(connection, uuid.uuid4(), world.hub.clock()) is False
        assert access_totals.count_step(connection, org, world.hub.clock()) is False
    assert ok(draft.founder, draft.id)["totals"]["accounts"]["total"] == 1


def test_a_page_names_the_number_of_the_members(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """`total` comes with every page and with the named members, a disabled member included, and says "more than the
    bound" beyond it; without a parameter the answer stays as before."""
    people = [world.user() for _ in range(3)]
    draft = org_with(world, *((person, "member") for person in people))
    execute(world, "UPDATE hub.principal SET disabled_at = %s WHERE id = %s", world.hub.clock(), people[0].id)
    assert "total" not in ok(draft.founder, draft.id)
    first = ok(draft.founder, draft.id, "?limit=3")
    assert (len(first["members"]), first["total"]) == (3, 4)
    last = ok(draft.founder, draft.id, f"?limit=3&after={first['next_after']}")
    assert (len(last["members"]), last["total"], last["next_after"]) == (1, 4, None)
    assert ok(draft.founder, draft.id, shown(people[1]))["total"] == 4
    monkeypatch.setattr(access, "TOTAL_MAX", 2)
    assert ok(draft.founder, draft.id, "?limit=1")["total"] == 3  # more than 2


# --- one kind of a member's access, page by page (contracts/changes/LISTS-ADMIN.md) -----------------------------------


def entries_path(org: str, actor: Actor) -> str:
    return f"/v1/orgs/{org}/access/{actor.id}/entries"


def test_every_list_of_a_member_comes_whole_in_pages(world: World) -> None:
    """The pages of a kind have together what the answer in one piece names, in its order and with its numbers; a
    removed passkey, its session, an ended session and a revoked agent are in none of them."""
    draft = world.public_org()
    admin, now = draft.founder, world.hub.clock()
    keys = [first_passkey(world, admin)] + [add_passkey(world, admin, now - timedelta(days=n)) for n in range(1, 4)]
    gone = add_passkey(world, admin, now - timedelta(days=9), removed=True)
    for number, key in enumerate([*keys, gone]):
        add_session(world, admin, key, now - timedelta(minutes=number + 1), now + timedelta(hours=1))
        add_session(world, admin, key, now - timedelta(minutes=30), now + timedelta(hours=1), ended=True)
    for number in range(3):
        add_agent(world, admin, "active", now - timedelta(days=number), remote=number == 1)
    add_agent(world, admin, "revoked", now)
    whole = member(ok(admin, draft.id), admin)
    path = entries_path(draft.id, admin)
    passkeys, totals = walk(admin.browser, path, "entries", limit=2, kind="passkey")
    assert totals == {4}
    named = [{key: value for key, value in row.items() if key != "session_list"} for row in whole["passkeys"]]
    assert passkeys == named
    agents, totals = walk(admin.browser, path, "entries", limit=2, kind="agent")
    assert (agents, totals) == (whole["agents"], {3})
    sessions, totals = walk(admin.browser, path, "entries", limit=2, kind="session")
    listed = [{"passkey": row["number"], **session} for row in whole["passkeys"] for session in row["session_list"]]
    assert totals == {whole["counts"]["sessions"]}
    assert sessions == sorted(listed, key=lambda row: str(row["started_at"]), reverse=True)


def test_both_orders_of_every_list_are_the_same_rows(world: World) -> None:
    """LISTS-VIEWS-ACCOUNT: `sort` turns the places of a kind round, without it each kind keeps its own order; a cursor
    belongs to its order, and one of the other order to its kind as well."""
    draft = world.public_org()
    admin, now = draft.founder, world.hub.clock()
    keys = [first_passkey(world, admin)] + [add_passkey(world, admin, now - timedelta(days=n)) for n in range(1, 4)]
    for number, key in enumerate(keys):
        add_session(world, admin, key, now - timedelta(minutes=number + 1), now + timedelta(hours=1))
        add_agent(world, admin, "active", now - timedelta(days=number))
    path = entries_path(draft.id, admin)
    for kind in access_entries.KINDS:
        own, other = (views.NEWEST, views.OLDEST) if kind == access_entries.SESSION else (views.OLDEST, views.NEWEST)
        listed, totals = walk(admin.browser, path, "entries", limit=50, kind=kind)
        started = "started_at" if kind == access_entries.SESSION else "created_at"
        times = [row[started] for row in listed]
        assert times == sorted(times, reverse=own == views.NEWEST)
        for limit in (1, 3):
            assert walk(admin.browser, path, "entries", limit=limit, kind=kind, sort=own) == (listed, totals)
            assert walk(admin.browser, path, "entries", limit=limit, kind=kind, sort=other) == (listed[::-1], totals)
        cursors = {
            sort: admin.browser.get(path, params={"kind": kind, "sort": sort, "limit": "1"}).json()["next_before"]
            for sort in views.SORTS
        }
        assert refused(admin.browser, path, kind=kind, sort=own, before=cursors[other]) == ["/before"]
        assert refused(admin.browser, path, kind=kind, sort=other, before=cursors[own]) == ["/before"]
        # the cursor of the own order is the one of a request without an order
        first = admin.browser.get(path, params={"kind": kind, "limit": "1"}).json()
        assert first["next_before"] == cursors[own]
        # a cursor of the right shape with a place of the list: the names beside the place alone decide
        place, _named = ordered.parsed(cursors[other], (int, str))
        assert ordered.cursor((place, f"{kind} {other}")) == cursors[other]
        wrong = [f"{kind} {own}", other, "", *(f"{one} {other}" for one in access_entries.KINDS if one != kind)]
        for mark in wrong:
            crossed = ordered.cursor((place, mark))
            assert refused(admin.browser, path, kind=kind, sort=other, before=crossed) == ["/before"], mark


def test_no_order_tells_of_a_time_that_is_withheld(world: World) -> None:
    """The times of another member are withheld, so no order names one, neither for that member nor for anybody: the
    order by the beginning is the order of the numbers, which the answer shows."""
    person = world.user()
    draft = org_with(world, (person, "member"))
    now = world.hub.clock()
    for number in range(3):
        add_agent(world, person, "active", now - timedelta(days=number))
    for reader, member_read in ((draft.founder, person), (draft.founder, draft.founder)):
        for kind in access_entries.KINDS:
            for sort in ("last_used_at", "expires_at", "activated_at", "created_at", "sessions", ""):
                path = entries_path(draft.id, member_read)
                assert refused(reader.browser, path, kind=kind, sort=sort) == ["/sort"]
    path = entries_path(draft.id, person)
    for sort, numbers in ((views.OLDEST, [1, 2, 3]), (views.NEWEST, [3, 2, 1])):
        rows, _ = walk(draft.founder.browser, path, "entries", limit=2, kind="agent", sort=sort)
        assert [row["number"] for row in rows] == numbers
        assert all(value is None for row in rows for name, value in row.items() if name.endswith("_at"))
    for sort in views.SORTS:  # the right is asked for whatever the order
        response = person.browser.get(path, params={"kind": "agent", "sort": sort})
        assert (response.status_code, response.json()["error"]) == (404, "not_found")


def test_a_session_that_starts_between_two_pages_moves_no_other(world: World) -> None:
    draft = world.public_org()
    admin, now = draft.founder, world.hub.clock()
    key = first_passkey(world, admin)
    for number in range(1, 4):
        add_session(world, admin, key, now - timedelta(minutes=number), now + timedelta(hours=1))
    path = entries_path(draft.id, admin)
    expected, _ = walk(admin.browser, path, "entries", limit=50, kind="session")
    first = admin.browser.get(path, params={"kind": "session", "limit": "2"}).json()
    add_session(world, admin, key, now + timedelta(seconds=5), now + timedelta(hours=1))
    rest = admin.browser.get(path, params={"kind": "session", "before": first["next_before"]}).json()
    assert first["entries"] + rest["entries"] == expected
    assert (first["total"], rest["total"]) == (4, 5)


def test_the_entries_of_another_member_carry_no_time_and_no_id(world: World) -> None:
    person = world.user()
    draft = org_with(world, (person, "member"))
    add_agent(world, person, "active", world.hub.clock())
    key = first_passkey(world, person)
    for kind in access_entries.KINDS:
        response = draft.founder.browser.get(entries_path(draft.id, person), params={"kind": kind})
        body = response.json()
        assert (body["restricted"], body["total"], len(body["entries"])) == (["times"], 1, 1)
        assert all(value is None for name, value in body["entries"][0].items() if name.endswith("_at"))
        assert b64u_encode(key) not in response.text


def test_a_disabled_account_has_no_entries(world: World) -> None:
    person = world.user()
    draft = org_with(world, (person, "member"))
    execute(world, "UPDATE hub.principal SET disabled_at = %s WHERE id = %s", world.hub.clock(), person.id)
    for kind in access_entries.KINDS:
        body = draft.founder.browser.get(entries_path(draft.id, person), params={"kind": kind}).json()
        assert (body["entries"], body["next_before"], body["total"]) == ([], None, 0)


def test_only_an_admin_reads_the_entries_and_only_of_a_current_member(world: World) -> None:
    """A member, a stranger, an admin of another organization and a person who left are `404 not_found`, and so is the
    entry list of a person of another organization."""
    person, left, stranger = world.user(), world.user(), world.user()
    draft = org_with(world, (person, "member"), (left, "member"))
    other = world.public_org()
    execute(
        world,
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
        draft.id,
        left.id,
    )
    query = {"kind": "passkey"}
    assert draft.founder.browser.get(entries_path(draft.id, person), params=query).status_code == 200
    for reader in (person, left, stranger, other.founder):
        response = reader.browser.get(entries_path(draft.id, person), params=query)
        assert (response.status_code, response.json()["error"]) == (404, "not_found")
    for absent in (left, stranger, other.founder):
        response = draft.founder.browser.get(entries_path(draft.id, absent), params=query)
        assert (response.status_code, response.json()["error"]) == (404, "not_found")


def test_a_malformed_request_for_entries_is_refused(world: World) -> None:
    draft = world.public_org()
    path, browser = entries_path(draft.id, draft.founder), draft.founder.browser
    assert refused(browser, path) == ["/kind"]
    assert refused(browser, path, kind="device") == ["/kind"]
    assert refused(browser, path, kind="agent", limit="201") == ["/limit"]
    for cursor in ("x", ordered.cursor((0,)), ordered.cursor((2**60,)), ordered.cursor(("1",))):
        assert refused(browser, path, kind="agent", before=cursor) == ["/before"]


# --- the number of the members ----------------------------------------------------------------------------------------


def test_every_member_reads_the_number_of_the_members(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A disabled member counts and one who left does not; nobody outside reads it; beyond the bound the number of the
    admins is not known."""
    second, plain, disabled, left, stranger = (world.user() for _ in range(5))
    draft = org_with(world, (second, "admin"), (plain, "member"), (disabled, "member"), (left, "member"))
    execute(world, "UPDATE hub.principal SET disabled_at = %s WHERE id = %s", world.hub.clock(), disabled.id)
    execute(
        world,
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
        draft.id,
        left.id,
    )
    path = f"/v1/orgs/{draft.id}/members/count"
    for reader in (draft.founder, plain):
        assert reader.browser.get(path).json() == {"total": 4, "admins": 2, "members": 2}
    for reader in (left, stranger, world.public_org().founder):
        assert reader.browser.get(path).status_code == 404
    monkeypatch.setattr(member_count, "TOTAL_MAX", 2)
    assert plain.browser.get(path).json() == {"total": 3, "admins": None, "members": None}
