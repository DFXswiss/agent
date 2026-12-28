"""U-HUB-orgs unique name: `PUT /v1/orgs/{org}/unique-name` and the names in `GET /v1/me` (03-api.md sections 4.1 and
4.3, ADR-2813).

The form of a name; a name belongs to one organization for ever, also when two take it at once; who may set it, also
when the right ends while a change waits for another one; the former names, the way back to an own one and the limit;
the audit row; the frame `org`; what the reads of the names answer; and that a change and `GET /v1/me` wait neither for
an append to the organization's log nor for the audit lock.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any, LiteralString

import psycopg
import pytest

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK, verify_chain
from agent_hub.errors import HubError
from agent_hub.orgs import unique_name
from agent_hub.stream import publish
from tests.platform.hub.agents.support import agent_client
from tests.platform.hub.conftest import SignedClient
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.orgs.support import Actor, OrgDraft, World, new_id
from tests.platform.hub.seeding import NO_DISK_WAIT, storing

Json = dict[str, Any]
NO_CONTRACT = {"contract": False}
"""A deliberately invalid request is not validated against its schema by the test client."""
CURRENT = "INSERT INTO hub.org_current_name (org_id, unique_name, set_by, set_at) VALUES (%s, %s, %s, %s)"
UUID_TEXT = "01930001-0000-7000-8000-000000000001"


def put(client: SignedClient, org: str, name: Any, status: int = 200) -> Json:
    response = client.put(
        f"/v1/orgs/{org}/unique-name", json={"unique_name": name}, extensions={} if status == 200 else NO_CONTRACT
    )
    assert response.status_code == status, response.text
    return dict(response.json())


def names(client: SignedClient) -> dict[str, tuple[str | None, list[str]]]:
    """The names of the caller's organizations as `GET /v1/me` gives them."""
    response = client.get("/v1/me")
    assert response.status_code == 200, response.text
    return {org["org_id"]: (org["unique_name"], org["former_names"]) for org in response.json()["orgs"]}


def audited(world: World) -> list[tuple[str, Json]]:
    rows = world.rows("SELECT actor_id, detail FROM hub.audit WHERE action = 'org.unique_name' ORDER BY seq")
    return [(str(actor), dict(detail)) for actor, detail in rows]


def registered(world: World) -> list[tuple[str, str]]:
    rows = world.rows("SELECT name, org_id FROM hub.org_unique_name ORDER BY name")
    return [(name, str(org)) for name, org in rows]


@contextmanager
def held(world: World, org: str, *, row: bool, audit: bool) -> Iterator[None]:
    """Another transaction holds the organization's row as an append to its log does, the global audit lock, or both as
    an append does before its commit."""
    with storing(world.hub.pool) as connection:
        if row:
            connection.execute("SELECT 1 FROM hub.org WHERE id = %s FOR UPDATE", (org,))
        if audit:
            connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        yield


def frames(published: publish.MemoryPublisher) -> list[Any]:
    return [item for item in published.items() if item.frame == "org"]


def leave(world: World, draft: OrgDraft, person: Actor) -> None:
    """The membership ends in the projection, as a `remove` entry of the log writes it."""
    with storing(world.hub.pool) as connection:
        connection.execute(
            "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
            (draft.id, person.id),
        )


@pytest.fixture
def draft(world: World) -> OrgDraft:
    return world.public_org()


# --- the form -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("dfx", "dfx"),
        ("DFX", "dfx"),
        ("Dfx-Swiss-2", "dfx-swiss-2"),
        ("a1", "a1"),  # 2 characters
        ("7-eleven", "7-eleven"),
        ("a--b", "a--b"),
        ("a" * 40, "a" * 40),
        (UUID_TEXT + "0", UUID_TEXT + "0"),  # one character more than an ID
        ("g" + UUID_TEXT[1:], "g" + UUID_TEXT[1:]),  # not hexadecimal
        (UUID_TEXT.replace("-", ""), UUID_TEXT.replace("-", "")),
    ],
)
def test_a_name_in_the_form_is_stored_in_lower_case(given: str, stored: str) -> None:
    assert unique_name.normalized(given) == stored


@pytest.mark.parametrize(
    "given",
    [
        "",
        "a",
        "a" * 41,
        "-dfx",
        "dfx-",
        "--",
        " dfx",
        "dfx ",
        "dfx\n",
        "d\nfx",
        "dfx\x00",
        "d_x",
        "d.x",
        "d/x",
        "d%20x",
        "zürich",
        "ZÜRICH",
        "\u212aelvin",  # the Kelvin sign, which `str.lower` turns into a k
        "\u0131stanbul",
        "\uff44\uff46\uff58",  # full-width letters
        "١٢٣",  # digits outside ASCII
        UUID_TEXT,
        UUID_TEXT.upper(),
        "00000000-0000-0000-0000-000000000000",
    ],
)
def test_a_text_out_of_form_is_refused_and_never_repaired(given: str) -> None:
    with pytest.raises(HubError) as refused:
        unique_name.normalized(given)
    assert (refused.value.code, refused.value.detail) == ("params_invalid", {"pointers": ["/unique_name"]})


def test_the_route_refuses_what_is_out_of_form(world: World, draft: OrgDraft) -> None:
    admin = draft.founder.browser
    for name in ("x", "dfx\n", UUID_TEXT):
        assert put(admin, draft.id, name, 400) == {
            "error": "params_invalid",
            "detail": {"pointers": ["/unique_name"]},
        }
    for body in ({}, {"unique_name": 7}, {"unique_name": "dfx", "more": 1}):
        response = admin.put(f"/v1/orgs/{draft.id}/unique-name", json=body, extensions=NO_CONTRACT)
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert (registered(world), audited(world)) == ([], [])


@pytest.mark.parametrize("name", ["DFX", "a", "a" * 41, "-a", "a-", "a_b", "dfx\n", UUID_TEXT])
def test_the_database_refuses_a_text_out_of_form_as_well(world: World, draft: OrgDraft, name: str) -> None:
    with world.hub.pool.connection() as connection:
        with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
            connection.execute(unique_name._TAKE, (name, draft.id, draft.founder.id, world.hub.clock()))
        with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
            connection.execute(CURRENT, (draft.id, name, draft.founder.id, world.hub.clock()))


# --- setting, changing, removing ----------------------------------------------------------------------------------


def test_an_admin_sets_changes_and_removes_the_name(
    world: World, draft: OrgDraft, published: publish.MemoryPublisher
) -> None:
    admin, org = draft.founder, draft.id
    assert names(admin.browser) == {org: (None, [])}
    assert put(admin.browser, org, "DFX") == {"org_id": org, "unique_name": "dfx", "former_names": []}
    assert names(admin.browser) == {org: ("dfx", [])}
    world.hub.clock.advance(1)
    changed = {"org_id": org, "unique_name": "dfx-swiss", "former_names": ["dfx"]}
    assert put(admin.browser, org, "dfx-swiss") == changed
    world.hub.clock.advance(1)
    assert put(admin.browser, org, "acme")["former_names"] == ["dfx-swiss", "dfx"]  # the newest first
    # a removed name stays the organization's: links with it still lead there
    removed = {"org_id": org, "unique_name": None, "former_names": ["acme", "dfx-swiss", "dfx"]}
    assert put(admin.browser, org, None) == removed
    assert names(admin.browser) == {org: (None, ["acme", "dfx-swiss", "dfx"])}
    # back to a former name of its own: no new row, and it is no former name any more
    assert put(admin.browser, org, "dfx") == {
        "org_id": org,
        "unique_name": "dfx",
        "former_names": ["acme", "dfx-swiss"],
    }
    assert registered(world) == [("acme", org), ("dfx", org), ("dfx-swiss", org)]
    assert audited(world) == [
        (admin.id, {"before": None, "after": "dfx"}),
        (admin.id, {"before": "dfx", "after": "dfx-swiss"}),
        (admin.id, {"before": "dfx-swiss", "after": "acme"}),
        (admin.id, {"before": "acme", "after": None}),
        (admin.id, {"before": None, "after": "dfx"}),
    ]
    sent = frames(published)
    assert [(item.audience, item.data) for item in sent] == [
        (publish.Audience("org", uuid.UUID(org)), {"org_id": org})
    ] * 5


def test_the_same_name_again_changes_nothing(world: World, draft: OrgDraft, published: publish.MemoryPublisher) -> None:
    admin = draft.founder.browser
    without = put(admin, draft.id, None)  # there was none
    assert without == {"org_id": draft.id, "unique_name": None, "former_names": []}
    assert (audited(world), frames(published)) == ([], [])
    assert world.rows("SELECT count(*) FROM hub.org_current_name") == [(0,)]
    first = put(admin, draft.id, "dfx")
    assert put(admin, draft.id, "dfx") == first
    assert put(admin, draft.id, "Dfx") == first
    assert (len(audited(world)), len(frames(published))) == (1, 1)


def test_the_name_before_a_change_stays_in_the_history(world: World, draft: OrgDraft) -> None:
    for name in ("dfx", "acme", None):
        put(draft.founder.browser, draft.id, name)
    kept = "SELECT count(*) FROM hub.row_history WHERE table_name = 'org_current_name'"
    assert world.rows(kept) == [(3,)]  # the row before the first name, and the two names


def test_a_name_stays_with_its_first_organization_for_ever(world: World, draft: OrgDraft) -> None:
    other = world.public_org()
    taken = {"error": "conflict", "detail": {"reason": "name_taken"}}
    put(draft.founder.browser, draft.id, "dfx")
    assert put(other.founder.browser, other.id, "DFX", 409) == taken  # the current name of another
    put(draft.founder.browser, draft.id, "dfx-swiss")
    assert put(other.founder.browser, other.id, "dfx", 409) == taken  # a former name
    put(draft.founder.browser, draft.id, None)
    assert put(other.founder.browser, other.id, "dfx-swiss", 409) == taken  # a removed name
    assert names(other.founder.browser) == {other.id: (None, [])}
    assert [detail for actor, detail in audited(world) if actor == other.founder.id] == []
    # the database refuses it by itself: neither a second owner nor a current name of another organization's
    with world.hub.pool.connection() as connection:
        with pytest.raises(psycopg.errors.ForeignKeyViolation), connection.transaction():
            connection.execute(CURRENT, (other.id, "dfx", other.founder.id, world.hub.clock()))
        with pytest.raises(psycopg.errors.ForeignKeyViolation), connection.transaction():
            connection.execute(CURRENT, (other.id, "never-registered", other.founder.id, world.hub.clock()))


def test_two_organizations_take_one_name_at_once_and_one_gets_it(world: World, draft: OrgDraft) -> None:
    """A real race: the second transaction meets the first one's uncommitted row, waits for it and is refused."""
    other = world.public_org()
    pool, now = world.hub.pool, world.hub.clock()

    def second() -> str:
        with storing(pool) as connection:
            try:
                unique_name.put(connection, uuid.UUID(other.id), uuid.UUID(other.founder.id), "dfx", now=now)
            except HubError as refused:
                return str((refused.detail or {})["reason"])
        return "taken"

    with ThreadPoolExecutor(max_workers=1) as worker, pool.connection() as connection:
        with connection.transaction():
            connection.execute(NO_DISK_WAIT)
            org, admin = uuid.UUID(draft.id), uuid.UUID(draft.founder.id)
            assert unique_name.put(connection, org, admin, "dfx", now=now)
            answer = worker.submit(second)
            until_waiting(pool, what="the second organization")  # for the outcome of the first, never a fixed sleep
            assert not answer.done()
        assert answer.result(timeout=10) == "name_taken"
    assert registered(world) == [("dfx", draft.id)]


@pytest.mark.parametrize("second", ["dfx", "dfx-swiss"])
def test_two_first_changes_of_one_organization_are_in_order(world: World, draft: OrgDraft, second: str) -> None:
    """The second change waits for the first one at the organization's own row, then finds its name: the same name is no
    change and never refused as taken, another one is a change of it."""
    pool, now = world.hub.pool, world.hub.clock()
    org, admin = uuid.UUID(draft.id), uuid.UUID(draft.founder.id)

    def change() -> bool:
        with storing(pool) as connection:
            return unique_name.put(connection, org, admin, second, now=now)

    with ThreadPoolExecutor(max_workers=1) as worker, pool.connection() as connection:
        with connection.transaction():
            connection.execute(NO_DISK_WAIT)
            assert unique_name.put(connection, org, admin, "dfx", now=now)
            answer = worker.submit(change)
            until_waiting(pool, what="the second change")
            assert not answer.done()
        assert answer.result(timeout=10) is (second != "dfx")
    readwait.chain_all(pool)
    changes = [{"before": None, "after": "dfx"}, {"before": "dfx", "after": second}]
    assert [detail for _actor, detail in audited(world)] == (changes if second != "dfx" else changes[:1])
    assert names(draft.founder.browser)[draft.id][0] == second


def test_the_name_of_a_transaction_that_did_not_commit_is_free(world: World, draft: OrgDraft) -> None:
    other = world.public_org()
    with world.hub.pool.connection() as connection:
        org, admin = uuid.UUID(draft.id), uuid.UUID(draft.founder.id)
        assert unique_name.put(connection, org, admin, "dfx", now=world.hub.clock())
        connection.rollback()
    assert put(other.founder.browser, other.id, "dfx")["unique_name"] == "dfx"


def test_an_organization_takes_at_most_twenty_names(world: World, draft: OrgDraft) -> None:
    admin, other = draft.founder.browser, world.public_org()
    put(other.founder.browser, other.id, "foreign")
    for index in range(unique_name.MAX_NAMES):
        world.hub.clock.advance(1)
        put(admin, draft.id, f"name-{index}")
    limit = {"error": "conflict", "detail": {"reason": "names_limit"}}
    assert put(admin, draft.id, "one-more", 409) == limit
    # the limit is decided first: the refusal does not tell whether another organization has the name
    assert put(admin, draft.id, "foreign", 409) == limit
    back = put(admin, draft.id, "name-0")  # an own name is always free
    assert back["unique_name"] == "name-0"
    assert back["former_names"] == [f"name-{index}" for index in range(19, 0, -1)]
    assert len(put(admin, draft.id, None)["former_names"]) == unique_name.MAX_NAMES
    assert len(names(admin)[draft.id][1]) == unique_name.MAX_NAMES


# --- who may ------------------------------------------------------------------------------------------------------


def test_only_an_active_admin_sets_the_name(world: World, draft: OrgDraft) -> None:
    member, second, stranger = world.user(), world.user(), world.user()
    world.join(draft, member)
    world.join(draft, second, role="admin")
    device = world.hub.keys.device()  # stores the device; `World.device` would store the same principal again
    with storing(world.hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
            " VALUES (%s, %s, 'device', 'device', 0)",
            (draft.id, device.principal.principal_id),
        )
    put(member.browser, draft.id, "dfx", 403)
    put(stranger.browser, draft.id, "dfx", 403)
    assert put(second.browser, draft.id, "dfx")["unique_name"] == "dfx"
    leave(world, draft, second)
    put(second.browser, draft.id, "acme", 403)  # a removed admin
    put(draft.founder.browser, new_id(), "acme", 404)  # no such organization
    put(draft.founder.browser, "dfx", "acme", 404)  # the route takes the ID, never a name
    response = world.hub.client(device).put(  # a device assigned to the organization
        f"/v1/orgs/{draft.id}/unique-name", json={"unique_name": "acme"}, extensions=NO_CONTRACT
    )
    assert response.status_code == 403
    response = world.hub.anon.put(
        f"/v1/orgs/{draft.id}/unique-name", json={"unique_name": "acme"}, extensions=NO_CONTRACT
    )
    assert response.status_code == 401
    assert registered(world) == [("dfx", draft.id)]


REMOVED = "removed_seq = joined_seq + 1"
DEMOTED = "role = 'member'"


def refused_after_the_wait(
    world: World, draft: OrgDraft, second: Actor, name: str | None, *, lost: LiteralString, commit: bool = True
) -> None:
    """The founder's request passes the first check and waits for the name's row, which the change of the `second` admin
    to `acme` holds; the founder's right ends (`lost`, as the log's projection writes it) and commits; then the change
    of the second admin commits, or is rolled back without `commit`. The founder's request is refused."""
    pool = world.hub.pool
    org = uuid.UUID(draft.id)
    with ThreadPoolExecutor(max_workers=1) as worker, pool.connection() as connection:
        with connection.transaction(force_rollback=not commit):
            connection.execute(NO_DISK_WAIT)
            assert unique_name.put(connection, org, uuid.UUID(second.id), "acme", now=world.hub.clock())
            answer = worker.submit(put, draft.founder.browser, draft.id, name, 403)
            until_waiting(pool, what="the founder's request")
            assert not answer.done()
            with storing(pool) as log:
                log.execute(
                    "UPDATE hub.org_member SET " + lost + " WHERE org_id = %s AND principal_id = %s",
                    (draft.id, draft.founder.id),
                )
        assert answer.result(timeout=10) == {"error": "forbidden"}
    readwait.chain_all(pool)


@pytest.mark.parametrize("lost", [REMOVED, DEMOTED], ids=["removed", "demoted"])
@pytest.mark.parametrize(
    ("first", "name"),
    [(None, "late"), (None, "acme"), ("dfx", "late"), ("dfx", "acme"), ("dfx", None)],
    ids=["first-new", "first-same", "new", "same", "remove"],  # a removal before the first name has no row to wait for
)
def test_a_right_lost_while_the_change_waits_refuses_it(
    world: World,
    draft: OrgDraft,
    published: publish.MemoryPublisher,
    *,
    lost: LiteralString,
    first: str | None,
    name: str | None,
) -> None:
    """Nothing of the refused change is kept: the other admin's name stays, no audit row, no frame, and the name it
    asked for is still free."""
    second, other = world.user(), world.public_org()
    world.join(draft, second, role="admin")
    if first is not None:
        put(draft.founder.browser, draft.id, first)
    before, sent = audited(world), len(frames(published))
    refused_after_the_wait(world, draft, second, name, lost=lost)
    former = [] if first is None else [first]
    assert names(second.browser)[draft.id] == ("acme", former)
    assert registered(world) == [(text, draft.id) for text in ["acme", *former]]
    assert audited(world) == [*before, (second.id, {"before": first, "after": "acme"})]
    assert len(frames(published)) == sent
    assert put(other.founder.browser, other.id, "late")["unique_name"] == "late"


def test_a_refused_first_change_leaves_no_row_when_the_other_one_is_rolled_back(world: World, draft: OrgDraft) -> None:
    """The waiting request then creates the organization's row itself before it is refused: the row goes with it."""
    second = world.user()
    world.join(draft, second, role="admin")
    refused_after_the_wait(world, draft, second, "late", lost=REMOVED, commit=False)
    assert (registered(world), audited(world)) == ([], [])
    assert world.rows("SELECT count(*) FROM hub.org_current_name") == [(0,)]
    assert put(second.browser, draft.id, "late")["unique_name"] == "late"


def test_a_refusal_of_the_right_does_not_tell_that_a_name_exists(world: World, draft: OrgDraft) -> None:
    member, other = world.user(), world.public_org()
    world.join(draft, member)
    put(other.founder.browser, other.id, "taken")
    assert put(member.browser, draft.id, "taken", 403) == put(member.browser, draft.id, "free", 403)
    assert put(member.browser, draft.id, "out of form", 403) == put(member.browser, draft.id, "free", 403)


def test_an_agent_of_an_admin_sets_the_name_and_one_of_a_member_does_not(world: World, draft: OrgDraft) -> None:
    member = world.user()
    world.join(draft, member)
    agent = agent_client(world.hub, uuid.UUID(draft.founder.id))
    assert put(agent, draft.id, "dfx")["unique_name"] == "dfx"
    assert names(agent) == {draft.id: ("dfx", [])}
    put(agent_client(world.hub, uuid.UUID(member.id)), draft.id, "acme", 403)
    assert audited(world) == [(draft.founder.id, {"before": None, "after": "dfx"})]


# --- the reads ----------------------------------------------------------------------------------------------------


def test_me_names_only_the_callers_organizations(world: World, draft: OrgDraft) -> None:
    member, other = world.user(), world.public_org()
    second = world.public_org(member)
    world.join(draft, member)
    put(draft.founder.browser, draft.id, "dfx")
    put(other.founder.browser, other.id, "other")
    assert names(member.browser) == {draft.id: ("dfx", []), second.id: (None, [])}
    leave(world, draft, member)
    assert names(member.browser) == {second.id: (None, [])}


def test_the_names_of_a_link_are_those_the_receiver_resolves(world: World, draft: OrgDraft) -> None:
    member, removed, stranger = world.user(), world.user(), world.user()
    unnamed = world.public_org(member)
    for person in (member, removed):
        world.join(draft, person)
    leave(world, draft, removed)
    put(draft.founder.browser, draft.id, "dfx")

    def readable(orgs: list[str], people: list[Actor]) -> dict[tuple[str, str], str]:
        with world.hub.pool.connection() as connection:
            found = unique_name.readable(
                connection, [uuid.UUID(org) for org in orgs], [uuid.UUID(person.id) for person in people]
            )
        return {(str(org), str(person)): name for (org, person), name in found.items()}

    assert readable([draft.id, unnamed.id, draft.id], [member, removed, stranger]) == {(draft.id, member.id): "dfx"}
    assert readable([], [member]) == {}


# --- the locks of others ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("row", "audit"), [(True, False), (False, True), (True, True)])
def test_a_change_and_me_wait_for_no_lock_of_an_append(world: World, draft: OrgDraft, row: bool, audit: bool) -> None:
    """While another transaction holds the organization's row, the global audit lock or both, a first name, another one,
    a refusal, a removal and `GET /v1/me` answer; the audit rows of the changes are committed with them and reach the
    chain in their order (`agent_hub.audit.readwait`)."""
    admin, other, pool = draft.founder.browser, world.public_org(), world.hub.pool
    put(other.founder.browser, other.id, "other")
    with ThreadPoolExecutor(max_workers=1) as worker, held(world, draft.id, row=row, audit=audit):

        def change(name: str | None, status: int = 200) -> Json:
            return worker.submit(put, admin, draft.id, name, status).result(timeout=10)

        assert change("dfx")["unique_name"] == "dfx"
        assert change("acme")["former_names"] == ["dfx"]
        # the write log's rows of an unchanged and of a refused save wait for no lock either
        change("acme")
        change("x", 400)
        change("other", 409)
        assert change(None)["former_names"] == ["acme", "dfx"]
        assert worker.submit(names, admin).result(timeout=10) == {draft.id: (None, ["acme", "dfx"])}
    readwait.chain_all(pool)
    assert [detail for actor, detail in audited(world) if actor == draft.founder.id] == [
        {"before": None, "after": "dfx"},
        {"before": "dfx", "after": "acme"},
        {"before": "acme", "after": None},
    ]
    with pool.connection() as connection:
        assert verify_chain(connection).ok


def test_no_table_of_the_names_refers_to_the_organization(world: World) -> None:
    """The check of a foreign key to `hub.org` would wait for an append that holds the row, also at the commit."""
    found = world.rows(
        "SELECT conrelid::regclass::text FROM pg_catalog.pg_constraint WHERE contype = 'f'"
        " AND confrelid = 'hub.org'::regclass"
        " AND conrelid IN ('hub.org_unique_name'::regclass, 'hub.org_current_name'::regclass)"
    )
    assert found == []
