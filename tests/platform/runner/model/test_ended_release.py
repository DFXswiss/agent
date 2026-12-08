"""U-RUN-model (ADR-788 section 4): a running session on a shared subscription whose release ended - the hub's list (the
one rule of the page "Subscriptions" and of the placement) no longer names the session's organization, or the sealed
use no longer allows it.

- Another usable entry of the pool takes it in place at the renewal (as for a withdrawn use).
- Without one the gateway never keeps the ended subscription's token: the access is withdrawn at once and a running
  main session gets a `wait` pause while the accesses it may use are used up, or a `switch` pause when another access
  kind is allowed now; `model.fallback` suspends it and continues it. Without any access it fails
  `model_access_unavailable`, like a subagent.
- A pool that read no list yet and an entry still released (only used up) keep the former rules: the gateway keeps what
  it holds and nothing is withdrawn.

Real session starts against the fake guest over a real store; the hub's list is set on the pool directly (the fetch of
the records is covered by `test_operator_shared.py`)."""

from __future__ import annotations

import asyncio
import io
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.model import access, fallback, gateways, limits, operator, pauses, provision
from agent_runner.model.operator import Entry, Pool, Use

from ..credentials.kit import ALICE, Env
from ..credentials.subscription_kit import SubscriptionHub, subscription_body
from ..sessions.kit import desired
from .fallback_kit import FKit, entry, fallback_kit, state
from .kit import model_env
from .test_fallback import controls, mark, run, running, transitions
from .test_operator import token

ORG = desired().org_id
RECORD = "01930099-0000-7000-8000-0000000000e1"
SHARED = operator.SHARED_PREFIX + RECORD
SHARED_TOKEN = token(7)
SUB = "subscription"
REMOVED = (
    "The platform switched this session's model access from the organization's Claude subscription to the own Claude"
    " subscription because the organization's Claude subscription was removed. Continue the interrupted work."
)
Body = Callable[[FKit], Awaitable[None]]


def held(found: FKit, sid: str) -> str:
    """The token the session's gateway holds: the last provisioning of the session."""
    tokens = [str(c["auth_value"]) for s, c in found.credentials() if s == sid]
    return tokens[-1].removeprefix("Bearer ")


async def on_shared(found: FKit, monkeypatch: pytest.MonkeyPatch, sid: str) -> None:
    """The session moved onto the shared subscription the hub releases for its organization."""

    async def kept(_context: Any, _pool: Any) -> None:
        return None  # the list is set below, the record is not fetched in this unit

    monkeypatch.setattr(operator, "refresh_shared", kept)
    pool = found.pool
    pool.shared[SHARED] = Entry((0, 0, 1, 0), SHARED_TOKEN, None)
    pool.uses[SHARED] = Use(owner=ALICE, pool=False, orgs=frozenset({ORG}), version=1)
    pool.released = {SHARED: frozenset({ORG})}
    await operator.bind(found.context, pool, sid, SHARED)
    await gateways.refresh(found.kit.session_env, await found.stored(sid))
    assert held(found, sid) == SHARED_TOKEN


async def files_used_up(found: FKit) -> None:
    for name in ("a", "b"):
        await mark(found, limits.operator_key(name))


def end_release(found: FKit) -> None:
    """The owner left the organization: the hub's list no longer names it for the subscription."""
    found.pool.released = {}


async def renew(found: FKit, sid: str) -> None:
    await gateways.refresh(found.kit.session_env, await found.stored(sid))


def case(store_dsn: str, tmp_path: Path, body: Body, **options: Any) -> None:
    run(store_dsn, tmp_path, body, **options)


def test_another_entry_takes_the_session_in_place(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        await on_shared(found, monkeypatch, sid)
        end_release(found)
        await renew(found, sid)
        assert found.pool.bindings[sid] in ("a", "b")
        assert held(found, sid) in (token(1), token(2))
        assert await found.pause_row(sid) is None
        assert (await found.stored(sid)).state == "working"
        assert "shared_release_ended" not in found.log()

    case(store_dsn, tmp_path, body, own=False)


def test_without_another_entry_the_access_is_withdrawn_and_the_session_waits(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, model_access_pref=SUB)
        await on_shared(found, monkeypatch, sid)
        await files_used_up(found)
        end_release(found)
        await renew(found, sid)
        assert found.credentials()[-1][1]["models_allowed"] == []  # the ended subscription's token is gone at once
        assert f"shared_release_ended session_id={sid} file={SHARED}" in found.log()
        withdrawn = f"access_withdrawn session_id={sid} access=subscription cause=release_ended moved=true"
        assert withdrawn in found.log()
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.interrupted, pause.from_access) == ("wait", True, access.OPERATOR)
        assert pause.until is not None
        waits = [item["wait_until"] for item in await found.kit.of_kind("session_wait")]
        assert waits
        assert waits[-1] is not None
        # the step suspends it like a session on an exhausted pool; it is never failed
        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == ["interrupt", "suspend"]
        reasons = [(t["state"], t["reason"]) for t in await transitions(found, sid)]
        assert ("suspended", "model_quota_exhausted") in reasons
        assert ("failed", "model_access_unavailable") not in reasons
        # withdrawn: no renewal hands the ended token back
        await renew(found, sid)
        assert found.credentials()[-1][1]["models_allowed"] == []

    case(
        store_dsn,
        tmp_path,
        body,
        own=False,
        desired_state=state(entry(1, to_platform=False, model_access_pref=SUB)),
    )


def test_a_release_back_before_the_step_still_suspends_the_withdrawn_session(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The release ends and returns before the step ran: the idle session's gateway holds no credential any more (it was
    withdrawn), so the step suspends it instead of ending its wait in place - its next prompt resumes it, and the
    resume resolves the access anew."""

    async def body(found: FKit) -> None:
        sid = await running(found, state_="idle", model_access_pref=SUB)
        await on_shared(found, monkeypatch, sid)
        await files_used_up(found)
        end_release(found)
        await renew(found, sid)
        assert sid in access.provisions(found.context).withdrawn
        pause = await found.pause_row(sid)
        assert pause is not None
        assert pause.kind == "wait"
        found.pool.released = {SHARED: frozenset({ORG})}  # released again
        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == ["suspend"]
        assert (await found.stored(sid)).state == "suspended"
        assert await found.pause_row(sid) is None

    case(
        store_dsn,
        tmp_path,
        body,
        own=False,
        desired_state=state(entry(1, to_platform=False, model_access_pref=SUB)),
    )


def test_with_another_access_kind_the_session_is_switched(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, model_access_pref=SUB)
        await on_shared(found, monkeypatch, sid)
        await files_used_up(found)
        end_release(found)
        await renew(found, sid)
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.until, pause.from_access) == ("switch", None, access.OPERATOR)
        assert sid in pauses.state_of(found.context).pending
        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == ["interrupt", "suspend"]
        assert found.guest.texts() == [REMOVED]
        assert await found.pause_row(sid) is None
        assert sid not in found.pool.bindings  # on the own subscription now

    case(store_dsn, tmp_path, body, desired_state=state(entry(1, model_access_pref=SUB)))


def test_without_any_access_the_session_fails(store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, model_access_pref=SUB)
        await on_shared(found, monkeypatch, sid)
        for name in ("a", "b"):
            (Path(str(found.pool.directory)) / f"{name}.token").unlink()
        found.pool.scan()
        end_release(found)
        await renew(found, sid)
        assert (await found.stored(sid)).state == "failed"
        last = (await transitions(found, sid))[-1]
        assert (last["state"], last["reason"]) == ("failed", "model_access_unavailable")
        assert f"access_withdrawn session_id={sid} access=subscription cause=release_ended" in found.log()

    case(store_dsn, tmp_path, body, own=False, desired_state=state(entry(1, model_access_pref=SUB)))


def test_a_still_released_entry_that_is_used_up_keeps_the_former_rules(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, model_access_pref=SUB)
        await on_shared(found, monkeypatch, sid)
        await files_used_up(found)
        await mark(found, limits.operator_key(SHARED))
        before = len(found.credentials())
        await renew(found, sid)
        assert len(found.credentials()) == before  # the gateway keeps what it holds; `model.fallback` handles it
        assert f"operator_pool_exhausted session_id={sid} file={SHARED}" in found.log()
        assert "shared_release_ended" not in found.log()
        # a pool that has read no list yet has no known end either
        found.pool.released = None
        await renew(found, sid)
        assert len(found.credentials()) == before
        assert sid not in access.provisions(found.context).withdrawn
        # nor has a list of a hub before ADR-788, whose row names no organizations
        found.pool.released, found.pool.unknown = {}, frozenset({SHARED})
        await renew(found, sid)
        assert len(found.credentials()) == before
        assert sid not in access.provisions(found.context).withdrawn

    case(store_dsn, tmp_path, body, own=False, desired_state=state(entry(1, model_access_pref=SUB)))


def test_a_reprovisioning_withdraws_an_ended_release(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, model_access_pref=SUB)
        await on_shared(found, monkeypatch, sid)
        await files_used_up(found)
        end_release(found)
        await gateways.reprovision(found.kit.session_env, sid)
        assert found.credentials()[-1][1]["models_allowed"] == []
        assert f"access_withdrawn session_id={sid} access=subscription cause=release_ended moved=true" in found.log()

    case(
        store_dsn,
        tmp_path,
        body,
        own=False,
        desired_state=state(entry(1, to_platform=False, model_access_pref=SUB)),
    )


def test_only_a_running_main_session_is_paused_for_an_ended_release(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await running(found, model_access_pref=SUB)
        await on_shared(found, monkeypatch, sid)
        await files_used_up(found)
        stored = await found.stored(sid)
        assert not await gateways._moved(senv, replace(stored, depth=1), gateways.ENDED)  # a subagent fails
        await found.state(sid, "prompt_delivering")
        assert not await gateways._moved(senv, stored, gateways.ENDED)  # still starting: fails
        assert await found.pause_row(sid) is None
        # a removed own access of a bound session is no ended release: its pool access was revoked
        await found.state(sid, "working")
        assert not await gateways._moved(senv, stored, "credential_deleted")
        assert await gateways._moved(senv, stored, gateways.ENDED)

    case(
        store_dsn,
        tmp_path,
        body,
        own=False,
        desired_state=state(entry(1, to_platform=False, model_access_pref=SUB)),
    )


def test_a_session_on_a_subscription_listed_by_an_older_hub_keeps_the_former_rules(store_dsn: str) -> None:
    """ADR-788 section 5: a hub before ADR-788 lists the subscription without `orgs`. A session already running on it
    stays on it by its sealed use - also on a pool without any token file for its organization -, while no new session
    is placed on it; with the hub's `orgs` back, nothing changed for it."""

    async def body(env: Env) -> None:
        hub = SubscriptionHub(env.hub).install()
        record = hub.add(subscription_body(token=SHARED_TOKEN, use={"pool": False, "orgs": [ORG]}), owner=ALICE)
        name = operator.SHARED_PREFIX + record
        row = {"subscription_id": record, "owner_id": ALICE}
        released = state(entry(1, to_platform=False), subscriptions={"api": 5, "shared": [{**row, "orgs": [ORG]}]})
        async with fallback_kit(env, None, files=(), own=False, desired_state=released) as found:
            sid = await running(found)
            pool = await operator.refreshed(found.context)
            assert pool is not None
            assert pool.bindings == {sid: name}
            before = len(found.credentials())
            found.set_desired(state(entry(1, to_platform=False), subscriptions={"api": 4, "shared": [row]}))
            await renew(found, sid)
            assert (pool.released, pool.unknown, sorted(pool.entries())) == ({}, frozenset({name}), [name])
            assert pool.former(name, ORG)
            assert not pool.allowed(name, ORG)  # no new session is placed on it
            assert await operator.pick(found.context, ORG) is None
            assert len(found.credentials()) == before  # nothing withdrawn, nothing renewed
            assert sid not in access.provisions(found.context).withdrawn
            assert (await found.stored(sid)).state == "working"
            assert "operator_access_revoked" not in found.log()
            assert "shared_release_ended" not in found.log()

    async def main() -> None:
        async with model_env(store_dsn) as env:
            await body(env)

    asyncio.run(main())


@pytest.mark.parametrize("unreadable", ["owner", "record", "not_an_object"])
def test_a_list_with_an_unreadable_row_is_no_known_end(store_dsn: str, unreadable: str) -> None:
    """REVIEW.md "An automatic write on uncertain data": the session's row turns unreadable (a malformed owner or record
    ID, or no object at all). The list is then no complete projection: nothing is withdrawn, and a list without such a
    row that leaves the subscription out ends it again."""

    async def body(env: Env) -> None:
        hub = SubscriptionHub(env.hub).install()
        record = hub.add(subscription_body(token=SHARED_TOKEN, use={"pool": False, "orgs": [ORG]}), owner=ALICE)
        name = operator.SHARED_PREFIX + record
        row = {"subscription_id": record, "owner_id": ALICE, "orgs": [ORG]}
        broken: object = {
            "owner": {**row, "owner_id": "not-a-uuid"},
            "record": {**row, "subscription_id": 7},
            "not_an_object": [record, ALICE],
        }[unreadable]
        released = state(entry(1, to_platform=False), subscriptions={"api": 5, "shared": [row]})
        async with fallback_kit(env, None, files=(), own=False, desired_state=released) as found:
            sid = await running(found)
            pool = await operator.refreshed(found.context)
            assert pool is not None
            assert pool.bindings == {sid: name}
            assert not pool.partial
            before = len(found.credentials())
            found.set_desired(state(entry(1, to_platform=False), subscriptions={"api": 5, "shared": [broken]}))
            await renew(found, sid)
            assert (pool.released, pool.partial) == ({}, True)
            assert pool.unsettled(name)
            assert not pool.ended(name, ORG)
            assert len(found.credentials()) == before  # nothing withdrawn, nothing revoked
            assert sid not in access.provisions(found.context).withdrawn
            assert f"shared_list_unreadable session_id={sid} file={name}" in found.log()
            assert "shared_release_ended" not in found.log()
            assert "operator_access_revoked" not in found.log()
            # a readable list that leaves it out is a known end
            found.set_desired(state(entry(1, to_platform=False), subscriptions={"api": 5, "shared": []}))
            await renew(found, sid)
            assert not pool.partial
            assert not pool.unsettled(name)
            assert pool.ended(name, ORG)
            assert f"shared_release_ended session_id={sid} file={name}" in found.log()

    async def main() -> None:
        async with model_env(store_dsn) as env:
            await body(env)

    asyncio.run(main())


def _target_env(pool: Pool, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    async def refreshed(_context: Any) -> Pool:
        return pool

    monkeypatch.setattr(operator, "refreshed", refreshed)
    monkeypatch.setattr(access, "upstream_anthropic", lambda _context: "https://upstream.invalid")
    monkeypatch.setattr(provision, "owner_credential", lambda **_kw: {"auth_value": "x"})
    context = SimpleNamespace(log=io.StringIO())
    env = SimpleNamespace(context=context, catalog=None, log=lambda text: context.log.write(text + "\n"))
    session = SimpleNamespace(id="s1", org_id=ORG, owner_id=ALICE, model_id=None)
    return env, session


def test_an_ended_release_of_an_organization_the_pool_no_longer_serves(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ended entry was all the pool held for the organization (`serves` is false): `ENDED`, not the revocation of
    the pool, so the session is paused rather than failed when another access is allowed."""
    pool = Pool(directory=None, orgs=frozenset(), wall=lambda: 5000.0)
    pool.shared[SHARED] = Entry((0, 0, 1, 0), SHARED_TOKEN, None)
    pool.uses[SHARED] = Use(owner=ALICE, pool=False, orgs=frozenset({ORG}), version=1)
    pool.released = {}
    env, session = _target_env(pool, monkeypatch)
    found = asyncio.run(gateways.operator_target(cast(Any, env), cast(Any, session), SHARED))
    assert found == gateways.ENDED
    assert f"shared_release_ended session_id=s1 file={SHARED}" in env.context.log.getvalue()
    # a token file of an organization the pool no longer serves stays a revocation
    found = asyncio.run(gateways.operator_target(cast(Any, env), cast(Any, session), "file"))
    assert found is None
    assert "operator_access_revoked session_id=s1" in env.context.log.getvalue()
