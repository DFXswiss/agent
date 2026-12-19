"""GitHub access is the organization's decision (ADR-1778): the same code under different organization permissions.

Every organization, repository and key here is invented: the organizations `ORG_A` (holds the hub's installation) and
`ORG_B` (holds none), the repositories `synthetic-org/alpha` (in A's scope), `synthetic-org/beta` (at the double, in
no organization's scope) and `synthetic-other/gamma` (listed by B). GitHub is the pull reader's double
(`tests/platform/hub/pulls/github_double.py`) behind an `httpx.MockTransport` on the invented host `HOST`, so no test
reaches a real host: every request the transport saw is asserted to have gone to `HOST`.
"""

from __future__ import annotations

import ast
import asyncio
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub import github_access
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import open_pool
from agent_hub.features import Switches
from agent_hub.merging import grants
from agent_hub.merging.github_writer import AppWriter, WriterError
from agent_hub.merging.policy import Pinned
from agent_hub.pulls import core_repos, reader, sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError
from agent_hub.stream.publish import MemoryPublisher, set_publisher
from tests.platform.hub import installation
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.installation import ORG_A, ORG_B
from tests.platform.hub.pulls.github_double import FakeBranch, FakePull, FakeRepo, GitHub

HOST = "github-double.test"
API = f"https://{HOST}"
ALPHA = CoreRepo("synthetic-org/alpha", None, ("develop", "main"), ())
BETA = CoreRepo("synthetic-org/beta", None, ("main",), ())
GAMMA = CoreRepo("synthetic-other/gamma", None, ("main",), ())
ENVIRONMENTS = ("dev", "stg", "prd", "local")
HEAD = "a" * 40
QUERY = "query { rateLimit { remaining resetAt } repository(owner: $owner, name: $name) { id } }"


@pytest.fixture
def pool(migrated_db: HubDatabase) -> Iterator[Any]:
    opened = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=2)
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture(autouse=True)
def frames() -> Iterator[MemoryPublisher]:
    found = MemoryPublisher()
    previous = set_publisher(found)
    try:
        yield found
    finally:
        set_publisher(previous)


@pytest.fixture(autouse=True)
def entries(monkeypatch: pytest.MonkeyPatch) -> None:
    """`core_repos.json` names candidates only (inventory): the scope is each organization's own rows."""
    monkeypatch.setattr(core_repos, "load", lambda path=core_repos.PATH: (ALPHA, BETA, GAMMA))


class Recorded:
    """The double behind a transport that records the host and path of every request it saw."""

    def __init__(self) -> None:
        self.github = GitHub()
        for name in ("synthetic-org/alpha", "synthetic-org/beta", "synthetic-other/gamma"):
            self.github.repos[name] = FakeRepo(
                branches={"develop": FakeBranch(HEAD), "main": FakeBranch(HEAD)},
                pulls={5: FakePull(5, HEAD, title="01a2ffff - A synthetic change")},
            )
        self.seen: list[tuple[str, str]] = []

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.seen.append((request.url.host, request.url.path))
            return self.github.handle(request)

        return httpx.MockTransport(handle)

    def hosts(self) -> set[str]:
        return {host for host, _ in self.seen}

    def repos_read(self) -> set[str]:
        return {f"{variables['owner']}/{variables['name']}".lower() for _, variables in self.github.queries}


def _list(writer: psycopg.Connection[Any], org: str, entries: tuple[CoreRepo, ...], clock: FixedClock) -> None:
    """The organization's own core repository list (its configuration on the hub)."""
    with writer.transaction():
        sync.write_list(writer, org, entries, {}, clock() - timedelta(seconds=1))


def _context(pool: Any, clock: FixedClock, environment: str, org: str | None = ORG_A) -> SimpleNamespace:
    return SimpleNamespace(
        pool=pool, clock=clock, config=installation.config(Switches(environment), org=org, github_api_url=API)
    )


def _client(context: Any, recorded: Recorded, clock: FixedClock) -> GitHubApp:
    """The client `github_access.client_of` builds - the installation's credentials, endpoint and scope - with the
    double's transport (`test_the_hub_builds_every_client_with_the_organization_s_scope` holds the two together)."""
    found = github_access.installation_of(context.config)
    scope = github_access.scope_of(context)
    assert found is not None
    assert scope is not None
    return GitHubApp(
        found.credentials,
        transport=recorded.transport(),
        clock=lambda: clock().timestamp(),
        api_url=found.api_url,
        scope=scope.covers,
    )


def _rows(writer: psycopg.Connection[Any]) -> dict[tuple[str, str], tuple[str, list[int]]]:
    """Per organization and repository: the reader's state and the stored pull request numbers."""
    found: dict[tuple[str, str], tuple[str, list[int]]] = {}
    rows = writer.execute(
        "SELECT r.org_id, r.full_name, r.reader, coalesce(array_agg(p.number ORDER BY p.number)"
        " FILTER (WHERE p.number IS NOT NULL), '{}') FROM hub.core_repo r"
        " LEFT JOIN hub.core_pull p ON p.repo_id = r.id WHERE r.unlisted_at IS NULL"
        " GROUP BY r.org_id, r.full_name, r.reader"
    ).fetchall()
    for org, name, state, numbers in rows:
        found[(str(org), str(name))] = (str(state), list(numbers))
    return found


# --- scenario 1, 3 and 7: the same reader in every environment, org A's scope only, parity, no real host -------------


@pytest.mark.parametrize("environment", ENVIRONMENTS)
def test_the_same_reader_reads_only_the_organization_s_scope_in_every_environment(
    writer: psycopg.Connection[Any], pool: Any, environment: str
) -> None:
    """Org A's installation reads A's authorized repository; org B, which lists A's repository and one of its own,
    gets nothing read and learns nothing; a repository in no scope is never asked. The facts are the same in DEV,
    STG, PRD and local, and every request went to the double's host."""
    clock = FixedClock()
    _list(writer, ORG_A, (ALPHA,), clock)
    _list(writer, ORG_B, (ALPHA, GAMMA), clock)
    context = _context(pool, clock, environment)
    recorded = Recorded()
    found = reader.Reader(_client(context, recorded, clock), github_access.scope_of(context))
    found.run(context)
    assert _rows(writer) == {
        (ORG_A, "synthetic-org/alpha"): ("ok", [5]),
        (ORG_B, "synthetic-org/alpha"): ("not_configured", []),
        (ORG_B, "synthetic-other/gamma"): ("not_configured", []),
    }
    assert recorded.repos_read() == {"synthetic-org/alpha"}
    assert recorded.hosts() == {HOST}


# --- scenario 2 and 3: outside the scope and another organization's repository look alike ---------------------------


def test_outside_the_scope_and_another_organization_s_repository_are_refused_alike(
    writer: psycopg.Connection[Any], pool: Any
) -> None:
    """The same organization is refused on a repository outside its scope, a repository another organization lists
    is refused the same way, and so is one that exists nowhere: one code, one status, one text, and nothing sent -
    not even the token exchange - so no answer tells whether the repository exists."""
    clock = FixedClock()
    _list(writer, ORG_A, (ALPHA,), clock)
    _list(writer, ORG_B, (GAMMA,), clock)
    context = _context(pool, clock, "prd")
    recorded = Recorded()
    client = _client(context, recorded, clock)
    with pool.connection() as connection:
        assert github_access.refresh(context, connection) is not None

    async def refusals() -> set[tuple[str, int | None, str]]:
        found: set[tuple[str, int | None, str]] = set()
        for name in ("synthetic-org/beta", "synthetic-other/gamma", "synthetic-org/nowhere", "SYNTHETIC-ORG/BETA"):
            owner, repo = name.split("/")
            for call in (
                client.rest(f"/repos/{name}/branches/main"),
                client.graphql(QUERY, {"owner": owner, "name": repo}),
            ):
                with pytest.raises(GitHubAppError) as refused:
                    await call
                found.add((refused.value.code, refused.value.status, str(refused.value)))
        for call in (client.rest("/rate_limit"), client.graphql(QUERY, {})):  # a call that names no repository
            with pytest.raises(GitHubAppError) as refused:
                await call
            found.add((refused.value.code, refused.value.status, str(refused.value)))
        return found

    assert asyncio.run(refusals()) == {("not_found", 404, "not_found (404)")}
    assert recorded.seen == []


# --- the merge writer: org A on X acts, org A on Y and org B on X are refused alike ----------------------------------


class Tokens:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def token(self, repo: str, permissions: Any) -> str:
        self.asked.append(repo)
        return "ghs_synthetic"

    def drop(self, repo: str, permissions: Any, token: str) -> None:
        return None


def _pinned(org: str, repo: str) -> Pinned:
    return Pinned(
        id=str(uuid7()), repo=repo, number=5, base="develop", head_sha=HEAD, policy_version="v", attempts=0, org=org
    )


def test_the_merge_writer_acts_only_for_the_organization_and_its_scope(
    writer: psycopg.Connection[Any], pool: Any
) -> None:
    clock = FixedClock()
    _list(writer, ORG_A, (ALPHA,), clock)
    _list(writer, ORG_B, (GAMMA,), clock)
    seen: list[tuple[str, str]] = []

    def github(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.url.path))
        return httpx.Response(200, json={"merged": True, "sha": "c" * 40})

    scope = github_access.Scope(ORG_A)
    with pool.connection() as connection:
        assert scope.refresh(connection) == frozenset({"synthetic-org/alpha"})
    tokens = Tokens()
    merger = AppWriter(tokens, access=scope.permits, transport=httpx.MockTransport(github), api_url=API)
    assert merger.merge(_pinned(ORG_A, "synthetic-org/alpha"), "squash").outcome == "merged"
    assert (set(tokens.asked), seen) == ({"synthetic-org/alpha"}, [(HOST, "/repos/synthetic-org/alpha/pulls/5/merge")])
    asked = len(tokens.asked)
    refusals = set()
    for org, repo in (
        (ORG_A, "synthetic-org/beta"),  # outside A's scope
        (ORG_B, "synthetic-org/alpha"),  # A's repository, asked for by B
        (ORG_B, "synthetic-other/gamma"),  # B's own listing: B holds no installation on this hub
        (ORG_B, "synthetic-org/nowhere"),  # exists nowhere
    ):
        written = merger.merge(_pinned(org, repo), "squash")
        refusals.add((written.outcome, written.code))
        with pytest.raises(WriterError) as read:
            merger.merged_at(_pinned(org, repo))
        refusals.add(("read", read.value.code))
        assert merger.dequeue(_pinned(org, repo)) is False
    assert refusals == {("refused", "not_found"), ("read", "not_found")}
    assert len(tokens.asked) == asked  # no token was asked for a refused request
    assert len(seen) == 1


# --- scenario 4: a workgroup restriction and a user without the right ------------------------------------------------


def test_a_workgroup_restriction_and_a_user_without_the_right_are_refused(owner: psycopg.Connection[Any]) -> None:
    """The hub's merge path also needs the person's grant in the request's workgroup (ADR-1660 section 1): a grant of
    one workgroup covers no request of another, and a person without a grant is covered by none. The grant table
    admits only the repositories of the owner's mandate, so its name is the one string here that is not invented; no
    GitHub is involved."""
    person, other, wg, elsewhere = (UUID(str(uuid7())) for _ in range(4))
    repo = sorted(grants_repos())[0]
    owner.execute(
        "INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)"
        " VALUES (%s, %s, %s, %s, %s, 'develop', false, %s, now())",
        (uuid7(), ORG_A, wg, person, repo, person),
    )
    now = owner.execute("SELECT now()").fetchone()
    assert now is not None
    assert grants.covering(owner, wg, person=person, repo=repo, base="develop", now=now[0]) is not None
    assert grants.covering(owner, elsewhere, person=person, repo=repo, base="develop", now=now[0]) is None
    assert grants.covering(owner, wg, person=other, repo=repo, base="develop", now=now[0]) is None


def grants_repos() -> frozenset[str]:
    from agent_hub.merging import MERGE_REPOS  # noqa: PLC0415

    return MERGE_REPOS


# --- scenario 5: a hub without a provisioned credential for an organization -----------------------------------------


@pytest.mark.parametrize("environment", ENVIRONMENTS)
def test_a_hub_without_an_installation_reads_nothing_and_keeps_running(
    writer: psycopg.Connection[Any], pool: Any, environment: str
) -> None:
    clock = FixedClock()
    _list(writer, ORG_A, (ALPHA,), clock)
    context = _context(pool, clock, environment, org=None)
    assert (github_access.client_of(context), github_access.scope_of(context)) == (None, None)
    assert github_access.installation_for(context.config, ORG_A) is None
    reader._state["reader"] = None
    try:
        for _ in range(2):  # the job keeps running pass after pass
            assert reader.read_pulls(context) == set()
        made = reader._state["reader"]
        assert made is not None
        assert made.app is None
    finally:
        reader._state["reader"] = None
    assert _rows(writer) == {(ORG_A, "synthetic-org/alpha"): ("not_configured", [])}


# --- the hub builds every client with the scope ----------------------------------------------------------------------


def test_the_hub_builds_every_client_with_the_organization_s_scope(pool: Any) -> None:
    """`client_of` binds the scope: before the organization's rows are read nothing is permitted, and the refusal
    comes before any request (this client has no test transport: a sent request would fail differently)."""
    context = _context(pool, FixedClock(), "prd")
    client = github_access.client_of(context)
    assert client is not None

    async def call() -> None:
        await client.rest("/repos/synthetic-org/alpha")

    with pytest.raises(GitHubAppError, match=r"^not_found \(404\)$"):
        asyncio.run(call())


def test_no_module_of_the_hub_builds_an_app_client_of_its_own() -> None:
    """Every GitHub path of the hub takes its client from `github_access.client_of` (ADR-1778): no other module
    constructs `GitHubApp`."""
    root = Path(github_access.__file__).parent
    allowed = {root / "github_access.py", root / "pulls" / "github_app.py"}
    found = []
    for path in sorted(root.rglob("*.py")):
        if path in allowed:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) == "GitHubApp":
                found.append(str(path.relative_to(root)))
    assert found == []


# --- ADR-1191: the scope's one statement ---------------------------------------------------------------------------


def test_the_scope_is_one_keyed_statement_within_100_ms(writer: psycopg.Connection[Any]) -> None:
    """The scope is read at the start of a job's pass, never in a request; still its one statement holds the bound
    of ADR-1191 on every run, with 300 repositories of the organization beside 300 of another one."""
    for org, prefix in ((ORG_A, "synthetic-org"), (ORG_B, "synthetic-other")):
        with writer.transaction():
            for index in range(300):
                writer.execute(
                    "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, now())",
                    (uuid7(), org, f"{prefix}/repo-{index:03d}"),
                )
    scope = github_access.Scope(ORG_A)
    worst = 0.0
    for _ in range(20):
        started = time.perf_counter()
        with writer.transaction():
            found = scope.refresh(writer)
        worst = max(worst, time.perf_counter() - started)
        assert len(found) == 300
    assert worst < 0.1, f"the scope's statement took {worst * 1000:.1f} ms"
    plan = writer.execute("EXPLAIN " + github_access.AUTHORIZED, (ORG_A,)).fetchall()
    assert any("core_repo" in str(row[0]) and "Index" in str(row[0]) for row in plan), plan
    assert scope.permits(ORG_A, "Synthetic-Org/Repo-007")
    assert not scope.permits(ORG_B, "synthetic-org/repo-007")
    assert not scope.permits(ORG_A, "synthetic-other/repo-007")


def test_a_listed_repository_leaves_the_scope_when_the_organization_unlists_it(writer: psycopg.Connection[Any]) -> None:
    clock = FixedClock()
    _list(writer, ORG_A, (ALPHA, BETA), clock)
    scope = github_access.Scope(ORG_A)
    with writer.transaction():
        assert scope.refresh(writer) == frozenset({"synthetic-org/alpha", "synthetic-org/beta"})
    with writer.transaction():
        sync.write_list(writer, ORG_A, (ALPHA,), {}, clock())
    with writer.transaction():
        assert scope.refresh(writer) == frozenset({"synthetic-org/alpha"})
    assert not scope.permits(ORG_A, "synthetic-org/beta")
