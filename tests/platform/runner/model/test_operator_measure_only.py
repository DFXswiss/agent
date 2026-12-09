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
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.model import access, gateways, limits, operator, provision
from agent_runner.model.limits import EXHAUSTED, Limit

from ..credentials.kit import ALICE, Env
from ..credentials.subscription_kit import SubscriptionHub, subscription_body
from ..sessions.kit import ORG as KIT_ORG
from ..sessions.kit import desired, session_id
from .fallback_kit import AT, HOUR, T0, entry, fallback_kit, state, usage_document
from .kit import model_env
from .test_operator import token
from .test_operator_shared import ORG, OTHER, VALID, add_shared, listing, platform, run, shared_pool

MEASURE = {"pool": False, "orgs": []}
NAME = "sub-measure"
BINDINGS = "SELECT session_id::text, file_name FROM runner.operator_binding"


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
    token: the session moves to an entry its organization may use; without one the release has ended (ADR-788 section
    4) and the access is withdrawn - the gateway never keeps the measured entry's token."""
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
    env = SimpleNamespace(context=context, catalog=None, desired=None, log=lambda text: context.log.write(text + "\n"))
    # no model of its own: no week of a required model counts (`gateways.required_week`)
    session = SimpleNamespace(id="s1", org_id=ORG, owner_id=ALICE, model_id=None)
    # nothing the organization may use: the release ended, no token
    target = asyncio.run(gateways.operator_target(cast(Any, env), cast(Any, session), NAME))
    assert target == gateways.ENDED
    assert f"shared_release_ended session_id=s1 file={NAME}" in context.log.getvalue()
    # another entry the organization may use: the session moves there
    add_shared(pool, "sub-org", orgs=(ORG,))
    target = asyncio.run(gateways.operator_target(cast(Any, env), cast(Any, session), NAME))
    assert target is not None
    assert bound == [("s1", "sub-org")]
    assert f"operator_file_switched session_id=s1 from={NAME} to=sub-org" in context.log.getvalue()
    # that entry used up as well: the measured entry is never its fallback, and its token is not kept either
    pool.exhausted = lambda name: name == "sub-org"
    assert asyncio.run(gateways.operator_target(cast(Any, env), cast(Any, session), NAME)) == gateways.ENDED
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


# -- through the real chain of a start, a resume probe and a subagent (`access.resolve`, `access.decide`) -----------


MEASURED_TOKEN = token(5)
ORG_TOKEN = token(6)


def test_a_start_a_probe_and_a_subagent_never_get_the_measure_only_subscription(store_dsn: str, tmp_path: Path) -> None:
    """The walk of `access` (owner step, operator step, platform step, wait and release) with a measure-only record
    and one shared with the organization, both listed to the device, the pool and the organization granted: a main
    session, the probe of a resume and a subagent get the organization's entry; with that entry used up the main
    session waits on it, the probe names the wait and the subagent fails - the measured entry is never bound."""

    async def body(env: Env) -> None:
        hub = SubscriptionHub(env.hub).install()
        measured = hub.add(subscription_body(token=MEASURED_TOKEN, name="Viewed", use=MEASURE), owner=ALICE)
        shared = hub.add(subscription_body(token=ORG_TOKEN, use={"pool": False, "orgs": [KIT_ORG]}), owner=ALICE)
        rows = [{"subscription_id": record, "owner_id": ALICE, "orgs": [KIT_ORG]} for record in (measured, shared)]
        # no own subscription of the owner, no platform after a used-up pool: the operator's pool decides alone
        listed = state(
            *(entry(n, to_platform=False) for n in (1, 2, 4, 5)),
            subscriptions={"api": 1, "shared": rows},
        )
        async with fallback_kit(env, None, files=(), own=False, desired_state=listed) as found:
            found.quotas.documents[MEASURED_TOKEN] = usage_document(five=0.0)  # the most room
            found.quotas.documents[ORG_TOKEN] = usage_document(five=50.0)
            context, senv = env.context, found.kit.session_env
            pool = await operator.refreshed(context)
            assert pool is not None
            mine, theirs = "sub-" + measured, "sub-" + shared
            assert sorted(pool.entries()) == sorted([mine, theirs])  # the measured one is there by mistake
            pool.platform = lambda: platform({(ALICE, "operator")}, {KIT_ORG: True})

            async def bound() -> set[str]:
                return {str(row[1]) for row in await env.rows(BINDINGS)}

            # a main session
            resolved = await access.resolve(senv, desired(1))
            assert (resolved.label, resolved.wait) == (access.OPERATOR, None)
            assert resolved.stamp.operator is not None
            assert resolved.stamp.operator[0] == theirs
            assert resolved.credential["auth_value"] == f"Bearer {ORG_TOKEN}"
            # the probe of a resume
            probed = await access.decide(senv, desired(2))
            assert isinstance(probed, access.Resolved)
            assert probed.stamp.operator is not None
            assert probed.stamp.operator[0] == theirs
            # a subagent of the main session
            child = await access.resolve(senv, desired(3, depth=1, parent_session_id=session_id(1)))
            assert child.stamp.operator is not None
            assert child.stamp.operator[0] == theirs
            assert await bound() == {theirs}

            # the organization's entry used up: a wait on it, never the measured entry
            await limits.mark(context, Limit(limits.operator_key(theirs), EXHAUSTED, AT + HOUR, True, T0))
            assert pool.state(theirs) == operator.EXHAUSTED
            assert pool.state(mine) == operator.USABLE
            waiting = await access.resolve(senv, desired(4))
            assert waiting.wait is not None
            assert waiting.stamp.operator is not None
            assert waiting.stamp.operator[0] == theirs
            assert waiting.credential["auth_value"] == f"Bearer {ORG_TOKEN}"
            assert isinstance(await access.decide(senv, desired(5)), access.Wait)
            with pytest.raises(access.AccessRefused) as refused:
                await access.resolve(senv, desired(6, depth=1, parent_session_id=session_id(4)))
            assert refused.value.reason == "model_quota_exhausted"
            assert mine not in await bound()
            assert mine not in pool.bindings.values()
            assert MEASURED_TOKEN not in found.log()

    async def main() -> None:
        async with model_env(store_dsn) as env:
            await body(env)

    asyncio.run(main())
