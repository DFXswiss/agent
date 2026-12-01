"""U-RUN-model (KOR-69, ADR-090 section 3): a further subscription whose use is "measure only" (no organization, no
pool - the default of a new subscription) is never bound to a session. Not by the choice of a new session or a
subagent's (it starts like every session of its organization), not by the probe of a resume, not as the release a
waiting start falls back to, not as the entry a bound session switches to, not through the operator's pool - even for
an owner with the platform role `operator` and an organization the platform log grants - and not for its owner's own
sessions. This holds even when a device is told about the subscription by mistake: the runner acts on the sealed `use`
only."""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.model import access, gateways, limits, operator, provision

from ..credentials.kit import ALICE, Env
from ..credentials.subscription_kit import SubscriptionHub, subscription_body
from .test_operator_shared import ORG, OTHER, VALID, add_shared, listing, platform, run, shared_pool

MEASURE = {"pool": False, "orgs": []}
NAME = "sub-measure"


def granting_everything() -> Any:
    """A verified platform log that grants every organization the pool, with the owner as operator."""
    return platform({(ALICE, "operator")}, {ORG: True, OTHER: True})


def test_a_measure_only_entry_serves_no_organization_and_no_pool() -> None:
    pool = shared_pool()
    add_shared(pool, NAME)  # pool False, no organization
    for org in (ORG, OTHER, None):
        assert not pool.allowed(NAME, org)
        assert not pool.serves(org)
    pool.platform = granting_everything
    for org in (ORG, OTHER, None):
        assert not pool.allowed(NAME, org)
        assert pool.choose(org_id=org) is None
    assert pool.choose(exclude=("other",), org_id=ORG, model="claude-model") is None
    # the same pool with an entry for the organization: that one is chosen, never the measured one
    add_shared(pool, "sub-org", orgs=(ORG,))
    pool.quota = {NAME: 0.0, "sub-org": 99.0}  # the measured one has the most room
    assert pool.choose(org_id=ORG) == "sub-org"
    assert pool.choose(exclude=("sub-org",), org_id=ORG) is None
    assert pool.choose(org_id=OTHER) is None


def test_a_used_up_measure_only_entry_is_no_release_to_wait_for(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = shared_pool()
    add_shared(pool, NAME)
    pool.platform = granting_everything
    pool.exhausted = lambda _name: True
    limit = SimpleNamespace(until=123.0)
    monkeypatch.setattr(operator, "pool_for", lambda _context: pool)
    monkeypatch.setattr(limits, "limits_for", lambda _context: SimpleNamespace(active=lambda _key: limit))
    assert operator.used_up(object(), ORG) == []
    add_shared(pool, "sub-org", orgs=(ORG,))
    assert operator.used_up(object(), ORG) == [(123.0, "sub-org")]  # only the one the organization may use


def test_a_session_bound_to_a_measure_only_entry_is_moved_or_kept_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """A binding that names a measured entry (a use switched to "measure only" while the session ran) never gets its
    token: the session moves to an entry its organization may use, or keeps what it has until one is free."""
    pool = shared_pool()
    add_shared(pool, NAME)
    bound: list[tuple[str, str]] = []

    async def refreshed(_context: Any) -> operator.Pool:
        return pool

    async def bind(_context: Any, _pool: operator.Pool, session_id: str, name: str) -> None:
        bound.append((session_id, name))

    delivered: list[str] = []

    def owner_credential(**kw: Any) -> dict[str, Any]:
        delivered.append(kw["secret"])
        return {"auth_value": "x"}

    monkeypatch.setattr(operator, "refreshed", refreshed)
    monkeypatch.setattr(operator, "bind", bind)
    monkeypatch.setattr(access, "upstream_anthropic", lambda _context: "https://upstream.invalid")
    monkeypatch.setattr(provision, "owner_credential", owner_credential)
    context = SimpleNamespace(log=io.StringIO())
    env = SimpleNamespace(context=context, catalog=None, log=lambda text: context.log.write(text + "\n"))
    session = SimpleNamespace(id="s1", org_id=ORG, owner_id=ALICE)
    # nothing the organization may use: revoked, no token
    target = asyncio.run(gateways.operator_target(cast(Any, env), cast(Any, session), NAME))
    assert target is None
    assert "operator_access_revoked session_id=s1" in context.log.getvalue()
    # another entry the organization may use: the session moves there
    add_shared(pool, "sub-org", orgs=(ORG,))
    target = asyncio.run(gateways.operator_target(cast(Any, env), cast(Any, session), NAME))
    assert target is not None
    assert bound == [("s1", "sub-org")]
    assert f"operator_file_switched session_id=s1 from={NAME} to=sub-org" in context.log.getvalue()
    # that entry used up as well: the session keeps what it has, the measured entry is never its fallback
    pool.exhausted = lambda name: name == "sub-org"
    assert asyncio.run(gateways.operator_target(cast(Any, env), cast(Any, session), NAME)) == gateways.KEEP
    assert bound == [("s1", "sub-org")]
    assert len(delivered) == 1


def test_a_further_subscription_never_serves_its_owners_own_sessions() -> None:
    kind = "claude_subscription"
    assert provision.owner_secret(kind, subscription_body(token=VALID)) == VALID  # the primary record's form
    for extra in ({"name": "Viewed"}, {"use": MEASURE}, {"name": "Viewed", "note": "only shown", "use": MEASURE}):
        assert provision.owner_secret(kind, subscription_body(token=VALID, **extra)) is None


def test_a_measure_only_record_listed_by_mistake_is_never_picked(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        context = env.context
        explicit = hub.add(subscription_body(token=VALID, name="Viewed", use=MEASURE), owner=ALICE)
        default = hub.add(subscription_body(token=VALID, name="Viewed too"), owner=ALICE)  # no `use`: measure only
        listing(monkeypatch, [(explicit, ALICE), (default, ALICE)])
        pool = await operator.refreshed(context)
        assert pool is not None
        assert sorted(pool.entries()) == ["sub-" + explicit]  # the default one is no entry at all
        assert f"shared_unusable id={default} reason=unused" in context.log.getvalue()
        pool.platform = granting_everything
        for org in (ORG, OTHER):
            assert await operator.pick(context, org) is None
            assert await operator.peek(context, org) is None
            assert operator.used_up(context, org) == []
        assert pool.bindings == {}

    run(store_dsn, body)
