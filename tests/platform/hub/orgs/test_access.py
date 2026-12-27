"""U-HUB-orgs access: `GET /v1/orgs/{org}/access` (03-api.md section 4.3, ADR-1811).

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
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.orgs import access_totals
from tests.platform.hub.orgs.support import Actor, OrgDraft, World, insert_invite, new_id, new_invite_id
from tests.platform.hub.seeding import storing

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
