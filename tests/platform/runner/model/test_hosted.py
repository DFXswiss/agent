"""U-RUN-model (ADR-320 section 1, change of 2026-12-04; KONZEPT E-73, ADR-818 sections 2, 5 and 10): the hosted
orchestrator runs on a subscription of an organization of its owner - and **the hub chooses** that organization and
the subscription. What is left on the runner is its own check of such an order (`model.hosted.served_for`): the
organizations a subscription may serve the session for are its own and, for the main session with the built-in profile
`orchestrator` in its owner's private organization, those its owner is an active user member of. The runner tests
membership; it names no organization and picks none.

Real session starts against the fake guest over the credential hub and a real store; the verified organization logs
are a stand-in book (as in `tests/platform/runner/orchestrator`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.model import access, gateways, hosted, operator, ordered, orders
from agent_runner.orgs.book import ATTRIBUTE as BOOK
from agent_runner.profiles import state as profiles

from ..sessions.kit import ORG, OWNER, desired, session_id
from .fallback_kit import ENTRY_A, LISTED, FKit, on_entry
from .kit import TOKEN
from .test_admin_private import LOGIN, RECORD, _org_records
from .test_operator import token
from .test_orders import case, give, secret

OWN = operator.own(OWNER)
"""The own sessions of the session's owner, which every session with an owner is served for (`hosted.served_for`)."""
POOL_ORG = "01930001-0000-7000-8000-00000000f001"
OTHER_ORG = "01930001-0000-7000-8000-00000000f000"
ORCHESTRATOR = {"name": "orchestrator", "operations": [], "reads": "all"}
SERVED = {"api": orders.API, "shared": [{**row, "orgs": [POOL_ORG]} for row in LISTED], "duplicates": []}
"""`subscriptions` of the device state: the shared subscriptions of the kit, released for `POOL_ORG` only."""


def log_of(*, private: bool, members: dict[str, str]) -> Any:
    """A verified log's state: `members` maps a principal to its kind (`user`, `agent`)."""
    principals = {user: SimpleNamespace(id=user, kind=kind, active=True) for user, kind in members.items()}

    def member(user: str) -> Any:
        return principals.get(user)

    return SimpleNamespace(state=SimpleNamespace(private=private, member=member, principals=principals))


@dataclass
class Book:
    """The verified logs this device acts in (`orgs.book.OrgBook.log`, `acting_orgs`): the owner's private
    organization (the session's), an organization of the owner the shared subscriptions serve and another one the
    owner belongs to."""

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
    """The daemon's book; the shared subscriptions serve `POOL_ORG` only, by the hub's list and by their sealed use;
    the hub lists the session's profile."""
    book = Book()
    setattr(found.context, BOOK, book)
    found.pool.sealed_for = frozenset({POOL_ORG})
    section = {"api": 1, "sessions": {session_id(1): profile}, "workgroups": {}}
    async with found.env.pool.connection() as conn:
        await profiles.store(conn, {profiles.SECTION: section})
    return book


def ordered_seat(found: FKit) -> Any:
    """Session 1 ordered onto the shared subscription `a`, which the hub releases for `POOL_ORG` only."""
    item = give(found, 1, on_entry("a"))
    found.set_desired({**(found.kit.session_env.desired or {}), "subscriptions": SERVED})
    return item


def test_the_hosted_orchestrator_is_served_on_the_ordered_subscription_of_its_owners_organization(
    store_dsn: str, tmp_path: Path
) -> None:
    async def body(found: FKit) -> None:
        env = found.kit.session_env
        await setup(found)
        # the organizations a subscription may serve it for: its own and those of its owner
        assert await hosted.of_desired(env, desired()) == {OWN, ORG, POOL_ORG, OTHER_ORG}
        # the hub ordered a shared subscription that serves an organization of the owner, so the check lets it pass
        report = await found.start(1, **vars(ordered_seat(found)))
        assert report.started, found.log()
        sid = session_id(1)
        await found.state(sid, "working")
        assert found.pool.bindings == {sid: ENTRY_A}
        assert [secret(body) for _sid, body in found.credentials()] == [token(1)]
        stored = await found.stored(sid)
        assert await hosted.of_session(found.context, stored) == {OWN, ORG, POOL_ORG, OTHER_ORG}
        # the renewal keeps it on its entry: it is judged for the owner's organizations, not as "not served"
        await gateways.refresh(env, stored)
        assert "shared_release_ended" not in found.log()
        assert await found.kit.of_kind("access_refused") == []
        # the owner's own subscription, there all along, was never taken: the runner chose nothing
        assert all(secret(body) != TOKEN for _sid, body in found.credentials())

    case(store_dsn, tmp_path, body)


def test_any_other_session_is_refused_a_subscription_that_does_not_serve_its_organization(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ordered, "NEXT_S", 0.0)

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        await setup(found, profile=None)
        assert await hosted.of_desired(env, desired()) == {OWN, ORG}
        # the same order for a session that is no hosted orchestrator: it does not serve its organization
        report = await found.start(1, **vars(ordered_seat(found)))
        assert not report.started
        assert await found.kit.of_kind("access_refused") == [
            {"session_id": session_id(1), "seq": 1, "reason": orders.NOT_RELEASED}
        ]
        assert found.pool.bindings == {}
        assert found.credentials() == []

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("profile", [ORCHESTRATOR, None], ids=["hosted", "ordinary"])
def test_the_hosted_orchestrator_is_served_on_the_second_programs_record_of_its_owners_organization(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: dict[str, Any] | None
) -> None:
    """The same check for the second program: an order names a record of an organization of the owner, which this device
    opens with that organization's key - for the hosted orchestrator only; every other session of the private
    organization is refused the record."""
    asked = _org_records(monkeypatch, {POOL_ORG: RECORD})
    monkeypatch.setattr(access, "own_body", lambda _env, _desired, kind, found, family: {"secret": found.secret})
    order = orders.Order(seq=2, kind="subscription", source=orders.SHARED, subscription_id=RECORD)

    async def body(found: FKit) -> None:
        await setup(found, profile)
        env, item = found.kit.session_env, desired()
        if profile is None:
            with pytest.raises(ordered.Refused) as refused:
                await ordered._program_org(env, item, order, cast(Any, None), "openai")
            assert refused.value.reason == orders.UNREADABLE
            assert asked == [ORG]
            return
        resolved = await ordered._program_org(env, item, order, cast(Any, None), "openai")
        assert (resolved.stamp.owner_id, resolved.stamp.record) == (POOL_ORG, RECORD)
        assert resolved.credential == {"secret": LOGIN["token"]}
        assert asked == [ORG, OTHER_ORG, POOL_ORG]  # its own organization, then the owner's by their IDs

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize(
    "change",
    [
        "subagent",
        "no_owner",
        "no_book",
        "no_profile",
        "other_profile",
        "org_not_acting",
        "not_private",
        "owner_not_in_private",
        "not_sole_user",
    ],
)
def test_only_the_hosted_orchestrator_of_a_private_organization_is_served_for_its_owners_organizations(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    async def body(found: FKit) -> None:
        profile: dict[str, Any] | None = {
            "no_profile": None,
            "other_profile": {**ORCHESTRATOR, "name": "read_only"},
        }.get(change, ORCHESTRATOR)
        book = await setup(found, profile)
        if change == "no_book":
            setattr(found.context, BOOK, None)
            monkeypatch.setattr(found.context, "identity", None, raising=False)  # nothing to build one from
        if change == "org_not_acting":
            del book.logs[ORG]
        if change == "not_private":
            book.logs[ORG] = log_of(private=False, members={OWNER: "user"})
        if change == "owner_not_in_private":
            book.logs[ORG] = log_of(private=True, members={})
        if change == "not_sole_user":  # a hub that marks a session of a shared "private" organization
            book.logs[ORG] = log_of(private=True, members={OWNER: "user", OTHER_ORG: "user"})
        item = desired(depth=1, parent_session_id=session_id(9)) if change == "subagent" else desired()
        served = await hosted.served_for(
            found.context,
            session_id=item.session_id,
            parent_id=item.parent_session_id,
            depth=item.depth,
            org_id=item.org_id,
            owner_id=None if change == "no_owner" else item.owner_id,
        )
        assert served == ({ORG} if change == "no_owner" else {OWN, ORG})

    case(store_dsn, tmp_path, body)


LOOKUPS = [
    "browser.close",
    "browser.open",
    "github.checkout",
    "github.get_checks",
    "github.get_issue",
    "github.get_job_logs",
    "github.get_pull_request",
    "github.list_commits",
    "github.list_issues",
    "github.list_pull_requests",
    "github.list_repositories",
    "github.list_reviews",
]
"""The snapshot's types of ADR-912 (`agent_hub.profiles.model.ORCHESTRATOR_LOOKUPS`), before those of ADR-2807."""


@pytest.mark.parametrize("operations", [[], LOOKUPS, ["github.get_checks"], [*LOOKUPS, "github.push"]])
def test_the_hub_names_the_hosted_orchestrator_by_its_profile_name_alone(
    store_dsn: str, tmp_path: Path, operations: list[str]
) -> None:
    """ADR-912 section 4 (E-76): the runner takes the name `orchestrator` the hub sends as its decision and holds no
    list of types of its own - the snapshot before the migration (no type), the read-only lookups and any other set the
    hub gives under that name are the hosted orchestrator alike."""

    async def body(found: FKit) -> None:
        await setup(found, {**ORCHESTRATOR, "operations": operations})
        assert await hosted.of_desired(found.kit.session_env, desired()) == {OWN, ORG, POOL_ORG, OTHER_ORG}

    case(store_dsn, tmp_path, body)


def test_the_owners_organizations_are_those_of_the_verified_logs_where_the_owner_is_a_user(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An organization where the owner's principal is an agent is none of the owner's; a daemon without a book builds
    it from its identity; without a daemon context there is nothing to prove."""

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        book = await setup(found)
        book.logs[POOL_ORG] = log_of(private=False, members={OWNER: "agent"})
        assert await hosted.of_desired(env, desired()) == {OWN, ORG, OTHER_ORG}
        setattr(found.context, BOOK, None)
        monkeypatch.setattr(found.context, "identity", object(), raising=False)
        monkeypatch.setattr(hosted, "book_for", lambda _context: book)
        assert await hosted.of_desired(env, desired()) == {OWN, ORG, OTHER_ORG}
        own = await hosted.served_for(
            None, session_id=session_id(1), parent_id=None, depth=0, org_id=ORG, owner_id=OWNER
        )
        assert own == {OWN, ORG}

    case(store_dsn, tmp_path, body)
