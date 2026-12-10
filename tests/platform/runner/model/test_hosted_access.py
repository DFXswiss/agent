"""U-RUN-model (ADR-320, change of 2026-12-04): the hosted orchestrator runs on the subscriptions of the other sessions.

Owner's words: "Also der Orchestrator soll ganz normal laufen, nichts privates Abo." The main session with the built-in
profile `orchestrator` in its owner's private organization takes the platform's pool of an organization of its owner -
never the owner's own subscription, also while that one has room -, is paused for model quota by the pool's rules
when every entry is used up and continues by itself at the earliest release; the renewal keeps it on the pool. Every
other session keeps its walk (the owner's own subscription first). Real session starts against the fake guest over
the credential hub and a real store; the verified organization logs are a stand-in book (as in
`tests/platform/runner/orchestrator`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.billing import pause as billing_pause
from agent_runner.billing import state as billing_state
from agent_runner.model import access, fallback, gateways, hosted, limits, operator
from agent_runner.orgs.book import ATTRIBUTE as BOOK
from agent_runner.profiles import state as profiles
from agent_runner.profiles.model import ORCHESTRATOR_OPERATIONS

from ..sessions.kit import ORG, OWNER, desired, session_id
from .fallback_kit import AT, HOUR, FKit, entry, state
from .kit import FLASH, OPUS, TOKEN
from .test_fallback import controls, mark, run, running, transitions
from .test_operator import token

POOL_ORG = "01930001-0000-7000-8000-00000000f001"
OTHER_ORG = "01930001-0000-7000-8000-00000000f000"
ORCHESTRATOR = {"name": "orchestrator", "operations": sorted(ORCHESTRATOR_OPERATIONS), "reads": "all"}
"""The built-in snapshot since ADR-912 (its read-only lookups)."""
LABEL = "SELECT model_label FROM runner.session WHERE id = %s"


def log_of(*, private: bool, members: dict[str, str]) -> Any:
    """A verified log's state: `members` maps a principal to its kind (`user`, `agent`)."""
    principals = {user: SimpleNamespace(id=user, kind=kind, active=True) for user, kind in members.items()}

    def member(user: str) -> Any:
        return principals.get(user)

    return SimpleNamespace(state=SimpleNamespace(private=private, member=member, principals=principals))


@dataclass
class Book:
    """The verified logs this device acts in (`orgs.book.OrgBook.log`, `acting_orgs`): the owner's private
    organization (the session's), an organization of the owner the pool serves and one the owner belongs to that the
    pool does not serve."""

    logs: dict[str, Any] = field(
        default_factory=lambda: {
            ORG: log_of(private=True, members={OWNER: "user"}),
            POOL_ORG: log_of(private=False, members={OWNER: "user"}),
            OTHER_ORG: log_of(private=False, members={OWNER: "user"}),
        }
    )

    def log(self, org: str) -> Any:
        return self.logs.get(org)

    def acting_orgs(self) -> list[str]:
        return sorted(self.logs)


async def setup(found: FKit, profile: dict[str, Any] | None = ORCHESTRATOR) -> Book:
    """The daemon's book; the pool serves `POOL_ORG` only; the hub lists the session's profile."""
    book = Book()
    setattr(found.context, BOOK, book)
    found.pool.orgs = frozenset({POOL_ORG})
    section = {"api": 1, "sessions": {session_id(1): profile}, "workgroups": {}}
    async with found.env.pool.connection() as conn:
        await profiles.store(conn, {profiles.SECTION: section})
    return book


async def label(found: FKit, sid: str) -> str:
    rows = await found.env.rows(LABEL, sid)
    return str(rows[0][0])


def test_the_hosted_orchestrator_starts_on_the_pool_not_on_the_own_subscription(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        await setup(found)
        sid = await running(found, state_="idle")
        # the owner's own subscription has room, still the orchestrator takes the pool of the owner's organization
        assert found.pool.bindings == {sid: "a"}
        assert await label(found, sid) == access.OPERATOR
        assert await hosted.org_for(found.context, await found.stored(sid)) == POOL_ORG
        # the renewal keeps it on its entry (it is judged for the pool organization, not as "not served")
        await gateways.refresh(found.kit.session_env, await found.stored(sid))
        assert "operator_access_revoked" not in found.log()
        assert all(c["auth_value"] != f"Bearer {TOKEN}" for _s, c in found.credentials())
        # entry `a` used up: the reconcile step leaves it to the renewal, which moves it to `b` of the same pool
        await mark(found, limits.operator_key("a"))
        assert await fallback._used_up(found.kit.session_env, await found.stored(sid)) is None
        await gateways.refresh(found.kit.session_env, await found.stored(sid))
        assert found.pool.bindings == {sid: "b"}
        assert found.credentials()[-1][1]["auth_value"] == f"Bearer {token(2)}"

        # billing stays the task's: the usage is the pool's (`operator`) and the private organization's credit rules
        # hold the session, never the pool organization's
        stored = await found.stored(sid)
        async with found.env.pool.connection() as conn:
            assert await billing_state.origin(conn, stored) == "operator"
        credit = {"api": 1, "active": True, "orgs": {ORG: {"exhausted": True}, POOL_ORG: {"exhausted": False}}}
        found.set_desired({**state(entry(1)), "billing": credit})
        assert billing_pause.deferred(found.kit.session_env, stored) is billing_pause.charged(
            found.kit.session_env, stored
        )
        found.set_desired({**state(entry(1)), "billing": {**credit, "orgs": {POOL_ORG: {"exhausted": True}}}})
        assert billing_pause.deferred(found.kit.session_env, stored) is False

    run(store_dsn, tmp_path, body, desired_state=state(entry(1)))


def test_a_required_model_the_pool_does_not_serve_gives_the_orchestrator_no_access(
    store_dsn: str, tmp_path: Path
) -> None:
    """ADR-641 section 2: the task's model is never replaced by another. The hosted orchestrator walks only the pool, so
    a required model the subscription catalog does not allow leaves it without an access; one it allows takes the
    pool as before."""

    async def body(found: FKit) -> None:
        await setup(found)
        senv = found.kit.session_env
        other = await access.walk(senv, desired(model_id_pref=FLASH, model_required=True), probe=True)
        assert (other.found, other.fitting, other.releases) == (None, [], [])
        assert found.pool.bindings == {}
        # as a preference only (the person's default) the pool still takes the session, on its own default model
        assert (await access.walk(senv, desired(model_id_pref=FLASH), probe=True)).fitting == [access.OPERATOR]
        served = await access.walk(senv, desired(model_id_pref=OPUS, model_required=True), probe=True)
        assert served.fitting == [access.OPERATOR]
        assert served.found is not None
        # ADR-791: a hosted orchestrator bound to DFX access (the hub's binding) is never served by the pool either
        crossed = await access.walk(senv, desired(bound_family=access.OPENROUTER, bound_model_id=FLASH), probe=True)
        assert (crossed.found, crossed.fitting, crossed.releases) == (None, [], [])

    run(store_dsn, tmp_path, body, desired_state=state(entry(1)))


def test_every_other_session_keeps_the_own_subscription_first(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        await setup(found, profile=None)
        sid = await running(found, state_="idle")
        assert found.pool.bindings == {}
        assert await label(found, sid) == "subscription"
        assert await hosted.org_for(found.context, await found.stored(sid)) == ORG

    run(store_dsn, tmp_path, body, desired_state=state(entry(1)))


def test_a_used_up_pool_pauses_the_orchestrator_and_it_continues_at_the_release(store_dsn: str, tmp_path: Path) -> None:
    """The quota pause follows the pool's rules (no crossing to the own subscription) and ends by itself."""

    async def body(found: FKit) -> None:
        await setup(found)
        sid = await running(found)
        assert found.pool.bindings == {sid: "a"}
        await mark(found, limits.operator_key("a"), AT + HOUR)
        await mark(found, limits.operator_key("b"), AT + 2 * HOUR)
        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == ["interrupt", "suspend"]
        last = (await transitions(found, sid))[-1]
        assert (last["state"], last["reason"], last["dfx_choice"]) == ("suspended", "model_quota_exhausted", False)
        decided = await access.decide(found.kit.session_env, desired())
        assert isinstance(decided, access.Wait)
        assert decided.until == AT + HOUR
        # the release time passes: the pause ends by itself and the session continues on the pool
        found.wall.now = AT + HOUR
        await fallback.run_once(found.deliverer)
        assert found.guest.texts()[-1] == fallback.AVAILABLE
        assert await found.pause_row(sid) is None
        # the own subscription, free all along, was never taken
        assert all(c["auth_value"] != f"Bearer {TOKEN}" for _s, c in found.credentials())
        assert await label(found, sid) == access.OPERATOR
        await found.env.sync.pusher.drain()  # the contract-checking hub takes the transitions

    run(store_dsn, tmp_path, body, desired_state=state(entry(1)))


async def _no_pool(_context: Any) -> None:
    return None


@pytest.mark.parametrize(
    "change",
    [
        "subagent",
        "no_owner",
        "no_book",
        "no_pool",
        "no_profile",
        "other_profile",
        "with_operations",
        "org_not_acting",
        "not_private",
        "owner_not_in_private",
        "not_sole_user",
        "no_pool_org",
        "pool_org_agent",
    ],
)
def test_only_the_hosted_orchestrator_of_a_private_organization_takes_the_pool_of_its_owner(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    async def body(found: FKit) -> None:
        profile: dict[str, Any] | None = {
            "no_profile": None,
            "other_profile": {**ORCHESTRATOR, "name": "read_only"},
            # a type beyond the read-only lookups of ADR-912: no longer the hosted orchestrator
            "with_operations": {**ORCHESTRATOR, "operations": [*ORCHESTRATOR["operations"], "github.push"]},
        }.get(change, ORCHESTRATOR)
        book = await setup(found, profile)
        if change == "no_book":
            setattr(found.context, BOOK, None)
            monkeypatch.setattr(found.context, "identity", None, raising=False)  # nothing to build one from
            # a bound session is judged for its own organization: nothing is proven without verified logs
            stand_in = SimpleNamespace(id=session_id(1), org_id=ORG)
            assert await hosted.org_for(found.context, stand_in) == ORG  # type: ignore[arg-type]
        if change == "no_pool":
            monkeypatch.setattr(operator, "refreshed", _no_pool)
        if change == "org_not_acting":
            del book.logs[ORG]
        if change == "not_private":
            book.logs[ORG] = log_of(private=False, members={OWNER: "user"})
        if change == "owner_not_in_private":
            book.logs[ORG] = log_of(private=True, members={})
        if change == "not_sole_user":  # a hub that marks a session of a shared "private" organization
            book.logs[ORG] = log_of(private=True, members={OWNER: "user", OTHER_ORG: "user"})
        if change == "no_pool_org":
            found.pool.orgs = frozenset({"01930001-0000-7000-8000-00000000ffff"})
        if change == "pool_org_agent":
            book.logs[POOL_ORG] = log_of(private=False, members={OWNER: "agent"})
        item = desired(depth=1, parent_session_id=session_id(9)) if change == "subagent" else desired()
        found_org = await hosted.pool_org_of(
            found.context,
            session_id=item.session_id,
            parent_id=item.parent_session_id,
            depth=item.depth,
            org_id=item.org_id,
            owner_id=None if change == "no_owner" else item.owner_id,
        )
        assert found_org is None

    run(store_dsn, tmp_path, body, desired_state=state(entry(1)))


def test_the_pool_organization_is_the_first_one_the_pool_serves(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`OTHER_ORG` sorts first but the pool does not serve it; the session's own organization is never taken; a daemon
    without a book builds it from its identity; without a daemon context there is nothing to prove."""

    async def body(found: FKit) -> None:
        book = await setup(found)
        assert await hosted.pool_org(found.kit.session_env, desired()) == POOL_ORG
        found.pool.orgs = frozenset({ORG, POOL_ORG})
        assert await hosted.pool_org(found.kit.session_env, desired()) == POOL_ORG
        setattr(found.context, BOOK, None)
        monkeypatch.setattr(found.context, "identity", object(), raising=False)
        monkeypatch.setattr(hosted, "book_for", lambda _context: book)
        assert await hosted.pool_org(found.kit.session_env, desired()) == POOL_ORG
        assert (
            await hosted.pool_org_of(
                None, session_id=session_id(1), parent_id=None, depth=0, org_id=ORG, owner_id=OWNER
            )
            is None
        )

    run(store_dsn, tmp_path, body, desired_state=state(entry(1)))


@pytest.mark.parametrize("operations", [[], ["github.get_issue"], sorted(ORCHESTRATOR_OPERATIONS)])
def test_an_older_or_a_narrower_orchestrator_snapshot_still_takes_the_pool(
    store_dsn: str, tmp_path: Path, operations: list[str]
) -> None:
    """ADR-912 section 3: the snapshot before the migration (no type) and any part of the lookups keep the marker."""

    async def body(found: FKit) -> None:
        await setup(found, {**ORCHESTRATOR, "operations": operations})
        assert await hosted.pool_org(found.kit.session_env, desired()) == POOL_ORG

    run(store_dsn, tmp_path, body, desired_state=state(entry(1)))
