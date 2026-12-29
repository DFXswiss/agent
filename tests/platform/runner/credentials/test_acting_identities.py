"""U-RUN-credentials (KOR-47 on HOT-14): the one place that opens personal connections (`credentials.acting`) also opens
every GitHub identity record for an operation - a personal record only of the acting user, never a foreign copy of
the operator's token - names co-authors by account ID and login only, and lists the humans who instructed a task."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from agent_runner.credentials import acting, cache, identities
from agent_runner.credentials.cache import CredentialUnavailable

from ..github import test_app
from .identity_kit import ORG_A, IdentityHub, deliver, identity_body, operation_of
from .kit import ALICE, BOB, Env, github_body, kit_env, make_record, pid

Body = Callable[[Env, IdentityHub], Awaitable[None]]
OPERATOR_TOKEN = "operator-double-token-1"  # not a secret: compared only


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await body(env, IdentityHub(env.hub).install())

    asyncio.run(main())


def operator_file(tmp_path: Path) -> Path:
    directory = tmp_path / "operator"
    directory.mkdir(mode=0o700)
    found = directory / "github.token"
    found.write_text(OPERATOR_TOKEN + "\n")
    found.chmod(0o600)
    return found


def test_identity_records_open_only_for_the_task_owner_and_never_as_a_foreign_copy(
    store_dsn: str, tmp_path: Path
) -> None:
    async def body(env: Env, hub: IdentityHub) -> None:
        await env.add_ck()
        await env.add_ck(owner=ORG_A)
        own = await identities.meta(env.context, hub.add(identity_body(), owner=ALICE))
        company = await identities.meta(env.context, hub.add(identity_body(login="octo-org"), owner=ORG_A, kind="org"))
        copy = await identities.meta(env.context, hub.add(identity_body(token=OPERATOR_TOKEN), owner=ALICE))
        assert own is not None
        assert company is not None
        assert copy is not None
        async with acting.opened_identity(env.context, operation_of(BOB), company) as body_:
            assert body_["login"] == "octo-org"  # a company record is no personal connection
        reasons = []
        for operation, record in ((operation_of(None), own), (operation_of(BOB), own)):  # no owner; bob's own task
            with pytest.raises(CredentialUnavailable) as refused:
                async with acting.opened_identity(env.context, operation, record):
                    pass
            reasons.append(refused.value.reason)
        assert reasons == ["no_owner", "not_owner"]
        env.hub.records[(ALICE, "github")] = make_record(github_body())  # the owner's released primary record
        await cache.fetch(env.context, ALICE, "github")
        # the person of the turn plays no part: bob's turn in alice's task opens alice's released record
        async with acting.opened_identity(env.context, operation_of(BOB, owner=ALICE), own) as body_:
            assert body_["login"] == "octo-user"
        with pytest.raises(ValueError, match="personal connection"):
            async with acting.opened_identity(env.context, operation_of(op_type="task.set_title"), own):
                pass
        env.context.config.operator_github_token_file = operator_file(tmp_path)
        env.context.config.operator_github_users = frozenset({BOB})
        with pytest.raises(CredentialUnavailable) as shared:
            async with acting.opened_identity(env.context, operation_of(), copy):
                pass
        assert shared.value.reason == "shared"
        async with env.pool.connection() as conn:
            assert await acting.primary_record_id(conn, operation_of(None)) is None
            assert await acting.primary_record_id(conn, operation_of()) is not None  # the primary record stored above

    run(store_dsn, body)


def test_the_approval_of_a_release_opens_only_the_app_of_an_organization_of_the_person(store_dsn: str) -> None:
    """ADR-1821 section 7 (2026-12-28): by the verified log, never for somebody who is no member, and never a record of
    a person."""

    async def body(env: Env, hub: IdentityHub) -> None:
        await env.add_ck()
        found = test_app.body(installations=[{"id": 41, "account": "octo-org"}])
        hub.add(found, owner=ALICE)

        async def reason(person: str, slug: str = test_app.SLUG) -> str:
            with pytest.raises(CredentialUnavailable) as closed:
                async with acting.opened_for_release(env.context, person, slug):
                    pass
            return closed.value.reason

        assert await reason(ALICE) == "missing"
        hub.add(found, owner=ORG_A, kind="org")
        assert await reason(ALICE) != "missing"  # this device holds no key of the organization's records
        await env.add_ck(owner=ORG_A)
        for person in (ALICE, BOB):
            async with acting.opened_for_release(env.context, person, test_app.SLUG) as app:
                assert (app.slug, app.user_id) == (test_app.SLUG, test_app.BOT_ID)
        assert await reason(pid("zed")) == "missing"
        assert await reason(ALICE, "another-app") == "missing"

    run(store_dsn, body)


def test_an_act_of_a_person_opens_only_an_account_of_the_persons_own(store_dsn: str, tmp_path: Path) -> None:
    """ADR-3726: the act is the person's own, so their record needs no release to a workgroup; an App and the
    operator's account, also as a copy of its token, never act."""

    async def body(env: Env, _hub: IdentityHub) -> None:
        await env.add_ck()
        env.context.config.operator_github_token_file = operator_file(tmp_path)
        env.context.config.operator_github_users = frozenset({BOB})
        own = github_body(released=())
        first = env.hub.records[(ALICE, "github")] = make_record(own)
        async with acting.opened_for_approval(env.context, ALICE) as (record, body_):
            assert (record, body_["login"]) == (first["sig"], "octo-user")
        refused = {"app_form": {"source": "app"}, "shared": {"source": "operator"}}
        cases = [*refused.items(), ("shared", {"token": OPERATOR_TOKEN})]
        for version, (reason, change) in enumerate(cases, start=2):
            env.hub.records[(ALICE, "github")] = make_record({**own, **change}, version=version)
            with pytest.raises(CredentialUnavailable) as closed:
                async with acting.opened_for_approval(env.context, ALICE):
                    pass
            assert closed.value.reason == reason

    run(store_dsn, body)


def test_an_act_of_a_person_opens_the_record_the_hub_holds_now(store_dsn: str) -> None:
    """A record the person replaced or removed opens nothing more, whatever this device still has cached. Red before:
    the cached copy opened."""

    async def body(env: Env, _hub: IdentityHub) -> None:
        await env.add_ck()
        env.hub.records[(ALICE, "github")] = make_record(github_body())
        await cache.fetch(env.context, ALICE, "github")
        present = env.hub.records[(ALICE, "github")] = make_record(github_body(login="other-user"), version=2)
        async with acting.opened_for_approval(env.context, ALICE) as (record, body_):
            assert (record, body_["login"]) == (present["sig"], "other-user")
        del env.hub.records[(ALICE, "github")]
        with pytest.raises(CredentialUnavailable) as closed:
            async with acting.opened_for_approval(env.context, ALICE):
                pass
        assert closed.value.reason == "missing"

    run(store_dsn, body)


def test_a_further_own_record_opens_only_through_the_primary_records_release(store_dsn: str) -> None:
    """ADR-636: the release lives on the owner's primary record; a `use` in a further record counts for nothing, so
    what `release-github` and the web's checkboxes show and take back is the whole release. A person's own read on
    their own device and a copy of the operator's account need no release."""

    async def body(env: Env, hub: IdentityHub) -> None:
        await env.add_ck()
        own = await identities.meta(env.context, hub.add(identity_body(), owner=ALICE))
        assert own is not None
        # a further own record opens only through the release of the owner's primary record, never through a `use` of
        # its own: that one is shown and taken back nowhere (ADR-636, the release lives on the primary record)
        second = await identities.meta(env.context, hub.add(identity_body(login="alice-two", use=None), owner=ALICE))
        assert second is not None
        for record in (own, second):  # `own` carries a `use` of its own, `second` none: both closed without a primary
            with pytest.raises(CredentialUnavailable) as closed:
                async with acting.opened_identity(env.context, operation_of(), record):
                    pass
            assert closed.value.reason == acting.NOT_RELEASED_REASON
        env.hub.records[(ALICE, "github")] = make_record(github_body(released=()))
        await cache.fetch(env.context, ALICE, "github")
        with pytest.raises(CredentialUnavailable) as unreleased:  # a primary record that names no workgroup
            async with acting.opened_identity(env.context, operation_of(), own):
                pass
        assert unreleased.value.reason == acting.NOT_RELEASED_REASON
        env.hub.records[(ALICE, "github")] = make_record(github_body(), version=2)
        await cache.fetch(env.context, ALICE, "github")
        for record, login in ((own, "octo-user"), (second, "alice-two")):
            async with acting.opened_identity(env.context, operation_of(), record) as body_:
                assert body_["login"] == login
        # the release names the operation's workgroup only
        with pytest.raises(CredentialUnavailable) as elsewhere:
            async with acting.opened_identity(env.context, operation_of(wg=pid("a/wg/elsewhere")), own):
                pass
        assert elsewhere.value.reason == acting.NOT_RELEASED_REASON
        # no release needed only for a copy of the operator's account; an operation that names itself a person's own
        # read (`own_read`, whose path went with its last producer, ADR-1316 P2) needs the release like every other
        env.hub.records[(ALICE, "github")] = make_record(github_body(released=()), version=3)
        await cache.fetch(env.context, ALICE, "github")
        reader = operation_of()
        reader.own_read = True
        with pytest.raises(CredentialUnavailable) as marked:
            async with acting.opened_identity(env.context, reader, own):
                pass
        assert marked.value.reason == acting.NOT_RELEASED_REASON
        operator_copy = await identities.meta(
            env.context, hub.add(identity_body(login="dfx-bot", use=None, source="operator"), owner=ALICE)
        )
        assert operator_copy is not None
        async with acting.opened_identity(env.context, operation_of(), operator_copy) as body_:
            assert body_["login"] == "dfx-bot"

    run(store_dsn, body)


def test_attribution_names_a_person_by_account_and_login_only(store_dsn: str, tmp_path: Path) -> None:
    async def body(env: Env, _hub: IdentityHub) -> None:
        await env.add_ck()
        await env.add_ck(owner=BOB)
        env.hub.records[(ALICE, "github")] = make_record(identity_body())
        assert await acting.attribution(env.context, ALICE) == (101, "octo-user")
        env.hub.records[(BOB, "github")] = make_record(identity_body(source="operator"), owner=BOB, author="bob")
        assert await acting.attribution(env.context, BOB) is None  # a copy of the operator's account
        assert await acting.attribution(env.context, pid("zed")) is None  # no record
        env.hub.get_refusals.append((403, {"error": "forbidden"}))
        assert await acting.attribution(env.context, pid("carol")) is None  # refused by the hub
        for bad in ({"login": "a b", "user_id": 1}, {"login": "x", "user_id": True}, {"login": "x", "user_id": 0}):
            assert acting._account(bad) is None
        env.context.config.operator_github_token_file = operator_file(tmp_path)
        env.context.config.operator_github_users = frozenset({ALICE})
        env.hub.records[(BOB, "github")] = make_record(
            identity_body(token=OPERATOR_TOKEN), owner=BOB, author="bob", version=2
        )
        await cache.fetch(env.context, BOB, "github")
        assert await acting.attribution(env.context, BOB) is None  # a foreign copy of the operator's token

    run(store_dsn, body)


def test_instructors_are_the_authors_of_the_tasks_delivered_prompts(store_dsn: str) -> None:
    async def body(env: Env, _hub: IdentityHub) -> None:
        task = pid("task/instructors")
        await deliver(env.pool, ALICE, 1, task_id=task)
        await deliver(env.pool, BOB, 2, task_id=task, state="typed")
        await deliver(env.pool, ALICE, 3, task_id=task)
        await deliver(env.pool, BOB, 5, task_id=task)
        await deliver(env.pool, pid("zed"), 4, task_id=task, state="pending")  # not delivered
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.prompt_event SET author_id = NULL WHERE scope_seq = 1")
            assert await acting.instructors(conn, task) == [BOB, ALICE]

    run(store_dsn, body)
