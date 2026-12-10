"""U-RUN-github (KOR-47): which identities the task owner may use (`identity.usable`), the resolution of the identity of
a `github.*` operation in its precedence (ADR-078 sections 2 and 3) with the task owner (`acting.identity_user`,
ADR-636; the person of the turn is stamped at the receipt for the audit only), forged choices, defaults that hold, the
account check of the token (`GET /user`), and the clients the executors open for the resolved identity
(`ops.identity_client`)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_runner.credentials import acting, cache, identities
from agent_runner.github import identity, ops, precheck, push
from agent_runner.github.client import GitHubError
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult
from agent_runner.operations.settings import DEFAULTS
from agent_runner.orgs.book import book_for
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..credentials.identity_kit import (
    ORG_A,
    ORG_B,
    WG_A,
    IdentityHub,
    choose,
    identity_body,
    operation_of,
    session_of,
    two_orgs,
)
from ..credentials.kit import ALICE, BOB, RELEASED_WG, Env, kit_env, make_record, pid
from .conftest import OTHER_TOKEN, REPO, TOKEN, GitHub

ZED = pid("zed")
ORG_Z = pid("z/org")
Body = Callable[[Env, IdentityHub], Awaitable[None]]


def run(dsn: str, body: Body, github: GitHub | None = None, *, private: bool = False) -> None:
    async def main() -> None:
        url = "http://127.0.0.1:9" if github is None else github.url
        async with kit_env(dsn, two_orgs(private), github_url=url) as env:
            await body(env, IdentityHub(env.hub).install())

    asyncio.run(main())


def request_of(
    env: Env, actor: str | None = ALICE, params: dict[str, Any] | None = None, owner: str | None = None, **kw: Any
) -> PrecheckRequest:
    session: Any = session_of(**kw)
    return PrecheckRequest(env.context, operation_of(actor, owner=owner), session, DEFAULTS, params or {})


async def resolve(
    env: Env, params: dict[str, Any] | None = None, actor: str | None = ALICE, owner: str | None = None
) -> identity.Resolved:
    """The resolution for an operation of `actor`'s turn in a task of `owner` (default: the actor's own task)."""
    return await identity.resolve(request_of(env, actor, params, owner))


async def refused(env: Env, params: dict[str, Any] | None = None, actor: str | None = ALICE) -> str:
    with pytest.raises(CheckFailed) as failed:
        await resolve(env, params, actor)
    return failed.value.code


async def legacy(env: Env, owner: str = ALICE, author: str = "alice", **body: Any) -> str:
    """A primary record of `owner` at the hub (legacy endpoint); its record ID."""
    record = make_record(identity_body(**body), owner=owner, author=author)
    env.hub.records[(owner, "github")] = record
    await env.add_ck(owner=owner)
    return str(record["header"]["id"])


# --- who may use what ------------------------------------------------------------------------------------------


def test_usable_own_task_org_and_operator_never_another_persons_or_orgs(store_dsn: str) -> None:
    async def body(env: Env, _hub: IdentityHub) -> None:
        book = await identity.loaded(env.context)

        def use(owner: str, kind: str, user: str, org: str = ORG_A, enabled: bool = True) -> str | None:
            return identity.usable(env.context, book, owner, kind, user=user, org_id=org, enabled=enabled)

        assert use(ALICE, "user", ALICE) == "own"
        assert use(BOB, "user", ALICE) is None
        assert use(ORG_A, "org", BOB) == "task_org"
        assert use(ORG_A, "org", BOB, enabled=False) is None  # not enabled for the task's workgroup (ADR-113)
        assert use(ORG_A, "org", ZED) is None  # no member of the task's organization
        assert use(ORG_B, "org", ALICE) is None  # another organization
        assert use(ORG_Z, "org", ALICE) is None
        env.context.config.operator_github_org = ORG_B
        assert use(ORG_B, "org", ALICE) == "operator"
        assert use(ORG_B, "org", ZED) is None
        assert use(ORG_Z, "org", ALICE) is None
        # a task of a private organization: the task owner's own account only (ADR-113, ADR-636), whatever is enabled
        assert use(ALICE, "user", ALICE, org=ORG_B) == "own"
        assert use(ORG_B, "org", ALICE, org=ORG_B) is None
        assert use(ORG_A, "org", ALICE, org=ORG_B) is None
        assert identity.private(book, ORG_B) is True
        assert identity.private(book, ORG_A) is False
        assert identity.private(book, ORG_Z) is True  # a log this device does not hold counts as private
        assert use(ALICE, "user", ALICE, org=ORG_Z) == "own"
        assert identity.member(book, ORG_Z, ZED) is False  # not an organization of this device
        assert identity.member(book, ORG_A, pid("rdev")) is False  # a device is no human

    run(store_dsn, body)


# --- the resolution ----------------------------------------------------------------------------------------------


def test_the_resolution_takes_parameter_session_task_defaults_primary_operator_in_this_order(store_dsn: str) -> None:
    async def body(env: Env, hub: IdentityHub) -> None:
        primary = await legacy(env)
        await env.add_ck(owner=ORG_A)
        await env.add_ck(owner=ORG_B)
        second = hub.add(identity_body(login="alice-two", user_id=201), owner=ALICE)
        # a token of an organization acts only as the operator's account (ADR-681 section 7)
        wg_default = hub.add(identity_body(login="octo-org", source="operator"), owner=ORG_A, kind="org")
        org_default = hub.add(identity_body(login="octo-org-two", source="operator"), owner=ORG_A, kind="org")
        operator = hub.add(identity_body(login="op-account", source="operator"), owner=ORG_B, kind="org")
        env.context.config.operator_github_org = ORG_B
        defaults = [("wg", WG_A, wg_default), ("org", ORG_A, org_default)]
        await choose(env.pool, session_choice=wg_default, task_choice=org_default, defaults=defaults)

        async def picked(params: dict[str, Any] | None = None) -> tuple[str, str, bool]:
            found = await resolve(env, params)
            assert found.acting_user == ALICE
            return found.identity_id, found.source, found.primary

        assert await picked({"github_identity": second}) == (second, "own", False)
        assert await picked() == (wg_default, "task_org", False)  # the session's
        await choose(env.pool, task_choice=org_default, defaults=defaults)
        assert await picked() == (org_default, "task_org", False)  # the task's
        await choose(env.pool, defaults=defaults)
        assert await picked() == (wg_default, "task_org", False)  # the workgroup's default
        await choose(env.pool, defaults=[("org", ORG_A, org_default)])
        assert await picked() == (org_default, "task_org", False)  # the organization's default
        await choose(env.pool)
        assert await picked() == (primary, "own", True)  # the own primary record
        assert (await resolve(env)).data() == {
            "github_identity": primary,
            "identity_owner": ALICE,
            "identity_kind": "user",
            "identity_primary": True,
            "acting_user": ALICE,
        }
        del env.hub.records[(ALICE, "github")]
        await cache.purge(env.context, ALICE, "github")
        assert await picked() == (operator, "operator", False)  # the operator's account (listed at the hub)
        env.context.config.operator_github_org = None
        assert await refused(env) == "github_not_connected"

    run(store_dsn, body)


def test_without_a_task_owner_nothing_is_resolved_and_the_hub_is_not_asked(store_dsn: str) -> None:
    """ADR-636: the task owner names the identities; a session without a known owner resolves none. A turn without
    a known person (a typed turn of nobody attached, prompts of two people) resolves the owner's identity as any."""

    async def body(env: Env, hub: IdentityHub) -> None:
        await legacy(env)  # the owner is connected
        assert (await resolve(env, actor=None, owner=ALICE)).acting_user == ALICE
        await choose(env.pool, task_choice=pid("chosen"))
        asked = len(env.hub.requests)
        with pytest.raises(CheckFailed) as failed:
            await resolve(env, actor=None)
        assert (failed.value.code, failed.value.message) == ("identity_forbidden", acting.OWNER_UNKNOWN)
        assert len(env.hub.requests) == asked
        assert hub.asked == []

    run(store_dsn, body)


def test_a_primary_record_the_hub_cannot_answer_is_no_missing_release(store_dsn: str) -> None:
    """`acting._primary_released` (ADR-636): a further own record counts through the primary record's release. Only a
    missing primary record means no release (the remedy, not held); a primary record the hub refuses to answer, or one
    this device holds no key for, is a state of the hub or the device: the chosen record does not open now and the
    operation is held as not connected, never told to release what is released."""

    async def body(env: Env, hub: IdentityHub) -> None:
        await env.add_ck()
        further = hub.add(identity_body(login="octo-second", user_id=102), owner=ALICE)
        # no primary record at all: nothing was ever released
        with pytest.raises(CheckFailed) as missing:
            await resolve(env, {"github_identity": further})
        assert (missing.value.code, missing.value.message) == ("identity_unavailable", acting.NOT_RELEASED)
        # a released primary record that is not cached yet, and the hub refuses its read for a while
        env.hub.records[(ALICE, "github")] = make_record(identity_body(), owner=ALICE, author="alice")
        env.hub.get_refusals.append((503, {"error": "unavailable"}))
        assert await refused(env, {"github_identity": further}) == "github_not_connected"
        # a primary record of a key epoch this device does not hold
        env.hub.records[(ALICE, "github")] = make_record(identity_body(), owner=ALICE, author="alice", epoch=2)
        assert await refused(env, {"github_identity": further}) == "github_not_connected"
        # once the primary record opens, its release covers the further record
        env.hub.records[(ALICE, "github")] = make_record(identity_body(), owner=ALICE, author="alice", version=3)
        await cache.fetch(env.context, ALICE, "github")  # the change notice of the hub (the cache held version 1)
        assert (await resolve(env, {"github_identity": further})).identity_id == further

    run(store_dsn, body)


def test_forged_choices_are_forbidden_and_missing_records_are_not_connected(store_dsn: str) -> None:
    async def body(env: Env, hub: IdentityHub) -> None:
        await legacy(env, use=None)  # alice's primary record released nowhere: it covers no other own record
        await env.add_ck(owner=BOB)
        await env.add_ck(owner=ORG_A)
        await env.add_ck(owner=ORG_B)
        bobs = hub.add(identity_body(login="bob-user", user_id=301), owner=BOB, author="bob")
        org_b = hub.add(identity_body(login="b-org"), owner=ORG_B, kind="org")
        org_z = hub.add(identity_body(login="z-org"), owner=ORG_Z, kind="org", author="zed")
        hub.refusals[org_z] = (403, {"error": "forbidden"})  # this device is no reader of org z
        by_member = hub.add(identity_body(), owner=ORG_A, kind="org", author="bob")
        no_token = hub.add({"login": "octo-user", "user_id": 101, "use": {"wgs": [RELEASED_WG]}}, owner=ALICE)
        unreleased = hub.add(identity_body(use=None), owner=ALICE)
        no_key = hub.add(identity_body(), owner=ALICE, epoch=2)
        for forged in (bobs, org_b, org_z):
            assert await refused(env, {"github_identity": forged}) == "identity_forbidden"
        for missing in (pid("unknown"), by_member, no_key):
            assert await refused(env, {"github_identity": missing}) == "github_not_connected"
        # an own record that opens is checked against the primary record's release before its body: unreleased here
        assert await refused(env, {"github_identity": no_token}) == "identity_unavailable"
        hub.refusals[pid("unknown")] = (400, {"error": "request_invalid"})
        assert await refused(env, {"github_identity": pid("unknown")}) == "github_not_connected"
        # the owner's own record chosen explicitly but not released to the workgroup: the remedy, not held (ADR-636)
        with pytest.raises(CheckFailed) as not_released:
            await resolve(env, {"github_identity": unreleased})
        assert (not_released.value.code, not_released.value.message) == ("identity_unavailable", acting.NOT_RELEASED)
        # once the primary record is released, the record without a token is no usable connection
        env.hub.records[(ALICE, "github")] = make_record(identity_body(), owner=ALICE, author="alice", version=2)
        await cache.fetch(env.context, ALICE, "github")
        assert await refused(env, {"github_identity": no_token}) == "github_not_connected"
        # an explicit choice that is not usable is never replaced by a default or the own record
        await choose(env.pool, session_choice=bobs)
        assert await refused(env) == "identity_forbidden"
        await choose(env.pool, task_choice=org_b)
        assert await refused(env) == "identity_forbidden"

    run(store_dsn, body)


def test_defaults_the_actor_may_not_use_are_skipped_unreadable_ones_hold(store_dsn: str) -> None:
    async def body(env: Env, hub: IdentityHub) -> None:
        primary = await legacy(env)
        await env.add_ck(owner=ORG_A)
        await env.add_ck(owner=ORG_B)
        personal = hub.add(identity_body(login="alice-two", user_id=201), owner=ALICE)
        org_b = hub.add(identity_body(login="b-org"), owner=ORG_B, kind="org")
        for defaults in ([("wg", WG_A, personal)], [("org", ORG_A, org_b)]):
            await choose(env.pool, defaults=defaults)  # a personal account is never a default; another org's
            assert (await resolve(env)).identity_id == primary, defaults
        no_key = hub.add(identity_body(), owner=ORG_A, kind="org", epoch=3)  # the epoch's wrap did not arrive yet
        by_member = hub.add(identity_body(), owner=ORG_A, kind="org", author="bob")
        # a person's token stored as a company account (no `source:"operator"`) does not act (ADR-681 section 7)
        person_token = hub.add(identity_body(login="octo-org"), owner=ORG_A, kind="org")
        hub.refusals[pid("refused")] = (403, {"error": "forbidden"})
        for unreadable in (no_key, by_member, person_token, pid("gone"), pid("refused")):
            await choose(env.pool, defaults=[("wg", WG_A, unreadable)])
            assert await refused(env) == "github_not_connected", unreadable  # held, never the personal account
        await choose(env.pool)
        assert await refused(env, {"github_identity": person_token}) == "github_not_connected"  # as a record that
        # does not open
        # a company record of the task's organization for somebody who is no member of it: skipped
        usable = hub.add(identity_body(login="octo-org", source="operator"), owner=ORG_A, kind="org")
        await choose(env.pool, defaults=[("org", ORG_A, usable)])
        # ...and on this device zed's own connection could never arrive (no `cred` reader of zed): unavailable at once
        assert await refused(env, actor=ZED) == "identity_unavailable"
        assert (await resolve(env)).identity_id == usable

    run(store_dsn, body)


def test_a_company_record_of_a_revoked_agent_fails_at_once_and_never_falls_back(store_dsn: str) -> None:
    """ADR-432: a company record written by any active agent of an admin acts; one whose author was revoked fails
    at once (`identity_unavailable`, never held) with the account, the reason and the one step - as an explicit
    choice, a task choice or a default, fetched or cached - and is never replaced by the person's own account."""
    world = two_orgs()
    log = world.orgs[ORG_A].log
    log.agent_add("alice", "bot", "alice", 1, alongside=True)
    log.agent_add("alice", "bot2", "alice", 2, alongside=True)
    log.agent_add("alice", "bot3", "alice", 3, alongside=True)
    log.add("remove", "alice", subject=pid("bot3"))

    async def body(env: Env, hub: IdentityHub) -> None:
        await legacy(env)  # the person's own account, which must never stand in
        await env.add_ck(owner=ORG_A)
        actives = []
        for author in ("bot", "bot2"):  # two agents of the same admin at once
            actives.append(
                hub.add(
                    identity_body(login=f"octo-{author}", source="operator"), owner=ORG_A, kind="org", author=author
                )
            )
            assert (await resolve(env, {"github_identity": actives[-1]})).identity_id == actives[-1]
        fetched = hub.add(identity_body(login="octo-gone", source="operator"), owner=ORG_A, kind="org", author="bot3")
        cached = hub.add(identity_body(login="octo-kept", source="operator"), owner=ORG_A, kind="org", author="bot3")
        found = identities.Identity(cached, ORG_A, "org", False, 1, hub.served[cached].record)
        async with env.pool.connection() as conn:
            await identities._store(conn, found)  # cached while its author was still active

        async def fails(record: str, params: dict[str, Any] | None = None) -> None:
            with pytest.raises(CheckFailed) as failed:
                await resolve(env, params)
            message = identity.AUTHOR_REVOKED.format(identity=record, org=ORG_A)
            assert (failed.value.code, failed.value.message) == ("identity_unavailable", message)
            assert "agent-platform github connect --org" in message
            assert "author_revoked" in message

        for record in (fetched, cached):
            await fails(record, {"github_identity": record})
            await choose(env.pool, task_choice=record)
            await fails(record)
            await choose(env.pool, defaults=[("wg", WG_A, record)])
            await fails(record)
            await choose(env.pool)
        with pytest.raises(CheckFailed) as failed:
            await identity.refuse_revoked(env.context, found)
        assert failed.value.code == "identity_unavailable"
        active = await identities.meta(env.context, actives[-1])
        assert active is not None
        await identity.refuse_revoked(env.context, active)  # bot2's record verifies: nothing raised
        stray = hub.add(identity_body(), owner=ORG_A, kind="org", author="bob")  # a member who is no admin
        refused_other = identities.Identity(stray, ORG_A, "org", False, 1, hub.served[stray].record)
        await identity.refuse_revoked(env.context, refused_other)  # another refusal: the caller's own answer

    async def main() -> None:
        async with kit_env(store_dsn, world) as env:
            await body(env, IdentityHub(env.hub).install())

    asyncio.run(main())


def test_without_an_own_connection_only_a_credential_reader_waits_any_other_device_names_the_repair(
    store_dsn: str,
) -> None:
    """A device the verified logs do not make a `cred` reader of the acting user never receives that user's
    connection: no 15-minute wait for a connection that cannot arrive (ADR-060, ADR-082 section 9.1)."""

    held = ("github_not_connected", ops.NOT_CONNECTED)
    unavailable = ("identity_unavailable", identity.NOT_READER)

    async def body(env: Env, _hub: IdentityHub) -> None:
        connection = precheck.verified_connection

        async def failure(actor: str, check: Callable[[PrecheckRequest], Awaitable[object]]) -> tuple[str, str]:
            with pytest.raises(CheckFailed) as failed:
                await check(request_of(env, actor))
            return failed.value.code, str(failed.value.message)

        # alice is a member whose org the device serves: her connection can arrive, so the operation waits for it
        assert cache.eligible(env.context, ALICE) is True
        assert await failure(ALICE, identity.resolve) == held
        assert await failure(ALICE, connection) == held
        # zed's credential key is never this device's, also after the logs were brought up to the hub's heads
        assert cache.eligible(env.context, ZED) is False
        assert await failure(ZED, identity.resolve) == unavailable
        assert await failure(ZED, connection) == unavailable
        # carol joined at the hub after this device's copy: the refreshed logs make the device her reader, she waits
        carol = pid("carol")
        spec = env.world.orgs[ORG_A]
        spec.log.invite_user(spec.founder, "carol", wgs={})
        spec.log.accept("carol")
        assert cache.eligible(env.context, carol) is False
        assert await failure(carol, identity.resolve) == held
        assert cache.eligible(env.context, carol) is True
        # logs that cannot be brought up to the hub's heads judge nothing: the operation waits as before
        serve = env.hub.state_answer
        env.hub.state_answer = lambda: (503, {"error": "unavailable"})  # type: ignore[method-assign]
        assert await failure(ZED, identity.resolve) == held
        env.hub.state_answer = serve  # type: ignore[method-assign]
        env.world.state = "pending_certification"  # a halted refresh neither
        assert await failure(ZED, connection) == held

    run(store_dsn, body)


def test_a_device_that_is_not_enrolled_refreshes_nothing_and_keeps_the_operation_waiting() -> None:
    assert asyncio.run(identity._refreshed(SimpleNamespace(identity=None))) is False


def test_a_foreign_humans_instruction_never_acts_with_the_owners_personal_account(store_dsn: str) -> None:
    async def body(env: Env, hub: IdentityHub) -> None:
        await legacy(env)  # the owner alice is connected
        assert await refused(env, actor=BOB) == "github_not_connected"  # held for bob's connection
        alices = hub.add(identity_body(login="alice-two", user_id=201), owner=ALICE)
        await choose(env.pool, task_choice=alices)
        assert await refused(env, actor=BOB) == "identity_forbidden"
        await choose(env.pool)
        bobs = await legacy(env, owner=BOB, author="bob", login="bob-user", user_id=301)
        found = await resolve(env, actor=BOB)
        assert (found.identity_id, found.owner, found.acting_user) == (bobs, BOB, BOB)

    run(store_dsn, body)


def test_the_operators_account_needs_membership_the_operator_source_and_is_the_newest(store_dsn: str) -> None:
    async def body(env: Env, hub: IdentityHub) -> None:
        await env.add_ck(owner=ORG_B)
        env.context.config.operator_github_org = ORG_B
        hub.add(identity_body(login="b-org"), owner=ORG_B, kind="org", ts=1_795_000_200.0)  # not the operator's token
        assert await refused(env) == "github_not_connected"
        older = hub.add(identity_body(login="op-old", source="operator"), owner=ORG_B, kind="org", ts=1_795_000_000.0)
        newer = hub.add(identity_body(login="op-new", source="operator"), owner=ORG_B, kind="org", ts=1_795_000_100.0)
        await identities.sync_owner(env.context, ORG_B)
        found = await resolve(env)
        assert (found.identity_id, found.source) == (newer, "operator")
        assert older != newer
        assert await refused(env, actor=ZED) == "identity_unavailable"  # no member of the operator's organization
        # the operator's organization is the task's: the record counts as a company record of it
        await env.add_ck(owner=ORG_A)
        env.context.config.operator_github_org = ORG_A
        own_org = hub.add(identity_body(login="op-a", source="operator"), owner=ORG_A, kind="org")
        found = await resolve(env)
        assert (found.identity_id, found.source) == (own_org, "task_org")

    run(store_dsn, body)


def test_a_private_organization_acts_only_with_the_persons_own_account(store_dsn: str) -> None:
    """ADR-113 section 1: no company account, no default and no operator's account in a private organization - never
    chosen, never a fallback; without the person's own connection the operation waits for it."""

    async def body(env: Env, hub: IdentityHub) -> None:
        await env.add_ck(owner=ORG_A)
        await env.add_ck(owner=ORG_B)
        company = hub.add(identity_body(login="octo-org"), owner=ORG_A, kind="org")
        operator = hub.add(identity_body(login="op-account", source="operator"), owner=ORG_B, kind="org")
        env.context.config.operator_github_org = ORG_B
        await identities.sync_owner(env.context, ORG_B)
        assert operator in [found.id for found in await identities.known(env.context, ORG_B)]
        everywhere = [(company, WG_A)]
        await choose(env.pool, defaults=[("wg", WG_A, company), ("org", ORG_A, company)], enabled=everywhere)
        assert await refused(env) == "github_not_connected"  # held for alice's own connection
        for explicit in ({"github_identity": company}, {"github_identity": operator}):
            assert await refused(env, explicit) == "identity_forbidden"
        await choose(env.pool, task_choice=company, enabled=everywhere)
        assert await refused(env) == "identity_forbidden"
        await choose(env.pool, enabled=everywhere)
        primary = await legacy(env)
        found = await resolve(env)
        assert (found.identity_id, found.source, found.primary) == (primary, "own", True)

    run(store_dsn, body, private=True)


def test_a_company_account_acts_only_in_the_workgroups_it_is_enabled_for(store_dsn: str) -> None:
    """ADR-113 section 2: enablement per workgroup; without a field from the hub every company account of the task's
    organization stays usable (ADR-078)."""

    async def body(env: Env, hub: IdentityHub) -> None:
        primary = await legacy(env)
        await env.add_ck(owner=ORG_A)
        company = hub.add(identity_body(login="octo-org", source="operator"), owner=ORG_A, kind="org")
        elsewhere = [(company, pid("a/wg/one"))]
        await choose(env.pool, defaults=[("wg", WG_A, company)])  # a hub before ADR-113: no enablement known
        assert (await resolve(env)).identity_id == company
        for defaults in ([("wg", WG_A, company)], [("org", ORG_A, company)]):
            await choose(env.pool, defaults=defaults, enabled=elsewhere)
            assert (await resolve(env)).identity_id == primary, defaults  # skipped: the own account acts
        assert await refused(env, {"github_identity": company}) == "identity_forbidden"
        await choose(env.pool, task_choice=company, enabled=elsewhere)
        assert await refused(env) == "identity_forbidden"
        await choose(env.pool, task_choice=company, enabled=[(company, WG_A)])
        found = await resolve(env)
        assert (found.identity_id, found.source) == (company, "task_org")
        # the operator's account of the task's own organization: E-06 fallback where it is not enabled
        await cache.purge(env.context, ALICE, "github")
        del env.hub.records[(ALICE, "github")]
        # the newest record with the operator's token (the company record above holds one as well, written earlier)
        operator = hub.add(identity_body(login="op-a", source="operator"), owner=ORG_A, kind="org", ts=1_795_000_100.0)
        env.context.config.operator_github_org = ORG_A
        await choose(env.pool, enabled=[])
        await identities.sync_owner(env.context, ORG_A)
        found = await resolve(env)
        assert (found.identity_id, found.source) == (operator, "operator")

    run(store_dsn, body)


def test_a_subagent_session_waits_for_its_own_identity(store_dsn: str) -> None:
    async def body(env: Env, _hub: IdentityHub) -> None:
        await legacy(env)
        child = request_of(env, session_id=pid("child"), depth=1, parent_id=pid("parent"))
        with pytest.raises(CheckFailed) as failed:
            await identity.resolve(child)
        assert failed.value.code == "github_not_connected"

    run(store_dsn, body)


# --- the pre-check wrapper and the account check -----------------------------------------------------------------


def test_the_resolved_precheck_checks_the_account_once_and_passes_the_identity_on(
    store_dsn: str, github: GitHub
) -> None:
    async def body(env: Env, hub: IdentityHub) -> None:
        seen: list[identity.Resolved] = []

        async def inner(_request: PrecheckRequest) -> PrecheckResult:
            seen.append(identity.current())
            return PrecheckResult(dedupe={"x": 1}, data={"own": True})

        check = identity.resolved(inner)
        assert check.__wrapped__ is inner  # type: ignore[attr-defined]
        primary = await legacy(env, token=TOKEN, user_id=101)
        found = await check(request_of(env))
        assert found.dedupe == {"x": 1}
        assert found.data == {"own": True, **seen[0].data()}
        assert seen[0].identity_id == primary
        await check(request_of(env))
        assert github.paths() == ["GET /user"]  # checked once for this version
        with pytest.raises(LookupError):
            identity.current()  # reset after the check
        await env.add_ck(owner=ORG_A)
        cases = [
            # the token is another account's
            (identity_body(token=TOKEN, user_id=999, source="operator"), "identity_unavailable"),
            ({"token": TOKEN, "login": "octo-user", "source": "operator"}, "identity_unavailable"),  # no account ID
            (identity_body(token="double-revoked-token", source="operator"), "github_not_connected"),  # 401
        ]
        for record_body, code in cases:
            chosen = hub.add(record_body, owner=ORG_A, kind="org")
            with pytest.raises(CheckFailed) as failed:
                await check(request_of(env, params={"github_identity": chosen}))
            assert failed.value.code == code
        github.faults({"route": "GET /user", "kind": "error", "status": 503, "times": 1})
        fresh = hub.add(identity_body(token=OTHER_TOKEN, user_id=102, source="operator"), owner=ORG_A, kind="org")
        with pytest.raises(CheckFailed) as failed:
            await check(request_of(env, params={"github_identity": fresh}))
        assert (failed.value.code, failed.value.message) == ("upstream_error", identity.ACCOUNT_FAILED)
        await cache.purge(env.context, ALICE, "github")
        env.hub.tamper.append("bad_signature")
        with pytest.raises(CheckFailed) as failed:
            await check(request_of(env))
        assert (failed.value.code, failed.value.message) == ("upstream_error", identity.HUB_FAILED)

    run(store_dsn, body, github)


def test_the_account_check_maps_a_record_that_goes_away(store_dsn: str) -> None:
    async def body(env: Env, _hub: IdentityHub) -> None:
        data = {"github_identity": pid("gone"), "identity_owner": ORG_A, "identity_primary": False}
        with pytest.raises(CheckFailed) as failed:
            await identity.check_account(env.context, operation_of(), data, 1)
        assert failed.value.code == "github_not_connected"

    run(store_dsn, body)


def test_the_connection_request_answers_for_the_acting_users_own_record(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, _hub: IdentityHub) -> None:
        await legacy(env)  # the owner is connected
        bobs = await legacy(env, owner=BOB, author="bob", token=OTHER_TOKEN, login="other-user", user_id=102)
        request = request_of(env, BOB)
        found = await PRECHECKS["github.request_connection"](request)
        assert (found.data["github_identity"], found.data["acting_user"]) == (bobs, BOB)
        assert github.paths() == ["GET /user"]
        await legacy(env, owner=BOB, author="bob", token=OTHER_TOKEN, login="other-user", user_id=7)
        await cache.purge(env.context, BOB, "github")
        with pytest.raises(CheckFailed) as other:
            await precheck.verified_connection(request)
        assert other.value.code == "identity_unavailable"  # the token is another account than the record says

        async def gone(_context: Any, _operation: Any) -> None:
            return None

        monkeypatch.setattr(identity, "primary", gone)  # the record went away after GET /user
        with pytest.raises(CheckFailed) as missing:
            await precheck.verified_connection(request)
        assert missing.value.code == "github_not_connected"

    run(store_dsn, body, github)


def test_an_owner_who_no_longer_writes_is_refused_and_not_held(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-636 (Review 2 of #636): the owner's own records - the primary one and a further one chosen explicitly - act
    only while the owner still writes in the workgroup; otherwise the resolution and the verified connection refuse
    `identity_unavailable` with `acting.OWNER_LEFT`, not held. The verified log's answer stands in here
    (`acting._owner_writes`); against the real log: `test_owner_left.py`."""

    async def body(env: Env, hub: IdentityHub) -> None:
        await legacy(env)
        further = hub.add(identity_body(login="octo-second", user_id=102), owner=ALICE)

        async def gone(_context: Any, _operation: Any) -> bool:
            return False

        monkeypatch.setattr(acting, "_owner_writes", gone)
        for params in (None, {"github_identity": further}):
            with pytest.raises(CheckFailed) as left:
                await resolve(env, params)
            assert (left.value.code, left.value.message) == ("identity_unavailable", acting.OWNER_LEFT)
        with pytest.raises(CheckFailed) as left:
            await precheck.verified_connection(request_of(env))
        assert (left.value.code, left.value.message) == ("identity_unavailable", acting.OWNER_LEFT)

    run(store_dsn, body)


def test_a_device_without_the_organizations_log_does_not_say_the_owner_left(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #636: without a verified log of the organization on this device nothing tells whether the owner
    left (`acting.NOT_ACTING_REASON`): the own records do not open, the operation is not rejected with
    `acting.OWNER_LEFT` but fails as for a record the hub refuses (not connected)."""

    async def body(env: Env, hub: IdentityHub) -> None:
        await legacy(env)
        further = hub.add(identity_body(login="octo-second", user_id=102), owner=ALICE)

        async def unknown(_context: Any, _operation: Any) -> bool:
            raise cache.CredentialUnavailable(acting.NOT_ACTING_REASON)

        monkeypatch.setattr(acting, "_owner_writes", unknown)
        for params in (None, {"github_identity": further}):
            with pytest.raises(CheckFailed) as failed:
                await resolve(env, params)
            assert failed.value.code == "github_not_connected"
        with pytest.raises(CheckFailed) as failed:
            await precheck.verified_connection(request_of(env))
        assert failed.value.code == "github_not_connected"
        assert failed.value.message != acting.OWNER_LEFT

    run(store_dsn, body)


def test_a_record_without_the_key_on_this_device_says_why(store_dsn: str) -> None:
    """ADR-470 section 6 d: the person's own record exists, but this device holds no `CK` to open it yet."""

    async def body(env: Env, _hub: IdentityHub) -> None:
        await legacy(env)
        async with env.context.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.scope_key WHERE scope = 'cred'")
        with pytest.raises(CheckFailed) as failed:
            await resolve(env)
        assert failed.value.code == "github_not_connected"
        assert failed.value.message == identity.KEY_MISSING

    run(store_dsn, body)


def test_a_primary_record_purged_while_it_was_read_is_not_used(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env, _hub: IdentityHub) -> None:
        await legacy(env)

        async def purged(_conn: Any, _operation: Any) -> None:
            return None

        await legacy(env, owner=BOB, author="bob", token="has space")  # no usable token
        assert await identity.primary(env.context, operation_of(BOB)) is None
        monkeypatch.setattr(acting, "primary_record_id", purged)
        assert await identity.primary(env.context, operation_of()) is None

    run(store_dsn, body)


# --- the clients of the resolved identity ------------------------------------------------------------------------


def test_identity_client_opens_exactly_the_resolved_record_for_the_acting_user(store_dsn: str) -> None:
    async def body(env: Env, hub: IdentityHub) -> None:
        primary = await legacy(env)
        await env.add_ck(owner=ORG_A)
        await env.add_ck(owner=BOB)
        company = hub.add(identity_body(token="double-org-token"), owner=ORG_A, kind="org")
        bobs = hub.add(identity_body(token="double-bob-token"), owner=BOB, author="bob")
        operation = operation_of()

        def data(identity_id: str, owner: str, primary_record: bool = False) -> dict[str, Any]:
            return {"github_identity": identity_id, "identity_owner": owner, "identity_primary": primary_record}

        async with ops.identity_body(env.context, operation, data(company, ORG_A)) as opened:
            assert opened["token"] == "double-org-token"
        async with ops.identity_client(env.context, operation, data(primary, ALICE, True)) as client:
            assert client is not None
        async with ops.data_client(env.context, operation, {}) as client:
            assert client is not None
        for wrong in (
            data(pid("other"), ALICE, True),  # the primary record changed
            data(primary, BOB, True),  # the primary record of somebody else than the acting user
            data(pid("gone"), ALICE),  # no record
            data(company, BOB),  # another owner than resolved
            data(bobs, BOB),  # another person's personal record: never opened for alice's instruction
        ):
            with pytest.raises(ops.NotConnected):
                async with ops.identity_body(env.context, operation, wrong):
                    pass
        bad = hub.add({"token": "", "login": "x"}, owner=ORG_A, kind="org")
        with pytest.raises(ops.NotConnected):
            async with ops.identity_client(env.context, operation, data(bad, ORG_A)):
                pass
        refused_id = hub.add(identity_body(), owner=ORG_A, kind="org", author="bob")
        hub.refusals[pid("forbidden")] = (403, {"error": "forbidden"})
        for failing in (refused_id, pid("forbidden")):
            with pytest.raises(ops.NotConnected):
                async with ops.identity_body(env.context, operation, data(failing, ORG_A)):
                    pass
        env.hub.tamper.append("bad_signature")
        with pytest.raises(GitHubError) as unreachable:
            async with ops.identity_body(env.context, operation, data(pid("new"), ORG_A)):
                pass
        assert unreachable.value.retryable

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (cache.CredentialUnavailable(acting.NOT_RELEASED_REASON), ops.NotReleased),
        (cache.CredentialUnavailable(acting.OWNER_LEFT_REASON), ops.OwnerLeft),
        (cache.CredentialUnavailable("missing"), ops.NotConnected),
        (HubRefusal(403, "forbidden"), ops.NotConnected),
        (HubTransportError("hub_unreachable"), GitHubError),
    ],
)
def test_the_actor_client_names_why_the_owners_record_does_not_open(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, expected: type[Exception]
) -> None:
    """`ops.actor_client`: an unreleased record is `NotReleased` (ADR-636), a missing record or a refusal of the hub
    `NotConnected`, a hub out of reach a retryable `GitHubError`."""

    class Failing:
        """`acting.opened` for a record that does not open: entering raises `failure`."""

        async def __aenter__(self) -> dict[str, Any]:
            raise failure

        async def __aexit__(self, *_exc: object) -> None:
            return None

    monkeypatch.setattr(acting, "opened", lambda _context, _operation, _kind: Failing())

    async def enter() -> None:
        await ops.actor_client(SimpleNamespace(), operation_of()).__aenter__()

    with pytest.raises(expected):
        asyncio.run(enter())


def test_a_resolved_record_that_goes_away_before_use_is_not_connected(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env, hub: IdentityHub) -> None:
        gone = identity.Resolved(pid("gone"), ORG_A, "org", False, "task_org", ALICE)
        request = request_of(env, params={"repo": REPO})
        token = identity.CURRENT.set(gone)
        try:
            for check in (precheck.connection, precheck.repo_access, push.check):
                with pytest.raises(CheckFailed) as failed:
                    await check(request)
                assert failed.value.code == "github_not_connected"
            env.hub.tamper.append("bad_signature")  # the hub cannot be asked for the record
            with pytest.raises(CheckFailed) as failed:
                await precheck.connection(request)
            assert failed.value.code == "upstream_error"
        finally:
            identity.CURRENT.reset(token)
        # a token GitHub refuses after the account check (revoked in between): not connected
        await env.add_ck(owner=ORG_A)
        revoked = hub.add(identity_body(token="double-revoked-token"), owner=ORG_A, kind="org")
        token = identity.CURRENT.set(identity.Resolved(revoked, ORG_A, "org", False, "task_org", ALICE))
        try:
            for check in (precheck.repo_access, push.check):
                with pytest.raises(CheckFailed) as failed:
                    await check(request)
                assert failed.value.code == "github_not_connected"
        finally:
            identity.CURRENT.reset(token)

    run(store_dsn, body, github)


# --- the formal check's cheap answer -------------------------------------------------------------------------------


def test_available_sees_records_choices_and_defaults(store_dsn: str) -> None:
    async def body(env: Env, _hub: IdentityHub) -> None:
        async def available(actor: str | None = ALICE) -> bool:
            async with env.pool.connection() as conn:
                return await identity.available(conn, operation_of(actor), session_of())

        assert await available() is False
        async with env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.credential_cache (owner_id, kind, version, record) VALUES (%s, 'github', 1, %s)",
                (BOB, Jsonb({})),
            )
        assert await available() is False  # another person's record
        assert await available(BOB) is True  # the acting user's
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.credential_cache")
        await choose(env.pool, task_choice=pid("x"))
        assert await available() is True
        await choose(env.pool, session_choice=pid("x"), task_id=pid("other-task"), session_id=pid("other-session"))
        assert await available() is False  # another task's choice
        await choose(env.pool, defaults=[("wg", WG_A, pid("x"))])
        assert await available() is True
        await choose(env.pool, defaults=[("org", ORG_A, pid("x"))])
        assert await available() is True
        await choose(env.pool, defaults=[("org", ORG_B, pid("x"))])
        assert await available() is False
        async with env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.github_identity_cache (id, owner_id, owner_kind, is_primary, version, record)"
                " VALUES (%s, %s, 'org', false, 1, '{}')",
                (pid("x"), ORG_B),
            )
        assert await available() is True

    run(store_dsn, body)


def test_the_not_reader_message_names_the_explicit_confirmation_as_repair() -> None:
    """ADR-082 section 9.1 as amended: a device that is no reader because the agent that joined an org for the person
    was replaced or disconnected is repaired only by the person's confirmation of that org by name (tool and web), and
    an admin learns that its inherited read does not count; `credentials rotate --force` is no repair of its own."""
    message = identity.NOT_READER
    assert '`agent-platform org catch-up --org <org_id> --trust "<org name>"`' in message
    assert "Settings > Connected agents > Organizations to confirm" in message
    assert "an admin's inherited read does not count" in message
    assert "also not the owner's own as an admin" in message
    assert message.startswith("The task owner's own GitHub connection")  # the owner's, whoever instructs (ADR-636)
    assert "rotate --force" not in message
    assert "use the agent tool once" not in message


def test_a_certified_platform_device_waits_only_while_a_certified_platform_reader_seals_the_key(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-470: on a certified platform device that is no `cred` reader of zed, zed's key can arrive only through the
    platform key - when a certified platform device is a `cred` reader of zed in the acting organizations (it seals
    zed's key); a key of zed it received earlier proves nothing about the epoch zed's record needs. Otherwise the key
    never arrives, and the
    person gets `NOT_READER` (the repair) at once instead of a wait that never ends. An organization device, an
    uncertified device or one without a verified platform log depends on `cache.eligible` alone."""

    async def body(env: Env, _hub: IdentityHub) -> None:
        real = book_for(env.context)
        sealer, other = pid("sealer"), pid("other")
        platform = SimpleNamespace(status=lambda device: "certified" if device == sealer else "unknown")
        readers: set[str] = set()

        def fake_book(*, org_device: bool = False, certified: bool = True, state: object = platform) -> Any:
            return SimpleNamespace(
                org_device=org_device,
                certified=certified,
                platform_state=state,
                acting_orgs=real.acting_orgs,
                log=real.log,
                excluded=real.excluded,
            )

        monkeypatch.setattr(identity, "cred_readers", lambda _states, _owner, _excluded: frozenset(readers))
        assert cache.eligible(env.context, ZED) is False
        monkeypatch.setattr(identity, "book_for", lambda _context: fake_book())
        assert identity.receives(env.context, ZED) is False  # nobody seals zed's key for the platform key
        readers.add(other)
        assert identity.receives(env.context, ZED) is False  # a reader that is no certified platform device
        readers.add(sealer)
        assert identity.receives(env.context, ZED) is True  # a certified platform device holds and seals it
        for found in (fake_book(org_device=True), fake_book(certified=False), fake_book(state=None)):
            monkeypatch.setattr(identity, "book_for", lambda _context, found=found: found)
            assert identity.receives(env.context, ZED) is False
        # a key of zed received earlier through the platform key (an older epoch) proves nothing: no sealer, no wait
        readers.clear()
        monkeypatch.setattr(identity, "book_for", lambda _context: fake_book())
        async with env.context.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.scope_key (scope, scope_id, epoch, key_ct, source)"
                " VALUES ('cred', %s, 1, %s, 'platform')",
                (ZED, b"sealed"),
            )
        assert identity.receives(env.context, ZED) is False

    run(store_dsn, body)
