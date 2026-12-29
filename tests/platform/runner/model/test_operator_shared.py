"""U-RUN-model (KOR-69, ADR-090 section 3, ADR-788; KONZEPT E-73, ADR-818 section 5): shared subscriptions of users
in the operator pool. Entries `sub-<record>` come from `subscriptions.shared` of the desired state - only the records
an access order of this device names and those its live sessions are bound to or hold are opened -, are read from
verified records and serve only the organizations their row names (the one rule of the hub's list) and their sealed
`use` allows (`orgs`, or `pool` for an owner with the platform role `operator` and an organization the platform log
grants). The pool holds them alone: a token file is no entry (ADR-538).
The pool checks an entry and never chooses one: which subscription a session runs on is the hub's order."""

from __future__ import annotations

import asyncio
import contextlib
import io
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.credentials import cache, program_records, subscriptions
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused
from agent_runner.credentials.hints import HANDLERS as HINTS
from agent_runner.model import access, gateways, hosted, operator, ordered, orders, provision
from agent_runner.model.operator import Entry, Pool, Use
from agent_runner.sessions import records
from agent_runner.sessions.records import time_text
from tests.platform.kind_cases import each_kind

from ..credentials.kit import ALICE, BOB, WALL, Env, ck, kit_env, make_record
from ..credentials.subscription_kit import KIND, PROGRAM_KIND, SubscriptionHub, subscription_body
from .test_operator import Clock, token

ORG = "0b9c6a52-4a35-4c1e-9d8e-8f3a0e8d5b11"
OTHER = "1b9c6a52-4a35-4c1e-9d8e-8f3a0e8d5b12"
VALID = token(7)
Body = Callable[[Env, SubscriptionHub], Awaitable[None]]


def shared_pool(clock: Clock | None = None) -> Pool:
    return Pool(clock=clock or Clock(), wall=lambda: 5000.0)


def add_shared(
    pool: Pool,
    name: str,
    *,
    version: int = 1,
    pool_flag: bool = False,
    orgs: tuple[str, ...] = (),
    released: tuple[str, ...] = (ORG, OTHER),
) -> None:
    """A shared entry with its sealed use; `released`: the organizations the hub's row names (ADR-788)."""
    pool.shared[name] = Entry((0, 0, version, 0), VALID)
    pool.uses[name] = Use(owner=ALICE, pool=pool_flag, orgs=frozenset(orgs), version=version)
    pool.released = {**(pool.released or {}), name: frozenset(released)}


def platform(roles: set[tuple[str, str]], granted: dict[str, bool]) -> Any:
    state = SimpleNamespace(operator_subscriptions=granted)
    state.has_role = lambda user, role: (user, role) in roles
    state.operator_subscribed = lambda org: granted.get(org, False)
    return state


def test_a_shared_entry_serves_only_what_its_sealed_use_allows() -> None:
    pool = shared_pool()
    add_shared(pool, "sub-a", orgs=(ORG,))
    add_shared(pool, "sub-p", pool_flag=True)
    assert pool.allowed("sub-a", ORG)
    assert not pool.allowed("sub-a", OTHER)
    assert not pool.allowed("sub-a", None)
    assert not pool.allowed("sub-p", OTHER)  # no verified platform log yet
    pool.platform = lambda: cast(Any, platform({(ALICE, "operator")}, {OTHER: True, ORG: False}))
    assert pool.allowed("sub-p", OTHER)
    assert not pool.allowed("sub-p", ORG)  # the log revoked it
    pool.platform = lambda: cast(Any, platform(set(), {OTHER: True}))
    assert not pool.allowed("sub-p", OTHER)  # the owner is no operator
    assert not pool.allowed("nothing", ORG)
    pool.platform = lambda: None
    assert pool.serves(ORG)
    assert not pool.serves(OTHER)
    assert pool.current("sub-a") == (VALID, (0, 0, 1, 0))
    assert VALID not in repr(pool)


def test_a_shared_entry_serves_only_the_organizations_the_hub_releases_it_for() -> None:
    """ADR-788: the hub's row names the organizations the one rule of the list releases the subscription for; the
    sealed use is checked on top. `ended`: a known end of the release for an organization, never a guess."""
    pool = shared_pool()
    assert not pool.ended("sub-a", ORG)  # no list read yet: nothing has ended
    add_shared(pool, "sub-a", orgs=(ORG, OTHER), released=(OTHER,))
    assert not pool.allowed("sub-a", ORG)  # the sealed use names ORG, the hub's list does not (the owner left it)
    assert pool.allowed("sub-a", OTHER)
    # the two checks by themselves, as the runner's check of an ordered record asks them (`model.ordered.entry`)
    assert (pool.lists("sub-a", ORG), pool.lists("sub-a", OTHER), pool.lists("sub-x", OTHER)) == (False, True, False)
    assert (pool.seals("sub-a", ORG), pool.seals("sub-a", None), pool.seals("sub-x", ORG)) == (True, False, False)
    assert (pool.ended("sub-a", ORG), pool.ended("sub-a", OTHER), pool.ended("sub-a", None)) == (True, False, True)
    # the operator's pool: the platform log grants both organizations, the hub's row names one of them
    add_shared(pool, "sub-p", pool_flag=True, released=(ORG,))
    pool.platform = lambda: cast(Any, platform({(ALICE, "operator")}, {ORG: True, OTHER: True}))
    assert pool.allowed("sub-p", ORG)
    assert not pool.allowed("sub-p", OTHER)
    # still named by the hub, but the sealed use no longer allows the organization: ended as well
    add_shared(pool, "sub-b", orgs=(OTHER,), released=(ORG,))
    assert pool.ended("sub-b", ORG)
    # named and allowed: not ended; named but not opened right now (no sealed use read): not ended either
    assert not pool.ended("sub-p", ORG)
    assert pool.released is not None
    pool.released["sub-d"] = frozenset({ORG})
    assert not pool.ended("sub-d", ORG)
    # a token file is released for nobody (ADR-538), also while no list was read
    assert pool.ended("file", ORG)
    assert shared_pool().ended("file", ORG)


def test_the_own_sessions_of_a_person_are_served_by_that_persons_stated_use_alone() -> None:
    """ADR-1882, "Built: the own sessions as a use": the row names the owner and so does the sealed use. No organization
    is served by it, no other person, and no record without a stated use."""
    pool, mine, theirs = shared_pool(), operator.own(ALICE), operator.own(BOB)
    add_shared(pool, "sub-a", orgs=(ALICE,), released=(ALICE,))
    assert pool.allowed("sub-a", mine)
    assert not any(pool.allowed("sub-a", served) for served in (theirs, ORG, None))
    assert (pool.ended("sub-a", mine), pool.ended("sub-a", theirs)) == (False, True)
    assert (pool.releases_nothing(mine), pool.releases_nothing(ORG)) == (False, True)
    # the row alone or the sealed use alone serves nothing
    add_shared(pool, "sub-b", orgs=(ORG,), released=(ALICE, ORG))
    add_shared(pool, "sub-c", orgs=(ALICE, ORG), released=(ORG,))
    assert [pool.allowed(name, mine) for name in ("sub-b", "sub-c")] == [False, False]
    # another person's ID in a use gives that person nothing, and the operator's pool no own session
    add_shared(pool, "sub-d", orgs=(BOB,), released=(BOB,), pool_flag=True)
    pool.platform = lambda: cast(Any, platform({(ALICE, "operator")}, {ORG: True}))
    assert not pool.allowed("sub-d", theirs)
    for owner in (ALICE, ORG):  # a body without a use
        stated = operator._use(owner, 1, None)
        assert stated is not None
        assert not operator.sealed_allows(None, stated, operator.own(owner))


def test_the_shared_rows_of_the_desired_state_and_a_sealed_use_are_checked() -> None:
    record = "01930099-0000-7000-8000-0000000000c1"
    rows = [
        {"subscription_id": record, "owner_id": ALICE, "orgs": [ORG]},
        {"subscription_id": "x", "owner_id": ALICE, "orgs": [ORG]},
        {"subscription_id": record, "orgs": [ORG]},
        {"subscription_id": record, "owner_id": ALICE},  # a hub before ADR-788: never widened to every organization
        {"subscription_id": record, "owner_id": ALICE, "orgs": "x"},
        {"subscription_id": record, "owner_id": ALICE, "orgs": ["x"]},
        {"subscription_id": record, "owner_id": ALICE, "orgs": []},  # refused by the contract: no release, no end
        "junk",
    ]
    found = operator.listed_shared({"subscriptions": {"api": 5, "shared": rows}})
    # a row without valid `orgs` is kept with None: it releases nothing, and it is no known end either
    assert found == [
        (record, ALICE, frozenset({ORG})),
        (record, ALICE, None),
        (record, ALICE, None),
        (record, ALICE, None),
        (record, ALICE, None),
    ]
    assert operator.listed_shared({"subscriptions": {"api": 5, "shared": []}}) == []  # a list without rows
    for desired in (None, {}, {"subscriptions": None}, {"subscriptions": {"shared": "x"}}):
        assert operator.listed_shared(desired) is None  # no list at all
    assert operator._use(ALICE, 1, {"pool": True, "orgs": [ORG]}) == Use(ALICE, True, frozenset({ORG}), 1)
    for value in ("x", {"pool": "yes", "orgs": []}, {"pool": False, "orgs": "x"}, {"pool": False, "orgs": ["x"]}):
        assert operator._use(ALICE, 1, value) is None
    # a body without a use names its owner alone: an organization's serves it, a person's nobody
    assert operator._use(ORG, 1, None) == Use(ORG, False, frozenset({ORG}), 1)


def test_the_rows_of_one_program_are_never_those_of_the_other() -> None:
    """A row names its `kind` towards a runner that knows both programs; one without it is the first program's. The
    pool holds the first program's alone, `model.ordered` reads the second one's."""
    first, second = "01930099-0000-7000-8000-0000000000c1", "01930099-0000-7000-8000-0000000000c2"
    rows = [
        {"subscription_id": first, "owner_id": ALICE, "orgs": [ORG]},
        {"subscription_id": first, "owner_id": ALICE, "orgs": [ORG], "kind": KIND},
        {"subscription_id": second, "owner_id": ALICE, "orgs": [ORG], "kind": PROGRAM_KIND},
        {"subscription_id": second, "owner_id": ALICE, "orgs": [ORG], "kind": "another"},
    ]
    desired = {"subscriptions": {"api": 11, "shared": rows}}
    assert operator.listed_shared(desired) == [(first, ALICE, frozenset({ORG}))] * 2
    assert operator.listed_shared(desired, PROGRAM_KIND) == [(second, ALICE, frozenset({ORG}))]
    assert operator.listed_shared(None, PROGRAM_KIND) is None


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await env.add_ck()
            await body(env, SubscriptionHub(env.hub).install())

    asyncio.run(main())


def on_record(record: str) -> dict[str, Any]:
    """An access order for the further subscription `record`, as the hub sends it."""
    return {
        "seq": 1,
        "kind": "subscription",
        "source": "shared",
        "subscription_id": record,
        "wait": None,
        "cause": {"trigger": "start", "reason": None},
    }


def listing(
    monkeypatch: pytest.MonkeyPatch,
    rows: list[tuple[str, str]],
    orgs: tuple[str, ...] | None = (ORG,),
    *,
    ordered: bool = True,
) -> None:
    """The desired state lists `rows`, each released for `orgs` (None: rows of a hub before ADR-788, without them),
    and a session of this device is ordered onto each (`ordered` false: listed, but ordered for nobody)."""
    named = {} if orgs is None else {"orgs": list(orgs)}
    shared = [{"subscription_id": record, "owner_id": owner, **named} for record, owner in rows]
    sessions = [{"session_id": f"session-{n}", "access": on_record(record)} for n, (record, _owner) in enumerate(rows)]
    desired = {"subscriptions": {"api": 6, "shared": shared}, "sessions": sessions if ordered else []}
    monkeypatch.setattr(
        gateways, "running_service", lambda _context: SimpleNamespace(env=SimpleNamespace(desired=desired))
    )


def test_the_pool_is_made_for_listed_shared_subscriptions(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        assert operator._desired(context) is None  # no session service
        assert operator.ensure(SimpleNamespace(config=None)) is None
        assert await operator.refreshed(context) is None
        record = hub.add(subscription_body(token=VALID, use={"pool": False, "orgs": [ORG]}), owner=ALICE)
        listing(monkeypatch, [(record, ALICE)])
        pool = await operator.refreshed(context)
        assert pool is not None
        assert operator.ensure(context) is pool
        name = "sub-" + record
        assert sorted(pool.shared) == [name]
        assert pool.current(name) == (VALID, (0, 0, 1, 0))
        assert (pool.allowed(name, ORG), pool.allowed(name, OTHER)) == (True, False)
        assert (pool.serves(ORG), pool.serves(OTHER)) == (True, False)
        before = pool.shared[name]
        await operator.refresh_shared(context, pool)
        assert pool.shared[name] is before  # the same version is not opened again
        # but its author is checked again: one that is no writer any more (a new pairing replaced the agent that wrote
        # it, ADR-082 section 9.14) takes the entry out of the pool, and no session is offered it
        verify = subscriptions.verify

        async def refused(*_args: object) -> Any:
            raise RecordRefused("author_not_writer")

        monkeypatch.setattr(subscriptions, "verify", refused)
        await operator.refresh_shared(context, pool)
        assert pool.shared == {}
        assert f"shared_unusable id={record} reason=invalid" in context.log.getvalue()
        monkeypatch.setattr(subscriptions, "verify", verify)
        await operator.refresh_shared(context, pool)
        assert sorted(pool.shared) == [name]  # a writer again (re-signed): opened and back
        # listed, but no order of this device names it: the record is not opened and is no entry (ADR-818 section 5)
        listing(monkeypatch, [(record, ALICE)], ordered=False)
        await operator.refresh_shared(context, pool)
        assert (pool.shared, pool.uses, pool.released) == ({}, {}, {name: frozenset({ORG})})
        listing(monkeypatch, [(record, ALICE)])
        await operator.refresh_shared(context, pool)
        assert sorted(pool.shared) == [name]
        # no longer listed: no entry
        listing(monkeypatch, [])
        await operator.refresh_shared(context, pool)
        assert pool.shared == {}

    run(store_dsn, body)


def test_the_hubs_list_names_the_organizations_of_each_shared_subscription(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-788: `Pool.released` follows the rows' `orgs`; a row of a hub before ADR-788 releases nothing and is no
    known end, and neither is a missing list."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        record = hub.add(subscription_body(token=VALID, use={"pool": False, "orgs": [ORG]}), owner=ALICE)
        name = "sub-" + record
        listing(monkeypatch, [(record, ALICE)])
        pool = await operator.refreshed(context)
        assert pool is not None
        assert pool.released == {name: frozenset({ORG})}
        # the hub releases it for another organization only - its sealed use still names ORG, but no session of ORG
        # gets it, and a session bound to it there has an ended release
        listing(monkeypatch, [(record, ALICE)], orgs=(OTHER,))
        await operator.refresh_shared(context, pool)
        assert sorted(pool.shared) == [name]
        assert not pool.allowed(name, ORG)
        assert pool.ended(name, ORG)
        # listed by a hub before ADR-788 (no `orgs`): read, but no choice for a new session; a running one stays by its
        # sealed use and has no known end
        listing(monkeypatch, [(record, ALICE)], orgs=None)
        await operator.refresh_shared(context, pool)
        assert (sorted(pool.shared), pool.released, pool.unknown) == ([name], {}, frozenset({name}))
        assert not pool.allowed(name, ORG)
        assert not pool.ended(name, ORG)
        assert (pool.former(name, ORG), pool.former(name, OTHER)) == (True, False)
        # no longer listed: no entry
        listing(monkeypatch, [])
        await operator.refresh_shared(context, pool)
        assert pool.shared == {}
        assert pool.released == {}
        # no list at all (no session service): nothing is known, so nothing has ended
        monkeypatch.setattr(gateways, "running_service", lambda _context: None)
        await operator.refresh_shared(context, pool)
        assert cast(Any, pool).released is None
        assert not pool.ended(name, ORG)

    run(store_dsn, body)


def test_a_binding_to_a_shared_subscription_is_seen_after_a_restart(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a restart a pool of shared subscriptions only is not built before its first use; `bound` builds it
    (`ensure`), so the binding of a session still running on it is seen (no own subscription is assumed)."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        record = hub.add(subscription_body(token=VALID, use={"pool": False, "orgs": [ORG]}), owner=ALICE)
        sid = SID
        async with env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.operator_binding (session_id, file_name) VALUES (%s, %s)", (sid, "sub-" + record)
            )
        assert await operator.bound(context, sid) is None  # nothing listed: no pool
        listing(monkeypatch, [(record, ALICE)])
        assert operator.pool_for(context) is None  # restarted: not built yet
        assert await operator.bound(context, sid) == "sub-" + record

    run(store_dsn, body)


def test_a_listed_record_that_cannot_serve_is_no_entry(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A person's record without a use is read like one with the empty use: it opens, and serves no organization, also
    when the hub's list names one."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        use = {"pool": False, "orgs": [ORG]}
        logged_out = hub.add(subscription_body(token=None, use=use), owner=ALICE)
        unused = hub.add(subscription_body(token=VALID), owner=ALICE)
        primary = hub.add(subscription_body(token=VALID, use=use), owner=ALICE, primary=True)
        theirs = hub.add(subscription_body(token=VALID, use=use), owner=ALICE)
        broken = "01930099-0000-7000-8000-0000000000c9"
        hub.served[broken] = hub.served[unused].__class__(
            ALICE, False, make_record(subscription_body(), owner=ALICE, kind=KIND, record_id=broken, key=ck(BOB))
        )
        missing = "01930099-0000-7000-8000-0000000000ca"
        hub.refusals[missing] = (403, {"error": "forbidden"})
        rows = [
            (logged_out, ALICE),
            (unused, ALICE),
            (primary, ALICE),
            (theirs, BOB),
            (broken, ALICE),
            (missing, ALICE),
        ]
        listing(monkeypatch, rows)
        pool = await operator.refreshed(context)
        assert pool is not None
        assert set(pool.shared) == {"sub-" + unused}
        assert pool.lists("sub-" + unused, ORG)
        assert not pool.seals("sub-" + unused, ORG)
        assert not pool.serves(ORG)
        assert pool.ended("sub-" + unused, ORG)
        log = context.log.getvalue()
        assert f"shared_unusable id={logged_out} reason=unused" in log
        assert f"shared_unusable id={broken} reason=invalid" in log
        assert f"shared_unusable id={missing} reason=fetch" in log
        asked = hub.asked.count(missing)
        await operator.refresh_shared(context, pool)
        assert hub.asked.count(missing) == asked  # not asked again within FETCH_RETRY_S
        pool.failed[missing] -= operator.FETCH_RETRY_S
        await operator.refresh_shared(context, pool)
        assert hub.asked.count(missing) == asked + 1

    run(store_dsn, body)


SID = "01930005-0000-7000-8000-000000000001"


def test_a_bound_session_whose_use_no_longer_allows_its_organization_is_never_moved_by_this_device(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-788 section 4 and ADR-818 section 1, through the real `refresh_shared`: the sealed use of the record a
    session without an order is bound to no longer allows its organization, while the hub's list still names the
    organization. No order names the record - the hub sends none, or none for this session -, so it is opened for
    the binding: only the opened record shows the sealed use. The gateway never keeps that token (`ENDED`) - and this
    device takes no other entry in its place, though another listed subscription would serve the organization: that
    one is not even opened, and what the session runs on next is the hub's order. Red before: without an order no
    record was opened, the pool knew no sealed use, and the session kept the token (`KEEP`)."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        record = hub.add(subscription_body(token=VALID, use={"pool": False, "orgs": [ORG]}), owner=ALICE)
        other = hub.add(subscription_body(token=token(8), use={"pool": False, "orgs": [ORG]}), owner=BOB)
        name = "sub-" + record
        rows = [
            {"subscription_id": listed, "owner_id": owner, "orgs": [ORG]}
            for listed, owner in ((record, ALICE), (other, BOB))
        ]
        senv = SimpleNamespace(
            context=context, catalog=None, desired=None, log=lambda text: context.log.write(text + "\n")
        )
        session = SimpleNamespace(id=SID, org_id=ORG, owner_id=ALICE, model_id=None, parent_id=None, depth=1)

        async def target(api: int, *sessions: Any) -> Any:
            desired = {"subscriptions": {"api": api, "shared": rows}, "sessions": list(sessions)}
            service = SimpleNamespace(env=SimpleNamespace(desired=desired))
            monkeypatch.setattr(gateways, "running_service", lambda _context: service)
            return await gateways.bound_target(cast(Any, senv), cast(Any, session), name)

        monkeypatch.setattr(access, "upstream_anthropic", lambda _context: "https://upstream.invalid")
        monkeypatch.setattr(provision, "owner_credential", lambda **_kw: {"auth_value": "x"})
        monkeypatch.setattr(gateways, "running_service", lambda _context: SimpleNamespace(env=senv))
        senv.desired = {"subscriptions": {"api": 5, "shared": rows}, "sessions": []}
        pool = operator.ensure(context)
        assert pool is not None
        await operator.bind(context, pool, SID, name)
        # the sealed use allows the organization: the session stays on the entry, provisioned from its current token
        stamp = access.Stamp("subscription", ALICE, operator=(name, (0, 0, 1, 0)))
        assert await target(5) == (stamp, {"auth_value": "x"})
        assert (sorted(pool.shared), pool.uses[name].orgs) == ([name], frozenset({ORG}))
        # the owner seals another use: the new version of the record no longer allows the session's organization
        hub.add(subscription_body(token=VALID, use={"pool": False, "orgs": [OTHER]}), owner=ALICE, version=2,
                record_id=record)  # fmt: skip
        await subscriptions.sync_owner(context, ALICE)
        for api, sessions in ((5, ()), (6, ()), (6, ({"session_id": SID},))):
            assert await target(api, *sessions) == gateways.ENDED
        assert pool.uses[name].orgs == frozenset({OTHER})
        assert context.log.getvalue().count(f"shared_release_ended session_id={SID} file={name}") == 3
        # ... also while the platform log lets the organization use the pool: the ended entry is taken away all the
        # same, and no other one is taken in its place
        pool.platform = lambda: cast(Any, platform(set(), {ORG: True}))
        assert (pool.serves(ORG), await target(5)) == (True, gateways.ENDED)
        # no other entry was taken in its place: the session is bound as it was, and the listed subscription that
        # would serve its organization was never fetched or opened
        assert (pool.bindings, sorted(pool.shared), hub.asked.count(other)) == ({SID: name}, [name], 0)

    run(store_dsn, body)


def test_a_bound_session_whose_organization_no_entry_serves_any_more(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-788 section 4 for a session without an order (a hub that sends none, ADR-818 section 7) when nothing of the
    pool serves its organization any more: an ended release takes the token away (`ENDED`); a list with a row the
    runner cannot read leaves it unknown, so the gateway keeps what it holds (`KEEP`, told once); a token file is
    released for nobody (ADR-538), so its session loses the token at once. This device looks for no other entry."""
    pool = shared_pool()
    add_shared(pool, "sub-a", orgs=(OTHER,))
    lines: list[str] = []
    pool.log = lines.append

    async def refreshed(_context: Any) -> Pool:
        return pool

    monkeypatch.setattr(operator, "refreshed", refreshed)
    context = SimpleNamespace(log=io.StringIO())
    env = SimpleNamespace(context=context, catalog=None, desired=None, log=lambda text: context.log.write(text + "\n"))
    session = SimpleNamespace(id="s1", org_id=ORG, owner_id=ALICE, model_id=None, parent_id=None, depth=1)

    def target(name: str) -> Any:
        return asyncio.run(gateways.bound_target(cast(Any, env), cast(Any, session), name))

    assert not pool.serves(ORG)
    # the only entry is sealed for another organization: the release of `sub-a` ended for this session
    assert target("sub-a") == gateways.ENDED
    assert "shared_release_ended session_id=s1 file=sub-a" in context.log.getvalue()
    # the hub's list held a row the runner could not read and does not name the entry: unknown, the gateway keeps it
    pool.released = {}
    pool.partial = True
    assert target("sub-a") == gateways.KEEP
    assert target("sub-a") == gateways.KEEP
    assert lines == ["runner.model shared_list_unreadable session_id=s1 file=sub-a"]
    assert "sub-a" in pool.shared  # nothing was taken away, and nothing else was taken
    # a session still bound to a token file: its token is taken away, also with a list that is not complete
    assert target("f") == gateways.ENDED
    assert "shared_release_ended session_id=s1 file=token_file" in context.log.getvalue()


def test_a_session_bound_to_a_further_subscription_keeps_what_it_holds_without_an_order(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-818 section 7: towards a hub that sends no orders (`subscriptions.api` below 6) and for a session whose
    entry carries none, a session that already runs keeps what its gateway holds. A session bound to a further
    subscription is the hard case: no order names its record. `refresh_shared` - the real one here - opens the
    record for the binding, so the session is renewed from the same entry; and while the record cannot be opened
    right now the entry leaves the pool, nothing else of the pool serves the organization, and the access looked
    revoked. It is not: the hub's list still names the subscription for the session, and this device knows nothing
    against it. The release that really ended still takes the token away (ADR-788 section 4)."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        record = hub.add(subscription_body(token=VALID, use={"pool": False, "orgs": [ORG]}), owner=ALICE)
        name = "sub-" + record
        row = {"subscription_id": record, "owner_id": ALICE, "orgs": [ORG]}
        entry = {"session_id": SID, "access": on_record(record)}
        senv = SimpleNamespace(
            context=context, catalog=None, desired=None, log=lambda text: context.log.write(text + "\n")
        )
        session = SimpleNamespace(id=SID, org_id=ORG, owner_id=ALICE, model_id=None, parent_id=None, depth=1)

        async def target(desired: dict[str, Any]) -> Any:
            service = SimpleNamespace(env=SimpleNamespace(desired=desired))
            monkeypatch.setattr(gateways, "running_service", lambda _context: service)
            return await gateways.bound_target(cast(Any, senv), cast(Any, session), name)

        def state(api: int, *sessions: Any, shared: tuple[Any, ...] = (row,)) -> dict[str, Any]:
            return {"subscriptions": {"api": api, "shared": list(shared)}, "sessions": list(sessions)}

        monkeypatch.setattr(access, "upstream_anthropic", lambda _context: "https://upstream.invalid")
        monkeypatch.setattr(provision, "owner_credential", lambda **_kw: {"auth_value": "x"})
        # ordered onto it: the record is opened, and the session is provisioned from it
        stamp = access.Stamp("subscription", ALICE, operator=(name, (0, 0, 1, 0)))
        assert await target(state(6, entry)) == (stamp, {"auth_value": "x"})
        pool = operator.pool_for(context)
        assert pool is not None
        assert sorted(pool.shared) == [name]
        await operator.bind(context, pool, SID, name)
        # a hub that sends no orders - whatever the entry carries - and a hub that sent none for this session: the
        # record the session is bound to is opened all the same, and the session stays on the same entry
        unordered = (state(5, entry), state(5), state(6), state(6, {"session_id": SID}))
        for desired in unordered:
            assert await target(desired) == (stamp, {"auth_value": "x"})
            assert (sorted(pool.shared), sorted(pool.uses), pool.serves(ORG)) == ([name], [name], True)
        # the record cannot be opened right now (its author does not verify): the entry leaves the pool, nothing of
        # the pool serves the organization - and the gateway keeps what it holds, because the list still names it
        verify = subscriptions.verify

        async def refused(*_args: object) -> Any:
            raise RecordRefused("author_not_writer")

        monkeypatch.setattr(subscriptions, "verify", refused)
        for desired in unordered:
            assert await target(desired) == gateways.KEEP
            assert (pool.shared, pool.uses, pool.serves(ORG)) == ({}, {}, False)
        log = context.log.getvalue()
        assert log.count(f"operator_entry_kept session_id={SID} file={name}") == 1  # told once, not per renewal
        assert "shared_release_ended" not in log
        monkeypatch.setattr(subscriptions, "verify", verify)
        # a row of a hub before ADR-788 (no `orgs`) releases nothing for a new session and has no known end: the
        # session already running on it stays by its sealed use
        former = state(5, shared=({"subscription_id": record, "owner_id": ALICE},))
        assert await target(former) == (stamp, {"auth_value": "x"})
        assert pool.unknown == frozenset({name})
        # the list no longer releases it for the session's organization, or no longer names it: the release ended
        assert await target(state(5, shared=({**row, "orgs": [OTHER]},))) == gateways.ENDED
        assert await target(state(5, shared=())) == gateways.ENDED
        assert f"shared_release_ended session_id={SID} file={name}" in context.log.getvalue()

    run(store_dsn, body)


TASK = "01930005-0000-7000-8000-0000000000f1"
WAITS = {"seq": 2, "kind": None, "cause": {"trigger": "start", "reason": None}}
"""An access order without an access that waits (`wait` added with its `until`), as the hub sends it."""


async def holding(env: Env, holder: str | None, depth: int = 0) -> Any:
    """Session `SID` of `ORG`, running, whose row keeps `holder` as what its gateway holds (`access.keep_held`; None:
    not known), as the real store has it after a restart of the daemon (no stamp); the session as a renewal reads it."""
    async with env.pool.connection() as conn:
        await records.insert(
            conn,
            session_id=SID,
            task_id=TASK,
            org_id=ORG,
            wg_id=ORG,
            parent_id=None,
            depth=depth,
            owner_id=ALICE,
            created_at=datetime.now(UTC),
        )
        await conn.execute("UPDATE runner.session SET state = 'working' WHERE id = %s", (SID,))
    kind = None if holder is None else "subscription"
    await access.keep_held(SimpleNamespace(context=env.context), SID, holder, kind)
    return SimpleNamespace(id=SID, org_id=ORG, owner_id=ALICE, model_id=None, parent_id=None, depth=depth)


def renewing(monkeypatch: pytest.MonkeyPatch, context: Any, shared: list[Any], *sessions: Any) -> Any:
    """The session service's environment of a renewal: the hub lists `shared` and the `sessions`; the body of a
    provisioning is a stand-in (`provision.owner_credential`)."""
    senv = SimpleNamespace(context=context, catalog=None, log=lambda text: context.log.write(text + "\n"))
    senv.desired = {"subscriptions": {"api": 6, "shared": shared}, "sessions": list(sessions)}
    monkeypatch.setattr(gateways, "running_service", lambda _context: SimpleNamespace(env=senv))
    monkeypatch.setattr(access, "upstream_anthropic", lambda _context: "https://upstream.invalid")
    monkeypatch.setattr(provision, "owner_credential", lambda **_kw: {"auth_value": "x"})
    return senv


@pytest.mark.parametrize("binding", ["replaced", "dropped"])
def test_the_shared_entry_a_session_holds_by_its_row_is_checked_whatever_its_binding_says(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, binding: str
) -> None:
    """Review 2 of #2349 at 24396739, finding 2, through the real `refresh_shared`, the real records and the real
    store: the gateway of a session without an order holds the shared entry `A` by its row (`held_holder`, written once
    the guest took it), while an order replaced its binding by entry `B` (`replaced`) or dropped it (`dropped`) before
    a delivery that never completed, and the daemon restarted (no stamp). The renewal opens `A` all the same
    (`operator._installed`): the session stays on it while its sealed use allows the organization, and once the owner
    seals a use without it the release ended and the access is taken away (`ENDED`). Red before: only the ordered and
    the bound records were opened, so `A` was no entry and its revoked use was never seen."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        use = {"pool": False, "orgs": [ORG]}
        held, other = (hub.add(subscription_body(token=n, use=use), owner=ALICE) for n in (VALID, token(8)))
        name = "sub-" + held
        rows = [{"subscription_id": record, "owner_id": ALICE, "orgs": [ORG]} for record in (held, other)]
        senv = renewing(monkeypatch, context, rows, {"session_id": SID})
        session = await holding(env, "entry:" + name)
        pool = operator.ensure(context)
        assert pool is not None
        if binding == "replaced":
            await operator.bind(context, pool, SID, "sub-" + other)
        stamp = access.Stamp("subscription", ALICE, operator=(name, (0, 0, 1, 0)))
        assert await gateways._subscription_target(cast(Any, senv), session, None) == (stamp, {"auth_value": "x"})
        assert pool.uses[name].orgs == frozenset({ORG})
        hub.add(subscription_body(token=VALID, use={"pool": False, "orgs": [OTHER]}), owner=ALICE, version=2,
                record_id=held)  # fmt: skip
        await subscriptions.sync_owner(context, ALICE)
        assert await gateways._subscription_target(cast(Any, senv), session, None) == gateways.ENDED
        assert pool.uses[name].orgs == frozenset({OTHER})
        assert f"shared_release_ended session_id={SID} file={name}" in context.log.getvalue()

    run(store_dsn, body)


@pytest.mark.parametrize("holder", ["entry", "unknown"])
def test_a_waiting_subagent_is_checked_on_the_entry_its_gateway_holds_never_on_its_binding(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, holder: str
) -> None:
    """Review 2 of #2349 at 24396739, finding 3, through the real `refresh_shared`, the real records and the real
    store: a subagent whose order waits without an access keeps what its gateway holds only while that is released for
    it. Its row holds entry `A` (`entry`), or no known holder (`unknown`: a change from `A` to `B` whose delivery was
    never confirmed), and its binding names `B`, whose release stands. The installed `A` is checked
    (`gateways._waiting`): kept while its sealed use allows the organization, taken away once the owner seals a use
    without it (`ENDED`). For an unknown holder the one entry known for it, the bound `B`, is tested; its release
    stands, so the gateway keeps what it holds (`bound_holder_unknown_kept`): only an order or a verified end of a
    release takes it away (the owner's decision on #2371). Red before: the binding `B` was checked for the known holder
    `A`, and the subagent kept the token of `A`."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        use = {"pool": False, "orgs": [ORG]}
        held, bound = (hub.add(subscription_body(token=n, use=use), owner=ALICE) for n in (VALID, token(8)))
        name = "sub-" + held
        rows = [{"subscription_id": record, "owner_id": ALICE, "orgs": [ORG]} for record in (held, bound)]
        given = {**WAITS, "wait": {"until": time_text(time.time() + 3600), "dfx_choice": False}}
        senv = renewing(monkeypatch, context, rows, {"session_id": SID, "access": given})
        session = await holding(env, "entry:" + name if holder == "entry" else None, depth=1)
        pool = operator.ensure(context)
        assert pool is not None
        await operator.bind(context, pool, SID, "sub-" + bound)
        order = orders.parse(given)

        async def waits() -> Any:
            return await gateways._without_access(cast(Any, senv), session, order)

        assert await waits() == gateways.KEEP
        hub.add(subscription_body(token=VALID, use={"pool": False, "orgs": [OTHER]}), owner=ALICE, version=2,
                record_id=held)  # fmt: skip
        await subscriptions.sync_owner(context, ALICE)
        log = context.log.getvalue
        if holder == "unknown":
            assert await waits() == gateways.KEEP
            assert f"bound_holder_unknown_kept session_id={SID} seq=2" in log()
            assert "shared_release_ended" not in log()
            return
        assert await waits() == gateways.ENDED
        assert f"shared_release_ended session_id={SID} file={name} seq=2" in log()
        assert pool.bindings == {SID: "sub-" + bound}  # the binding was never what was checked

    run(store_dsn, body)


def test_a_waiting_subagent_without_a_daemon_context_keeps_what_it_holds() -> None:
    """`gateways._waiting` without a daemon context: no pool and no row can be read, so the gateway keeps what it
    holds (`KEEP`)."""
    given = {**WAITS, "wait": {"until": time_text(time.time() + 3600), "dfx_choice": False}}
    session = SimpleNamespace(id=SID, org_id=ORG, owner_id=ALICE, model_id=None, parent_id=None, depth=1)
    env = SimpleNamespace(context=None, log=lambda _text: None)
    found = asyncio.run(gateways._without_access(cast(Any, env), cast(Any, session), orders.parse(given)))
    assert found == gateways.KEEP


@pytest.mark.parametrize("kind", ["api_key", "subscription"])
def test_a_renewal_without_an_order_or_a_daemon_context_follows_the_stored_kind(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """`gateways.holding` without a daemon context: no stamp and no row can be read, so the session's owner on the
    stored kind is the answer (`_held_session` keeps the session as it is), and `target` without an order renews the
    session itself through its owner's path (`owner_target`), for an API key and for a subscription alike."""
    session = SimpleNamespace(id=SID, org_id=ORG, owner_id=ALICE, model_access=kind, depth=1, vm_id=None)
    env = SimpleNamespace(context=None, desired=None, log=lambda _text: None)
    owner = (access.Stamp(kind, ALICE), None)

    async def owner_target(_env: Any, renewed: Any, _wanted: Any) -> Any:
        assert renewed is session
        return owner

    monkeypatch.setattr(gateways, "owner_target", owner_target)
    held = asyncio.run(gateways.holding(cast(Any, env), cast(Any, session)))
    assert held == gateways.Holding("owner:" + ALICE, kind)
    assert held.owner(cast(Any, session)) == ALICE
    assert asyncio.run(gateways.target(cast(Any, env), cast(Any, session), (None, None))) == owner


@pytest.mark.parametrize("kept", ["unknown", "entry", "own_key", "own_unknown_kind", "stamp"])
def test_what_the_gateway_holds_is_answered_in_one_place(store_dsn: str, kept: str) -> None:
    """`gateways.holding`, the one answer of what the gateway of a session holds (owner order on #2371 after Review 2
    at 2fa4fcf3): through the real store after a restart of the daemon, the holder and access kind the session's row
    keeps - not known (`unknown`), an entry of the pool (`entry`, on a subscription), the owner's own API key
    (`own_key`), an owner holder whose kind is not known (`own_unknown_kind`) -, and a stamp the guest confirmed in this
    daemon over the row (`stamp`). Its `entry` and `owner` are what every comparison, renewal and target reads."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        name = "sub-01930005-0000-7000-8000-0000000000a1"
        holder = {"entry": "entry:" + name, "own_key": "owner:" + ALICE, "own_unknown_kind": "owner:" + ALICE}
        session = await holding(env, holder.get(kept, "entry:" + name if kept == "stamp" else None))
        senv: Any = SimpleNamespace(context=env.context)
        if kept in ("own_key", "own_unknown_kind"):
            await access.keep_held(senv, SID, "owner:" + ALICE, "api_key" if kept == "own_key" else None)
        stamp = access.Stamp("api_key", ALICE, version=3)
        if kept == "stamp":
            access.provisions(env.context).stamps[SID] = stamp
        found = await gateways.holding(senv, session)
        expected = {
            "unknown": gateways.Holding(None, None),
            "entry": gateways.Holding("entry:" + name, "subscription"),
            "own_key": gateways.Holding("owner:" + ALICE, "api_key"),
            "own_unknown_kind": gateways.Holding("owner:" + ALICE, None),
            "stamp": gateways.Holding(access.holder_of(stamp), "api_key", stamp),
        }[kept]
        assert found == expected
        assert found.entry == {"unknown": access.UNKNOWN_HOLDER, "entry": name}.get(kept)
        owner = {"unknown": access.UNKNOWN_HOLDER, "entry": None}.get(kept, ALICE)
        assert found.owner(session) == owner

    run(store_dsn, body)


RESTARTED = [
    ("waiting", "entry", gateways.ENDED),
    ("waiting", "unknown", gateways.ENDED),
    ("waiting", "own", gateways.KEEP),
    ("waiting", "none", gateways.KEEP),
    ("renewal", "entry", gateways.ENDED),
    ("renewal", "unknown", gateways.ENDED),
]
"""`(path, held, target)` of `test_a_restarted_daemon_without_a_pool_checks_a_held_shared_entry_against_the_list`."""


@pytest.mark.parametrize(("path", "held", "expected"), RESTARTED)
def test_a_restarted_daemon_without_a_pool_checks_a_held_shared_entry_against_the_list(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, path: str, held: str, expected: str
) -> None:
    """Review 2 of #2371 at df351373, finding 1, on a fresh daemon context (no pool) and the real
    store: the hub's complete list of shared subscriptions is empty now. A session whose row holds the shared entry `A`
    (`entry`), or whose holder is unknown while the store binds it to `A` (`unknown`), makes the pool
    (`operator.ensure`, `gateways._pool_evidence`) and has the list evaluated against `A`: a waiting subagent loses it
    (`ENDED`, also for the unknown holder: a verified end, `gateways._waiting`), and so does a session without an order
    (`ENDED` through `bound_target` or `_unknown_bound`). A session that never held a shared entry - its owner's own
    record (`own`) or no known holder and no binding (`none`) - makes no pool and keeps what it holds (`KEEP`). Red
    before: without a pool `_waiting` kept `A`, and the renewal took the path of the owner's own record."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        name = "sub-01930005-0000-7000-8000-0000000000a1"
        given = {**WAITS, "wait": {"until": time_text(time.time() + 3600), "dfx_choice": False}}
        entry = {"session_id": SID, "access": given} if path == "waiting" else {"session_id": SID}
        senv = renewing(monkeypatch, context, [], entry)
        holder = {"entry": "entry:" + name, "own": "owner:" + ALICE}.get(held)
        session = await holding(env, holder, depth=1 if path == "waiting" else 0)
        if held == "unknown":
            async with env.pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO runner.operator_binding (session_id, file_name) VALUES (%s, %s)", (SID, name)
                )
        assert operator.pool_for(context) is None  # a fresh daemon
        found: Any
        if path == "waiting":
            found = await gateways._without_access(cast(Any, senv), session, orders.parse(given))
        else:
            found = await gateways._subscription_target(cast(Any, senv), session, None)
        assert found == expected
        assert (operator.pool_for(context) is None) == (held in ("own", "none"))

    run(store_dsn, body)


@pytest.mark.parametrize("path", ["waiting", "renewal"])
def test_a_move_off_the_pool_interrupted_before_its_delivery_withdraws_the_session_once_every_release_ended(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Review 2 of #2371 at 1b197332, finding 2, through the real `bind`, `unbind`, `before_delivery` and store: a
    subagent on the shared entry `A` gets an order for its owner's own subscription, which unbinds it
    (`_ordered_entry`) and clears its holder before the delivery (`access.before_delivery`); the daemon stops before
    the guest took it, so the guest may still hold `A`. A fresh daemon (no pool) whose list of
    shared subscriptions is empty now finds neither holder nor binding, but the session's origin on the pool
    (`runner.operator_origin`, kept by `unbind`, `operator.used_pool`): it makes the pool, and since the list releases
    nothing for the organization any more - a verified end of whatever entry the guest may hold
    (`operator.Pool.releases_nothing`) - withdraws the session (`ENDED`) while its order waits and without an order.
    Red before: `_shared_held` was false and the gateway kept `A` (`KEEP`) although its release ended."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        name = "sub-01930005-0000-7000-8000-0000000000a1"
        row = {"subscription_id": name.removeprefix("sub-"), "owner_id": ALICE, "orgs": [ORG]}
        given = {**WAITS, "wait": {"until": time_text(time.time() + 3600), "dfx_choice": False}}
        entry = {"session_id": SID, "access": given} if path == "waiting" else {"session_id": SID}
        renewing(monkeypatch, context, [row], entry)
        session = await holding(env, "entry:" + name, depth=1)
        pool = operator.ensure(context)
        assert pool is not None
        await operator.bind(context, pool, SID, name)
        # the order for the owner's own subscription: unbound, then the write-ahead of its delivery, never completed
        await operator.unbind(context, SID)
        await access.before_delivery(SimpleNamespace(context=context), SID, "owner:" + ALICE, "subscription")
        assert await access.held(SimpleNamespace(context=context), SID) is None
        assert await operator.stored_binding(context, SID) is None
        delattr(context, operator.ATTRIBUTE)  # a fresh daemon
        senv = renewing(monkeypatch, context, [], entry)
        found: Any
        if path == "waiting":
            found = await gateways._without_access(cast(Any, senv), session, orders.parse(given))
        else:
            found = await gateways._subscription_target(cast(Any, senv), session, None)
        assert found == gateways.ENDED
        assert operator.pool_for(context) is not None
        assert f"shared_release_ended session_id={SID}" in context.log.getvalue()
        assert "holder_unknown_kept" not in context.log.getvalue()

    run(store_dsn, body)


def test_an_unbind_without_a_pool_deletes_the_binding_an_earlier_daemon_stored(store_dsn: str) -> None:
    """`operator.unbind` on a fresh daemon that has no pool, over the real store: the row of an earlier daemon goes all
    the same - a pool made later would else load the stale binding (`operator.load`) -, its origin on the pool stays
    (`operator.used_pool`), and no pool is made for it."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        name = "sub-01930005-0000-7000-8000-0000000000a1"
        await holding(env, "entry:" + name)
        await operator.bind(context, Pool(), SID, name)
        assert operator.pool_for(context) is None
        assert await operator.stored_binding(context, SID) == name
        await operator.unbind(context, SID)
        assert await operator.stored_binding(context, SID) is None
        assert await operator.used_pool(context, SID)
        assert operator.pool_for(context) is None

    run(store_dsn, body)


def test_an_unknown_holder_on_a_device_without_a_pool_or_identity_keeps_what_it_holds(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`gateways._pool_evidence` on a context with the store but without a pool and without a device identity: the
    unknown holder's origin on the pool is evidence that it may hold an entry, but no pool can be made there
    (`operator.ensure`), so the evidence to decide on is missing and `target` without an order keeps what the gateway
    holds (`KEEP`, `pool_unknown_kept`) - neither the owner's record in its place (`owner_target` is never called) nor
    a withdrawal - and makes no pool (owner order on #2371 after Review 2 at 2fa4fcf3)."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        senv = renewing(monkeypatch, context, [], {"session_id": SID})
        await holding(env, None, depth=1)
        async with env.pool.connection() as conn:
            await conn.execute("INSERT INTO runner.operator_origin (session_id) VALUES (%s)", (SID,))
        monkeypatch.setattr(context, "identity", None)
        assert operator.pool_for(context) is None
        session = SimpleNamespace(id=SID, org_id=ORG, owner_id=ALICE, model_access="api_key", depth=1, vm_id=None)
        held = await gateways.holding(cast(Any, senv), cast(Any, session))
        assert held == gateways.Holding(None, None)
        assert held.entry == access.UNKNOWN_HOLDER
        assert await gateways._pool_evidence(cast(Any, senv), cast(Any, session), held) is True

        async def owner_target(_env: Any, _renewed: Any, _wanted: Any) -> Any:
            raise AssertionError("the owner's record must not replace a holder whose evidence is missing")

        monkeypatch.setattr(gateways, "owner_target", owner_target)
        assert await gateways.target(cast(Any, senv), cast(Any, session), (None, None)) == gateways.KEEP
        assert f"pool_unknown_kept session_id={SID}" in context.log.getvalue()
        assert operator.pool_for(context) is None

    run(store_dsn, body)


@pytest.mark.parametrize("own", ["usable", "missing"])
@pytest.mark.parametrize("daemon", ["fresh", "running"])
def test_a_held_shared_entry_is_kept_while_the_desired_state_carries_no_list(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, daemon: str, own: str
) -> None:
    """Review 2 of #2371 at 2fa4fcf3, finding 2, over the real store: the row of a session without an order holds the
    shared entry `A`, and the desired state carries no list of shared subscriptions at all (absent, not empty). A
    fresh daemon makes no pool (`fresh`), and a daemon whose pool read `A` before finds no
    release of it now (`running`). No list is no evidence of an ended release and no order names another access, so
    `target` keeps what the gateway holds and never takes the owner's own record in its place, whether that record
    would open (`usable`) or not (`missing`). Red before: a fresh daemon fell to `owner_target` (the own subscription
    put in place of `A`, or the access withdrawn), and a running one withdrew the access (`operator_access_revoked`)."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        record = hub.add(subscription_body(token=VALID, use={"pool": False, "orgs": [ORG]}), owner=ALICE)
        name = "sub-" + record
        rows = [{"subscription_id": record, "owner_id": ALICE, "orgs": [ORG]}]
        senv = renewing(monkeypatch, context, rows, {"session_id": SID})
        await holding(env, "entry:" + name)
        if daemon == "running":
            pool = await operator.refreshed(context)
            assert pool is not None
            assert name in pool.shared
            await operator.bind(context, pool, SID, name)
        senv.desired = {"subscriptions": {"api": 6}, "sessions": [{"session_id": SID}]}
        asked: list[str] = []

        async def owner_target(_env: Any, renewed: Any, _wanted: Any) -> Any:
            asked.append(renewed.id)
            return (access.Stamp("subscription", ALICE), None) if own == "usable" else None

        monkeypatch.setattr(gateways, "owner_target", owner_target)
        held = {"model_id": None, "model_access": "subscription", "parent_id": None, "depth": 0, "vm_id": None}
        session = SimpleNamespace(id=SID, org_id=ORG, owner_id=ALICE, **held)
        assert await gateways.target(cast(Any, senv), cast(Any, session), (None, None)) == gateways.KEEP
        assert asked == []
        line = "pool_unknown_kept" if daemon == "fresh" else "shared_list_absent"
        assert f"{line} session_id={SID}" in context.log.getvalue()
        assert (operator.pool_for(context) is None) == (daemon == "fresh")

    run(store_dsn, body)


@pytest.mark.parametrize("listed", ["absent", "complete", "ended"])
@pytest.mark.parametrize("path", ["bound", "origin", "waiting"])
def test_an_unknown_holder_on_a_running_daemon_is_kept_until_a_verified_end_of_its_release(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, path: str, listed: str
) -> None:
    """Review 2 of #2371 at aadebc80, finding 1, and the owner's decision on #2371, over the real store and the real
    `refresh_shared`: a running daemon whose pool read the shared entry `A` keeps that pool, and the holder of a
    subagent's gateway is no longer known (a change whose delivery was not confirmed). The session is still bound to
    `A` (`bound`), only its origin on the pool is kept (`origin`), or its order waits without an access (`waiting`).
    Without an order only a verified end of a release takes the access away: while the desired state carries no list
    of shared subscriptions (`absent`) and while the complete list still names `A` (`complete`) the gateway keeps what
    it holds (`KEEP`, `..._holder_unknown_kept`) and nothing is withdrawn; a complete list that releases nothing for
    the organization any more (`ended`) withdraws it on every path (`ENDED`). Red before: the running daemon withdrew
    it on all three paths with the list absent, and with a complete list that still named `A`."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        record = hub.add(subscription_body(token=VALID, use={"pool": False, "orgs": [ORG]}), owner=ALICE)
        name = "sub-" + record
        rows = [{"subscription_id": record, "owner_id": ALICE, "orgs": [ORG]}]
        given = {**WAITS, "wait": {"until": time_text(time.time() + 3600), "dfx_choice": False}}
        entry = {"session_id": SID, "access": given} if path == "waiting" else {"session_id": SID}
        senv = renewing(monkeypatch, context, rows, entry)
        session = await holding(env, "entry:" + name, depth=1)
        pool = await operator.refreshed(context)  # a running daemon: its pool read the list and `A`
        assert pool is not None
        assert (name in pool.shared, pool.released) == (True, {name: frozenset({ORG})})
        await operator.bind(context, pool, SID, name)
        if path == "origin":
            await operator.unbind(context, SID)
        await access.keep_held(SimpleNamespace(context=context), SID, None)
        if listed == "absent":
            senv.desired = {"subscriptions": {"api": 6}, "sessions": [entry]}
        if listed == "ended":
            senv.desired = {"subscriptions": {"api": 6, "shared": []}, "sessions": [entry]}
        found: Any
        if path == "waiting":
            found = await gateways._without_access(cast(Any, senv), session, orders.parse(given))
        else:
            found = await gateways._subscription_target(cast(Any, senv), session, None)
        log = context.log.getvalue()
        assert operator.pool_for(context) is pool
        assert "holder_unknown session_id" not in log  # never withdrawn for the unknown holder itself
        if listed == "ended":
            assert found == gateways.ENDED
            assert f"shared_release_ended session_id={SID}" in log
            return
        assert found == gateways.KEEP
        assert f"holder_unknown_kept session_id={SID}" in log
        assert "shared_release_ended" not in log

    run(store_dsn, body)


def test_a_token_that_lapses_while_the_refresh_reads_another_record_is_never_handed_out(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2371 at aadebc80, finding 3, through the real records, the real `refresh_shared` and the real
    store: the shared entry `A` is accepted with a valid token, and the same refresh then reads the record `B`, during
    which the pool's wall clock passes `A`'s expiry (within `operator.EXPIRY_MARGIN_S`). Neither consumer hands out
    `A`'s token after that refresh: the renewal of the session bound to `A` keeps what its gateway holds
    (`bound_target`: `KEEP`, nothing built) and the runner's check of an order for `A` refuses it (`ordered.entry`:
    `token_expired`). The verified sealed use of `A` stays for the release decision (`Pool.uses`, not ended). Red
    before: both read the token from `Pool.shared` without asking its expiry again."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        now = [time.time()]
        login = {"kind": "oauth_login", "refresh_token": "refresh-token-never-for-a-guest-0123456789"}
        sealed = subscription_body(token=VALID, use={"pool": False, "orgs": [ORG]})
        record = hub.add({**sealed, **login, "expires_at": time_text(now[0] + 3600)}, owner=ALICE)
        other = hub.add(subscription_body(token=token(8), use={"pool": False, "orgs": [ORG]}), owner=ALICE)
        name = "sub-" + record
        rows = [{"subscription_id": found, "owner_id": ALICE, "orgs": [ORG]} for found in (record, other)]
        senv = renewing(monkeypatch, context, rows, {"session_id": SID})
        session = await holding(env, "entry:" + name, depth=1)
        pool = operator.ensure(context)
        assert pool is not None
        pool.wall = lambda: now[0]
        await operator.bind(context, pool, SID, name)
        pool.bindings[TASK] = "sub-" + other  # another live session runs on `B`: the refresh reads it after `A`
        real, started = operator._shared_entry, now[0]

        async def lapsing(*args: Any) -> bool:
            found = await real(*args)
            if args[2] == other:
                now[0] = started + 3600 - operator.EXPIRY_MARGIN_S / 2  # `A` lapses while `B` is read
            return found

        monkeypatch.setattr(operator, "_shared_entry", lapsing)
        assert await gateways.bound_target(cast(Any, senv), cast(Any, session), name) == gateways.KEEP
        assert (name in pool.shared, pool.current(name), pool.ended(name, ORG)) == (True, None, False)
        assert pool.uses[name].orgs == frozenset({ORG})
        assert f"operator_entry_kept session_id={SID} file={name}" in context.log.getvalue()

        async def of_desired(_env: Any, _desired: Any) -> frozenset[str]:
            return await hosted.of_session(context, session)

        monkeypatch.setattr(hosted, "of_desired", of_desired)
        now[0] = started  # the next refresh accepts `A` again before `B` is read
        desired: Any = SimpleNamespace(session_id=SID, parent_session_id=None, depth=1, org_id=ORG, owner_id=ALICE)
        with pytest.raises(ordered.Refused) as refused:
            await ordered.entry(senv, desired, orders.Order(3, "subscription", orders.SHARED, record))
        assert refused.value.reason == orders.TOKEN_EXPIRED
        assert (name in pool.uses, pool.ended(name, ORG)) == (True, False)

    run(store_dsn, body)


def test_a_bound_renewal_decides_on_one_refresh_never_on_two(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2371 at 3ddfc199, finding 1, through the real records, the real `refresh_shared` and the real
    store: while the renewal of a session bound to the shared entry `A` reads the session's organizations
    (`hosted.of_session`), another refresh starts with a new list, and the owner has sealed a new version of `A`
    whose use no longer names the session's organization. That refresh has published its list but not yet read `A`
    when the organizations are known. `bound_target` reads the organizations before its own refresh and consumes the
    refreshed pool without an await in between: it waits for the other refresh and decides on one complete view, the
    ended release (`ENDED`). Red before: it decided on the new list with the former use of `A` and put `A` again."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        record = hub.add(subscription_body(token=VALID, use={"pool": False, "orgs": [ORG]}), owner=ALICE)
        name = "sub-" + record
        rows = [{"subscription_id": record, "owner_id": ALICE, "orgs": [ORG]}]
        senv = renewing(monkeypatch, context, rows, {"session_id": SID})
        session = await holding(env, "entry:" + name, depth=1)
        pool = await operator.refreshed(context)
        assert pool is not None
        await operator.bind(context, pool, SID, name)
        real_entry, real_orgs = operator._shared_entry, hosted.of_session
        entered, gate, held = asyncio.Event(), asyncio.Event(), [True]
        second: list[asyncio.Task[None]] = []

        async def at_the_barrier(*args: Any) -> bool:
            if second and held:
                entered.set()
                await gate.wait()
            return await real_entry(*args)

        async def of_session(found: Any, item: Any) -> frozenset[str]:
            if not second:
                hub.add(subscription_body(token=VALID, use={"pool": False, "orgs": [OTHER]}), owner=ALICE, version=2,
                        record_id=record)  # fmt: skip
                await subscriptions.sync_owner(context, ALICE)
                new = {"subscription_id": record, "owner_id": ALICE, "orgs": [ORG, OTHER]}
                senv.desired = {**senv.desired, "subscriptions": {"api": 6, "shared": [new]}}
                second.append(asyncio.create_task(operator.refresh_shared(context, pool)))
                await entered.wait()
            return await real_orgs(found, item)

        monkeypatch.setattr(operator, "_shared_entry", at_the_barrier)
        monkeypatch.setattr(hosted, "of_session", of_session)
        decided = asyncio.create_task(gateways.bound_target(cast(Any, senv), cast(Any, session), name))
        # the other refresh has published its list and waits at the barrier before it reads `A` (the owner's new
        # version is synced through the real store first, so this waits for the barrier, never for a number of ticks)
        await asyncio.wait_for(entered.wait(), timeout=30)
        assert (pool.released, decided.done()) == ({name: frozenset({ORG, OTHER})}, False)
        held.clear()
        gate.set()
        assert await decided == gateways.ENDED
        await second[0]
        assert pool.uses[name].orgs == frozenset({OTHER})
        assert f"shared_release_ended session_id={SID} file={name}" in context.log.getvalue()

    run(store_dsn, body)


def test_two_refreshes_never_overlap_and_an_expired_token_is_never_published(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2371 at 2fa4fcf3, finding 3, through the real records, the real `refresh_shared` and the real
    store, with a barrier after the check of the record: the gateway of a session holds the shared entry `A`, whose
    verified record carries a token that expires within `operator.EXPIRY_MARGIN_S`. While the first refresh waits at
    the barrier, `A` is not in the pool - its token is offered to nobody (`Pool.current` None) - and its verified use
    is kept (`Pool.lapsed`); a second refresh started meanwhile waits for the first (`Pool.refreshing`) instead of
    resetting its release decisions. Red before: the token was published into `Pool.shared` before its expiry was
    decided, and the second refresh ran at once."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        login = {"kind": "oauth_login", "refresh_token": "refresh-token-never-for-a-guest-0123456789"}
        sealed = subscription_body(token=VALID, use={"pool": False, "orgs": [ORG]})
        record = hub.add({**sealed, **login, "expires_at": time_text(time.time() + 30)}, owner=ALICE)
        name = "sub-" + record
        rows = [{"subscription_id": record, "owner_id": ALICE, "orgs": [ORG]}]
        renewing(monkeypatch, context, rows, {"session_id": SID})
        await holding(env, "entry:" + name, depth=1)
        pool = operator.ensure(context)
        assert pool is not None
        real, checked, gate = operator._shared_entry, asyncio.Event(), asyncio.Event()
        seen: list[tuple[bool, bool, bool]] = []

        async def at_the_barrier(*args: Any) -> bool:
            found = await real(*args)
            seen.append((name in pool.shared, name in pool.lapsed, found))
            checked.set()
            await gate.wait()
            return found

        monkeypatch.setattr(operator, "_shared_entry", at_the_barrier)
        first = asyncio.create_task(operator.refresh_shared(context, pool))
        await checked.wait()
        second = asyncio.create_task(operator.refresh_shared(context, pool))
        for _ in range(5):
            await asyncio.sleep(0)
        assert seen == [(False, True, False)]
        assert (pool.current(name), name in pool.uses, second.done()) == (None, True, False)
        gate.set()
        await asyncio.gather(first, second)
        assert seen == [(False, True, False)] * 2
        assert (name in pool.shared, name in pool.lapsed, pool.uses[name].orgs) == (False, True, frozenset({ORG}))

    run(store_dsn, body)


UNKNOWN_HOLDING = [
    ("api_key", None, None, True),
    ("api_key", "api_key", "api_key", False),
    ("subscription", "owner", None, True),
    ("subscription", "owner", "platform", True),
    ("platform", "owner", "platform", False),
]
"""`(stored kind, holder kept on the row, its kept kind, withdrawn)` of
`test_a_reprovisioning_withdraws_only_a_holder_or_kind_a_renewal_cannot_deliver_again`; the holder `api_key` stands
for the owner on that kind."""


@pytest.mark.parametrize(("stored", "holder", "kind", "withdrawn"), UNKNOWN_HOLDING)
def test_a_reprovisioning_withdraws_only_a_holder_or_kind_a_renewal_cannot_deliver_again(
    store_dsn: str, stored: str, holder: str | None, kind: str | None, withdrawn: bool
) -> None:
    """`gateways._unknown_holding`, which `reprovision`'s `_not_now` asks, over the real store after a restart (no
    stamp): a holder not known, a known holder whose kind is not known, or one on DFX access while the session's stored
    kind is another is withdrawn (`holder_unknown`), since a renewal without an order keeps it and never delivers it
    again (`_held_session`); a known holder with its kind, and a session on DFX access, are deferred to the next
    renewal."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        senv = SimpleNamespace(context=env.context)
        kept = None if holder is None else "owner:" + ALICE
        await holding(env, kept)
        await access.keep_held(senv, SID, kept, kind)
        session = SimpleNamespace(id=SID, org_id=ORG, owner_id=ALICE, model_access=stored, depth=0, vm_id=None)
        assert await gateways._unknown_holding(cast(Any, senv), cast(Any, session)) is withdrawn

    run(store_dsn, body)


@pytest.mark.parametrize("path", ["waiting", "renewal"])
def test_a_verified_end_of_the_release_stands_when_the_new_tokens_expiry_is_near(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Review 2 of #2371 at 24fb8e53, finding 2, through the real records, the real `refresh_shared` and the real
    store: the gateway of a subagent holds the shared entry `A` (waiting on an order without an access, or without an
    order). The owner seals a new version of `A` whose use no longer names the session's organization and whose token
    expires within `operator.EXPIRY_MARGIN_S`. The record is opened and verified, its token is offered to nobody (no
    entry, `Pool.current` None), but its verified use stays (`Pool.lapsed`), so the release has ended (`ENDED`). Red
    before: the expired token dropped the verified use as well, `Pool.ended` found no use and the gateway kept `A`."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        now = time.time()
        login = {"kind": "oauth_login", "refresh_token": "refresh-token-never-for-a-guest-0123456789"}
        first = {**subscription_body(token=VALID, use={"pool": False, "orgs": [ORG]}), **login}
        record = hub.add({**first, "expires_at": time_text(now + 3600)}, owner=ALICE)
        name = "sub-" + record
        given = {**WAITS, "wait": {"until": time_text(now + 3600), "dfx_choice": False}}
        entry = {"session_id": SID, "access": given} if path == "waiting" else {"session_id": SID}
        rows = [{"subscription_id": record, "owner_id": ALICE, "orgs": [ORG]}]
        senv = renewing(monkeypatch, context, rows, entry)
        session = await holding(env, "entry:" + name, depth=1)

        async def renewed() -> Any:
            if path == "waiting":
                return await gateways._without_access(cast(Any, senv), session, orders.parse(given))
            return await gateways._subscription_target(cast(Any, senv), session, None)

        assert await renewed() != gateways.ENDED  # released and allowed: kept or renewed
        near = {**first, "use": {"pool": False, "orgs": [OTHER]}, "expires_at": time_text(now + 30)}
        hub.add(near, owner=ALICE, version=2, record_id=record)
        await subscriptions.sync_owner(context, ALICE)
        assert await renewed() == gateways.ENDED
        pool = operator.pool_for(context)
        assert pool is not None
        assert (name in pool.shared, pool.current(name), name in pool.lapsed) == (False, None, True)
        assert pool.uses[name].orgs == frozenset({OTHER})
        assert f"shared_unusable id={record} reason=expired" in context.log.getvalue()

    run(store_dsn, body)


def test_the_end_of_a_token_is_read_from_the_record_or_not_known() -> None:
    assert operator._expiry("2026-12-01T00:00:00.000Z") == 1796083200.0
    # a record without the field, or with a text that is no time: the end is not known, the entry is used as it is
    assert operator._expiry(None) is None
    assert operator._expiry("soon") is None


def test_a_full_login_serves_its_access_token_and_a_renewal_replaces_it(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KOR-71, ADR-092 section 3: a session gets only the access token of a full login, never its refresh token; a
    renewal is a new record version, which the pool reads anew (the bound sessions are provisioned again)."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        use = {"pool": False, "orgs": [ORG]}
        refresh = "refresh-token-never-for-a-guest-0123456789"
        full = {**subscription_body(token=VALID, use=use), "kind": "oauth_login", "refresh_token": refresh}
        record = hub.add(full, owner=ALICE)
        listing(monkeypatch, [(record, ALICE)])
        pool = await operator.refreshed(context)
        assert pool is not None
        name = "sub-" + record
        picked = pool.current(name)
        assert picked is not None
        assert picked[0] == VALID
        assert refresh not in repr(pool.shared) + repr(picked)
        renewed = token(8)
        hub.add({**full, "token": renewed, "refresh_token": "next-refresh-0123456789"}, owner=ALICE, version=2,
                record_id=record)  # fmt: skip
        await subscriptions.sync_owner(context, ALICE)  # the `credentials` hint of the new version
        await operator.refresh_shared(context, pool)
        assert pool.current(name) == (renewed, (0, 0, 2, 0))

    run(store_dsn, body)


@pytest.mark.parametrize("usable", [False, True])
def test_a_token_a_renewal_hands_over_within_the_margin_is_never_handed_out(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, usable: bool
) -> None:
    """Review 2 of #2371 at 016dd173, finding 1, and at 3ef3e7ad, through the real records, the real `refresh_shared`
    and the real store, as one sequence: the pool holds version 1 of the shared entry `A` with its verified use, read
    from the device's copy. A renewal of this device hands over version 2 (`gateways.hand_over` with its `expires_at`):
    a token whose `expires_in` was 30 seconds, inside `operator.EXPIRY_MARGIN_S` (`usable` false), or one of two hours
    (`usable` true). The hand-over hands out no token within the margin (`Pool.current` None), and three refreshes
    that find the same cached version 1 (the fetch for the stale token is throttled) never hand out the former token:
    no version below the handed-over one is published (`Pool.handed_over`), the verified use of `A` stays and its
    release is not ended. The hub's version 2 is published once it arrives and clears the mark; a later hand-over of
    version 3 marks again, and the end of the release of `A` (a complete list without it) clears that mark. Red
    before: the hand-over dropped the expiry and published the token, and the second refresh published version 1
    again."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        now = time.time()
        full = {
            **subscription_body(token=VALID, use={"pool": False, "orgs": [ORG]}),
            "kind": "oauth_login",
            "refresh_token": "refresh-token-never-for-a-guest-0123456789",
            "expires_at": time_text(now + 3600),
        }
        record = hub.add(full, owner=ALICE)
        listing(monkeypatch, [(record, ALICE)])

        async def unbound(*_args: Any) -> list[Any]:
            return []  # no session is bound to `A`: a published hand-over provisions nobody

        monkeypatch.setattr(gateways, "live_sessions", unbound)
        service = gateways.running_service(context)
        assert service is not None  # the desired state of `listing`
        monkeypatch.setattr(gateways, "running_service", lambda _context: SimpleNamespace(env=service.env, tasks={}))
        pool = await operator.refreshed(context)
        assert pool is not None
        name = "sub-" + record
        assert pool.current(name) == (VALID, (0, 0, 1, 0))
        pool.wall = lambda: now
        ends = time_text(now + (7200 if usable else 30))
        handed = (token(8), (0, 0, 2, 0)) if usable else None
        await gateways.hand_over(context, record, 2, token(8), ends)
        assert (pool.current(name), pool.handed_over[name]) == (handed, 2)
        for _refresh in range(3):
            await operator.refresh_shared(context, pool)
            assert (pool.current(name), pool.handed_over[name], pool.ended(name, ORG)) == (handed, 2, False)
            assert (pool.uses[name].version, name in pool.lapsed) == (1, not usable)
        hub.add({**full, "token": token(9), "expires_at": time_text(now + 7200)}, owner=ALICE, version=2,
                record_id=record)  # fmt: skip
        await subscriptions.sync_owner(context, ALICE)  # the `credentials` hint of the hub's version 2
        await operator.refresh_shared(context, pool)
        # another token than the published one of version 2 is another login: the identity takes its next turn
        assert pool.current(name) == (token(9), (0, 0, 2, int(usable)))
        assert (pool.uses[name].version, name in pool.lapsed, name in pool.handed_over) == (2, False, False)
        await gateways.hand_over(context, record, 3, token(10), ends)
        assert pool.handed_over[name] == 3
        listing(monkeypatch, [])  # the release of `A` ended: a complete list without it
        await operator.refresh_shared(context, pool)
        assert (pool.current(name), name in pool.handed_over, pool.ended(name, ORG)) == (None, False, True)

    run(store_dsn, body)


@pytest.mark.parametrize("purged", [False, True])
@pytest.mark.parametrize("later", [False, True])
def test_a_login_stored_again_after_a_renewal_enters_the_pool_at_its_lower_version(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, later: bool, purged: bool
) -> None:
    """This device renewed version 5 and handed version 6 over; then the record was removed and stored again, which
    begins at version 1. The device missed the removal, or its copy was `purged`. A login signed `later` than the one
    the renewal replaced is published and ends the mark; any other one may be a former version and never is. Red
    before: the mark kept the new login out of the pool until a restart."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context, ends = env.context, time_text(time.time() + 7200)
        full = {
            **subscription_body(token=VALID, use={"pool": False, "orgs": [ORG]}),
            "kind": "oauth_login",
            "refresh_token": "refresh-token-never-for-a-guest-0123456789",
            "expires_at": ends,
        }
        record = hub.add(full, owner=ALICE, version=5)
        listing(monkeypatch, [(record, ALICE)])

        async def unbound(*_args: Any) -> list[Any]:
            return []

        monkeypatch.setattr(gateways, "live_sessions", unbound)
        service = gateways.running_service(context)
        assert service is not None
        monkeypatch.setattr(gateways, "running_service", lambda _context: SimpleNamespace(env=service.env, tasks={}))
        pool = await operator.refreshed(context)
        assert pool is not None
        name = "sub-" + record
        await gateways.hand_over(context, record, 6, token(8), ends, replaced=hub.served[record].record)
        assert (pool.current(name), pool.handed_over[name]) == ((token(8), (0, 0, 6, 0)), 6)
        if purged:
            del hub.served[record]
            await subscriptions.sync_owner(context, ALICE)
        again = {**full, "token": token(9)}
        hub.add(again, owner=ALICE, record_id=record, ts=WALL + 1 if later else WALL)
        await subscriptions.sync_owner(context, ALICE)
        for _refresh in range(2):
            await operator.refresh_shared(context, pool)
            if later:
                assert pool.current(name) == (token(9), (0, 0, 1, 1))
                assert (name in pool.handed_over, name in pool.handed_at) == (False, False)
            else:  # refused by the cache, or by the mark when the cache holds nothing to compare it with
                assert pool.current(name) == (None if purged else (token(8), (0, 0, 6, 0)))
                assert pool.handed_over[name] == 6
        if later:  # the next renewal is one of the new login, at its own version
            await gateways.hand_over(context, record, 2, token(10), ends, replaced=hub.served[record].record)
            assert (pool.current(name), pool.handed_over[name]) == ((token(10), (0, 0, 2, 1)), 2)

    run(store_dsn, body)


def test_a_mark_follows_the_login_signed_last() -> None:
    """A renewal of a login stored again while the mark of the former one still stands counts from its own version."""
    pool = shared_pool()
    operator.handed(pool, "sub-a", 6, "2026-01-01T00:00:00.000Z")
    operator.handed(pool, "sub-a", 5, "2026-01-01T00:00:00.000Z")
    operator.handed(pool, "sub-a", 4)
    assert pool.handed_over == {"sub-a": 6}
    operator.handed(pool, "sub-a", 2, "2026-01-02T00:00:00.000Z")
    assert (pool.handed_over, pool.handed_at) == ({"sub-a": 2}, {"sub-a": "2026-01-02T00:00:00.000Z"})


def test_another_login_at_the_same_version_replaces_the_token_of_the_pool(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record was removed and stored again: version 1 as before, another signature. The notice of it alone brings it
    to the pool, and the former version 1 the hub serves afterwards never does. Red before: the pool did not open it
    and kept the former token."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        use = {"pool": False, "orgs": [ORG]}
        record = hub.add(subscription_body(token=VALID, use=use), owner=ALICE)
        listing(monkeypatch, [(record, ALICE)])
        pool = await operator.refreshed(env.context)
        assert pool is not None
        name = "sub-" + record
        assert pool.current(name) == (VALID, (0, 0, 1, 0))
        for held, ts in ((8, WALL + 1), (7, WALL)):
            hub.add(subscription_body(token=token(held), use=use), owner=ALICE, record_id=record, ts=ts)
            await HINTS["credentials"](env.context, {"owner_id": ALICE})
            for _refresh in range(2):
                await operator.refresh_shared(env.context, pool)
                assert pool.current(name) == (token(8), (0, 0, 1, 1))  # another identity: the gateways get the token

    run(store_dsn, body)


def test_a_copy_this_device_knows_a_newer_login_of_never_enters_the_pool(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record was the primary one, whose newer login the owner's cache took. The copy by its ID is the login before
    it, with its former release, and the hub still answers that one."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        use = {"pool": False, "orgs": [ORG]}
        present = subscription_body(token=token(8), use={"pool": False, "orgs": []})
        record = hub.add(present, owner=ALICE, primary=True, version=2, ts=WALL + 1)
        assert await cache.fetch(env.context, ALICE, KIND) is not None
        hub.add(subscription_body(token=VALID, use=use), owner=ALICE, record_id=record)
        assert await subscriptions.fetch(env.context, record) is not None
        listing(monkeypatch, [(record, ALICE)])
        pool = await operator.refreshed(env.context)
        assert pool is not None
        name = "sub-" + record
        assert (pool.current(name), name in pool.uses) == (None, False)
        hub.add(subscription_body(token=token(9), use=use), owner=ALICE, version=3, record_id=record, ts=WALL + 2)
        assert await subscriptions.fetch(env.context, record) is not None
        await operator.refresh_shared(env.context, pool)
        assert pool.current(name) == (token(9), (0, 0, 3, 0))

    run(store_dsn, body)


class Offered:
    """What this device hands out of one released record of either kind. The first program's token stays in the pool
    between two refreshes; the second one's record is opened anew each time (`model.ordered`), so it has no pool."""

    def __init__(self, env: Env, record: str, kind: str, pool: Pool | None) -> None:
        self.env, self.record, self.kind, self.pool = env, record, kind, pool

    @classmethod
    async def of(cls, env: Env, hub: SubscriptionHub, monkeypatch: pytest.MonkeyPatch, kind: str) -> Offered:
        login = subscription_body(token=VALID, use={"pool": False, "orgs": [ORG]})
        record = hub.add(login, owner=ALICE, kind=kind)
        assert await subscriptions.fetch(env.context, record, kind) is not None
        pool = None
        if kind == KIND:
            listing(monkeypatch, [(record, ALICE)])
            pool = await operator.refreshed(env.context)
            assert pool is not None
        found = cls(env, record, kind, pool)
        assert await found.now() == VALID
        return found

    async def refresh(self) -> None:
        if self.pool is not None:
            await operator.refresh_shared(self.env.context, self.pool)
        else:
            await self.now()

    async def now(self) -> str | None:
        """The token a session would get now, without a refresh of the pool."""
        if self.pool is not None:
            current = self.pool.current("sub-" + self.record)
            return None if current is None else current[0]
        try:
            _version, body = await program_records.person(self.env.context, ALICE, self.record)
        except CredentialUnavailable:
            return None
        return str(body["token"])


@each_kind()
@pytest.mark.parametrize("cancelled", [False, True], ids=["read-again", "cancelled"])
@pytest.mark.parametrize("deleted", [False, True], ids=["withdrawn", "deleted"])
def test_an_entry_withdrawn_while_its_author_is_checked_leaves_the_pool(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, subscription_kind: str, deleted: bool, cancelled: bool
) -> None:
    """The pool holds the entry already, so a refresh checks its author alone. Meanwhile another read brings a login
    without the release, or the deletion of the record: the entry is out before the record is read a second time, also
    when that read is `cancelled`."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        offered = await Offered.of(env, hub, monkeypatch, subscription_kind)
        record, verify, read = offered.record, subscriptions.verify, operator._present_login

        async def again(context: Any, pool: Pool, record_id: str) -> Any:
            assert pool.current("sub-" + record_id) is None
            if cancelled:
                raise asyncio.CancelledError
            return await read(context, pool, record_id)

        async def checked(*args: Any) -> Any:
            monkeypatch.setattr(subscriptions, "verify", verify)
            monkeypatch.setattr(operator, "_present_login", again)
            found = await verify(*args)
            if deleted:
                del hub.served[record]
                assert await subscriptions.fetch(env.context, record, subscription_kind) is None
            else:
                present = subscription_body(token=token(8), use={"pool": False, "orgs": []})
                kind = subscription_kind
                hub.add(present, owner=ALICE, kind=kind, primary=True, version=2, record_id=record, ts=WALL - 5)
                assert await cache.fetch(env.context, ALICE, kind) is not None
            return found

        monkeypatch.setattr(subscriptions, "verify", checked)
        with contextlib.suppress(asyncio.CancelledError):
            await offered.refresh()
        assert subscriptions.verify is verify  # the check ran
        assert await offered.now() is None

    run(store_dsn, body)


@each_kind()
def test_a_cancelled_read_of_a_newer_login_leaves_no_former_token(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """This device holds the withdrawal already, and the refresh is cancelled while it opens that login."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        offered = await Offered.of(env, hub, monkeypatch, subscription_kind)
        present = subscription_body(token=token(8), use={"pool": False, "orgs": []})
        hub.add(present, owner=ALICE, kind=subscription_kind, version=2, record_id=offered.record)
        assert await subscriptions.fetch(env.context, offered.record, subscription_kind) is not None
        load = cache._key

        async def cancelled(*_args: Any) -> bytes:
            monkeypatch.setattr(cache, "_key", load)
            raise asyncio.CancelledError

        monkeypatch.setattr(cache, "_key", cancelled)
        with pytest.raises(asyncio.CancelledError):
            await offered.refresh()
        assert await offered.now() != VALID

    run(store_dsn, body)


@each_kind()
def test_a_record_that_keeps_changing_while_its_author_is_checked_waits_for_the_next_refresh(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """It is read once more in the same refresh of the pool and no third time; where there is no pool, the one opening
    is refused."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        offered = await Offered.of(env, hub, monkeypatch, subscription_kind)
        asked: list[str] = []

        async def never(_conn: Any, found: Any) -> bool:
            asked.append(str(found["header"]["id"]))
            return False

        monkeypatch.setattr(cache, "serves", never)
        await offered.refresh()
        assert asked == [offered.record] * (1 if offered.pool is None else 2)
        assert await offered.now() is None

    run(store_dsn, body)


@pytest.mark.parametrize("opened", [True, False], ids=["in-the-pool", "cached-only"])
@pytest.mark.parametrize("version", [1, 5, 6], ids=["lower-version", "same-version", "next-version"])
def test_a_renewal_of_a_former_login_is_handed_to_nobody(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, version: int, opened: bool
) -> None:
    """The renewal of version 5 answers late: meanwhile this device read the login that took its place, and the pool
    opened it or not yet. Neither the pool nor a session changes, and the new login is published as usual."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context, ends = env.context, time_text(time.time() + 7200)
        full = {
            **subscription_body(token=VALID, use={"pool": False, "orgs": [ORG]}),
            "kind": "oauth_login",
            "refresh_token": "refresh-token-never-for-a-guest-0123456789",
            "expires_at": ends,
        }
        record = hub.add(full, owner=ALICE, version=5)
        listing(monkeypatch, [(record, ALICE)])

        async def nobody(*_args: Any) -> list[Any]:
            raise AssertionError("a session was given the renewed token")

        monkeypatch.setattr(gateways, "live_sessions", nobody)
        service = gateways.running_service(context)
        assert service is not None
        monkeypatch.setattr(gateways, "running_service", lambda _context: SimpleNamespace(env=service.env, tasks={}))
        pool = await operator.refreshed(context)
        assert pool is not None
        name, former = "sub-" + record, hub.served[record].record
        again = {**full, "token": token(9)}
        hub.add(again, owner=ALICE, version=version, record_id=record, ts=WALL + 1)
        assert await subscriptions.fetch(context, record) is not None
        if opened:
            await operator.refresh_shared(context, pool)
        before = pool.current(name)
        assert before is not None
        assert before[0] == (token(9) if opened else VALID)
        await gateways.hand_over(context, record, 6, token(8), ends, replaced=former)
        assert (pool.current(name), pool.handed_over, pool.handed_at) == (before, {}, {})
        await operator.refresh_shared(context, pool)
        published = pool.current(name)
        assert published is not None
        assert (published[0], published[1][2]) == (token(9), version)

    run(store_dsn, body)


def test_an_expired_token_is_never_handed_out_from_the_device_copy(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HOT-26: the measuring device renewed the login, this device missed the hint and still holds the expired
    version. A new or restarted session must get the current token, not "401 OAuth access token has expired"."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        use = {"pool": False, "orgs": [ORG]}
        now = time.time()
        full = {
            **subscription_body(token=VALID, use=use),
            "kind": "oauth_login",
            "refresh_token": "refresh-token-never-for-a-guest-0123456789",
            "expires_at": time_text(now + 3600),
        }
        record = hub.add(full, owner=ALICE)
        listing(monkeypatch, [(record, ALICE)])
        pool = await operator.refreshed(context)
        assert pool is not None
        # a fixed clock before the first fetch for an expiry: `uptime + 60 - uptime` may be just below 60 as a float
        pool.clock = clock = Clock()
        name = "sub-" + record
        assert pool.current(name) == (VALID, (0, 0, 1, 0))
        # renewed at the hub; no hint reaches this device
        renewed = token(8)
        hub.add({**full, "token": renewed, "expires_at": time_text(now + 7200)}, owner=ALICE, version=2,
                record_id=record)  # fmt: skip
        await operator.refresh_shared(context, pool)
        assert pool.current(name) == (VALID, (0, 0, 1, 0))  # still valid: the copy is used, the hub not asked
        # the copy's token expired: the hub is asked, the session gets the renewed token
        pool.wall = lambda: now + 3600
        await operator.refreshed(context)
        assert pool.current(name) == (renewed, (0, 0, 2, 0))
        # the hub has nothing newer and that token expired as well: no entry, asked again only after FETCH_RETRY_S
        clock.now += operator.FETCH_RETRY_S  # past the fetch for the first expiry
        pool.wall = lambda: now + 7200
        asked = hub.asked.count(record)
        await operator.refreshed(context)
        assert name not in pool.shared
        assert f"shared_unusable id={record} reason=expired" in context.log.getvalue()
        assert hub.asked.count(record) == asked + 1
        await operator.refreshed(context)
        assert name not in pool.shared
        assert hub.asked.count(record) == asked + 1
        clock.now += operator.FETCH_RETRY_S
        await operator.refreshed(context)
        assert name not in pool.shared
        assert hub.asked.count(record) == asked + 2

    run(store_dsn, body)


def test_an_expiry_that_is_no_time_is_no_expiry(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A record whose `expires_at` is not a time of the contract has no known expiry: its token is served until the
    provider refuses it."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        use = {"pool": False, "orgs": [ORG]}
        full = {
            **subscription_body(token=VALID, use=use),
            "kind": "oauth_login",
            "refresh_token": "refresh-token-never-for-a-guest-0123456789",
            "expires_at": "2026-13-45T25:61:00Z",
        }
        record = hub.add(full, owner=ALICE)
        listing(monkeypatch, [(record, ALICE)])
        pool = await operator.refreshed(env.context)
        assert pool is not None
        name = "sub-" + record
        assert (pool.current(name), name in pool.expires) == ((VALID, (0, 0, 1, 0)), False)

    run(store_dsn, body)
