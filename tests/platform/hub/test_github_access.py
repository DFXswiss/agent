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
import json
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub import github_access
from agent_hub.centralbuilds import jobs as centraljobs
from agent_hub.centralbuilds import store as centralstore
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import open_pool
from agent_hub.dfx_app.provider import RepositoryFacts
from agent_hub.features import FEATURES, MERGE_EXECUTOR, Switches
from agent_hub.github_budgets import hub_meter
from agent_hub.merging import executor, grants, jobs, policy
from agent_hub.merging.github_writer import AppWriter, WriterError
from agent_hub.merging.policy import Pinned, TokenUnavailable
from agent_hub.pulls import core_repos, reader, sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.github_app import (
    READ_PERMISSIONS,
    TOKEN_NOT_AS_ASKED,
    GitHubApp,
    GitHubAppError,
    RateGuard,
    RestAnswer,
)
from agent_hub.records import outside_merge
from agent_hub.stream.publish import MemoryPublisher, set_publisher
from tests.platform.hub import installation
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.installation import ORG_A, ORG_B
from tests.platform.hub.measured import measured
from tests.platform.hub.pulls.github_double import FakeBranch, FakePull, FakeRepo, GitHub

HOST = "github-double.test"
API = f"https://{HOST}"
ALPHA = CoreRepo("synthetic-org/alpha", None, ("develop", "main"))
BETA = CoreRepo("synthetic-org/beta", None, ("main",))
GAMMA = CoreRepo("synthetic-other/gamma", None, ("main",))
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


INSTALLED = frozenset({"synthetic-org/alpha", "synthetic-org/beta", "synthetic-other/gamma"})
"""What the installation reaches as GitHub reports it (`InstalledRepositories`; here taken with `set_installed`)."""


def _client(context: Any, recorded: Recorded, clock: FixedClock, installed: frozenset[str] = INSTALLED) -> GitHubApp:
    """The client `github_access.client_of` builds - the installation's credentials, endpoint and scope - with the
    double's transport (`test_the_hub_builds_every_client_with_the_organization_s_scope` holds the two together); the
    installation reaches `installed`."""
    found = github_access.installation_of(context.config)
    scope = github_access.scope_of(context)
    assert found is not None
    assert scope is not None
    scope.set_installed(installed)
    return GitHubApp(
        found.credentials,
        transport=recorded.transport(),
        clock=lambda: clock().timestamp(),
        api_url=found.api_url,
        scope=scope.covers,
        permissions=READ_PERMISSIONS,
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


def test_the_scope_is_what_the_installation_reaches_and_the_organization_lists(
    writer: psycopg.Connection[Any], pool: Any
) -> None:
    """Neither half alone authorizes: the organization lists alpha and beta, its installation reaches beta and gamma,
    so only beta is read; a name of `core_repos.json` the installation does not reach is in no scope."""
    clock = FixedClock()
    _list(writer, ORG_A, (ALPHA, BETA), clock)
    context = _context(pool, clock, "prd")
    recorded = Recorded()
    reached = frozenset({"synthetic-org/beta", "synthetic-other/gamma"})
    found = reader.Reader(_client(context, recorded, clock, reached), github_access.scope_of(context))
    found.run(context)
    assert _rows(writer) == {
        (ORG_A, "synthetic-org/alpha"): ("not_configured", []),
        (ORG_A, "synthetic-org/beta"): ("ok", [5]),
    }
    assert recorded.repos_read() == {"synthetic-org/beta"}


def test_the_installation_s_repositories_are_read_bounded_and_kept_outside_requests() -> None:
    """`InstalledRepositories`: GitHub's `/installation/repositories` with a metadata-only token, page after page up to
    `MAX_INSTALLED`; a failed read keeps the last answer; `Scope.refresh_installed` asks at most every
    `INSTALLED_SECONDS`."""
    calls: list[str] = []
    pages = {page: [f"synthetic-org/repo-{page}-{index}" for index in range(100)] for page in range(1, 13)}
    failing = [False]

    def github(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if failing[0]:
            return httpx.Response(503, json={"message": "unavailable"})
        if request.url.path.endswith("/access_tokens"):
            asked = json.loads(request.content)
            assert asked == {"permissions": {"metadata": "read"}}
            return httpx.Response(
                201,
                json={
                    "token": "ghs_metadata",
                    "expires_at": "2099-01-01T00:00:00Z",
                    "permissions": asked["permissions"],  # GitHub echoes what it granted
                    "repository_selection": "selected",
                },
            )
        page = int(request.url.params["page"])
        names = pages[page]
        return httpx.Response(200, json={"total_count": 1200, "repositories": [{"full_name": n} for n in names]})

    found = github_access.installation_of(installation.config(github_api_url=API))
    assert found is not None
    source = github_access.InstalledRepositories(found, transport=httpx.MockTransport(github))
    now = [1000.0]
    scope = github_access.Scope(ORG_A, source, clock=lambda: now[0])
    scope.refresh_installed()
    assert len(scope.installed) == github_access.MAX_INSTALLED  # 10 pages, the rest in no scope
    assert calls.count("/installation/repositories") == 10
    before = len(calls)
    now[0] += 10
    scope.refresh_installed()
    assert len(calls) == before  # not due yet
    failing[0] = True
    now[0] += github_access.INSTALLED_SECONDS
    scope.refresh_installed()
    assert len(scope.installed) == github_access.MAX_INSTALLED  # a failed read keeps the last answer
    source.close()


def test_the_installation_s_listing_keeps_the_facts_of_its_newest_complete_answer() -> None:
    """ADR-4518 (review of #4518): the reader App's listing dropped everything but the names, so the set of covered
    repositories never learned that one is archived. It keeps GitHub's facts of the newest complete answer, by the name
    in lower case; a failed ask keeps the ones before."""
    answers: list[Any] = [
        [
            {"full_name": "Synthetic-Org/Old", "id": 71, "private": True, "archived": True, "default_branch": "main"},
            {"full_name": "synthetic-org/live", "id": 72, "private": False, "archived": False},
            {"id": 73, "archived": True},  # no name: nothing to keep
        ],
        None,
        [{"full_name": "synthetic-org/live", "id": 72, "private": False, "archived": True, "default_branch": "dev"}],
    ]

    def github(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            granted = json.loads(request.content)["permissions"]
            body = {"token": "ghs_metadata", "expires_at": "2099-01-01T00:00:00Z", "permissions": granted}
            return httpx.Response(201, json={**body, "repository_selection": "selected"})
        listed = answers.pop(0)
        if listed is None:
            return httpx.Response(503, json={"message": "unavailable"})
        return httpx.Response(200, json={"repositories": listed})

    found = github_access.installation_of(installation.config(github_api_url=API))
    assert found is not None
    wall = [1_800_000_000.0]
    source = github_access.InstalledRepositories(found, transport=httpx.MockTransport(github), clock=lambda: wall[0])
    now = [1000.0]
    scope = github_access.Scope(ORG_A, source, clock=lambda: now[0])
    assert scope.facts() == {}  # before the first answer
    assert scope.refresh_installed() is not None
    assert scope.installed == frozenset({"synthetic-org/old", "synthetic-org/live"})
    first = scope.facts()
    assert (first["synthetic-org/old"].archived, first["synthetic-org/old"].github_id) == (True, 71)
    assert (first["synthetic-org/old"].private, first["synthetic-org/old"].default_branch) == (True, "main")
    assert (first["synthetic-org/live"].archived, first["synthetic-org/live"].default_branch) == (False, None)
    # each fact carries the time its ask began, by the source's clock
    assert {fact.asked_at for fact in first.values()} == {datetime.fromtimestamp(wall[0], UTC)}
    now[0] += github_access.INSTALLED_SECONDS
    wall[0] += github_access.INSTALLED_SECONDS
    scope.refresh_installed()  # GitHub does not answer
    assert scope.facts() is first
    assert scope.installed == frozenset({"synthetic-org/old", "synthetic-org/live"})
    now[0] += github_access.INSTALLED_RETRY_SECONDS
    scope.refresh_installed()
    assert scope.installed == frozenset({"synthetic-org/live"})
    assert {name: (fact.archived, fact.default_branch) for name, fact in scope.facts().items()} == {
        "synthetic-org/live": (True, "dev")
    }
    scope.set_installed(frozenset({"synthetic-org/live"}))  # an answer that says no facts keeps the ones there are
    assert scope.facts()["synthetic-org/live"].archived is True
    source.close()


class _Overlapping:
    """A source of the installation's repositories whose asks the test ends in the order it chooses: each call of
    `answer` waits until its own answer is released."""

    def __init__(self) -> None:
        self.begun: list[threading.Event] = []
        self.released: list[threading.Event] = []
        self.answers: list[tuple[frozenset[str], dict[str, Any]]] = []
        self._lock = threading.Lock()

    def answer(self) -> tuple[frozenset[str], dict[str, Any]]:
        with self._lock:
            index = len(self.begun)
            begun, released = threading.Event(), threading.Event()
            self.begun.append(begun)
            self.released.append(released)
        begun.set()
        assert released.wait(10)
        return self.answers[index]

    def __call__(self) -> frozenset[str]:
        return self.answer()[0]


def test_two_asks_that_end_in_the_other_order_leave_the_names_and_the_facts_of_the_later_one() -> None:
    """Review 2 of #4615: the listing put its facts on itself before the scope checked the number of the ask, so of two
    asks that ended in the other order the names of the later ask stayed with the facts of the earlier one - an archive
    flag GitHub had taken back. The scope stores the facts with the names of the same ask, under the same check. Red
    before: `archived` true beside the names of the ask that said false."""

    def facts(archived: bool) -> dict[str, Any]:
        return {"synthetic-org/tool": RepositoryFacts(71, True, archived, "main")}

    source = _Overlapping()
    source.answers = [
        (frozenset({"synthetic-org/tool", "synthetic-org/gone"}), facts(True)),  # the earlier ask: still archived
        (frozenset({"synthetic-org/tool"}), facts(False)),  # the later ask: no longer archived
    ]
    scope = github_access.Scope(ORG_A, source, clock=lambda: 1000.0)
    first = threading.Thread(target=scope.refresh_installed)
    first.start()
    assert _wait(lambda: len(source.begun) == 1)
    second = threading.Thread(target=scope.refresh_installed)
    second.start()
    assert _wait(lambda: len(source.begun) == 2)
    source.released[1].set()  # the later ask ends first
    second.join(10)
    assert scope.installed == frozenset({"synthetic-org/tool"})
    assert scope.facts() == facts(False)
    source.released[0].set()  # the earlier ask ends last: its result is dropped whole
    first.join(10)
    assert not first.is_alive()
    assert not second.is_alive()
    assert scope.installed == frozenset({"synthetic-org/tool"})
    assert scope.facts() == facts(False)
    assert scope.answers == 1


def test_a_dropped_or_failed_result_changes_neither_the_names_nor_the_facts() -> None:
    kept = {"synthetic-org/tool": RepositoryFacts(71, True, False, "main")}
    scope = github_access.Scope(ORG_A, clock=lambda: 1000.0)
    older = scope._number()  # an ask that began first
    scope._publish(scope._number(), 1000.0, (frozenset({"synthetic-org/tool"}), False), facts=kept)
    scope._publish(older, 1000.0, (frozenset({"synthetic-org/other"}), False), facts={})  # and ended last: dropped
    assert scope.installed == frozenset({"synthetic-org/tool"})
    assert scope.facts() is kept
    scope._publish(scope._number(), 1000.0, None)  # a failed ask keeps both
    assert scope.installed == frozenset({"synthetic-org/tool"})
    assert scope.facts() is kept
    assert scope.failures == 1


def test_a_look_at_the_scope_says_when_the_older_of_its_two_reads_began() -> None:
    now = [100.0]
    answers: list[frozenset[str] | None] = [frozenset({"synthetic-org/alpha"}), None, frozenset()]

    def source() -> frozenset[str] | None:
        now[0] += 5  # GitHub takes its time
        return answers.pop(0)

    def listed() -> None:
        scope.refresh(SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchall=list)))

    scope = github_access.Scope(ORG_A, source, clock=lambda: now[0], wall=lambda: now[0])
    assert scope.seen().read_on is None
    scope.refresh_installed()
    assert scope.seen().read_on is None  # the organization's list is not read yet
    listed()
    assert scope.seen().read_on == 100
    now[0] += github_access.INSTALLED_SECONDS
    listed()
    scope.refresh_installed()  # a failed ask is no answer
    assert scope.seen().read_on == 100
    now[0] += github_access.INSTALLED_RETRY_SECONDS
    scope.refresh_installed()
    assert scope.seen().read_on == 105 + github_access.INSTALLED_SECONDS  # now the list is the older one


@pytest.mark.parametrize(("earlier", "holds"), [(40.0, 40.0), (None, 100.0), (140.0, 100.0)])
def test_an_answer_that_rests_on_an_earlier_read_holds_from_that_read(earlier: float | None, holds: float) -> None:
    """As the repositories of a further installation, which come from its last check; never from after the ask."""
    answer: tuple[Any, ...] = (frozenset({"synthetic-org/alpha"}), False, {}, earlier)
    scope = github_access.Scope(ORG_A, reach=lambda: answer, clock=lambda: 100.0, wall=lambda: 100.0)
    scope.refresh(SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchall=list)))
    scope.refresh_installed()
    assert scope.seen().read_on == holds
    assert scope.answered_on == 100.0


def _wait(done: Callable[[], bool]) -> bool:
    """Whether `done` came true within ten seconds: only the order of the threads is waited for, no interval."""
    ends = time.monotonic() + 10
    while not done():
        if time.monotonic() > ends:
            return False
        time.sleep(0.001)
    return True


def test_the_installation_s_own_client_is_in_the_hub_meter(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1914 section 2a (review findings 2 of 344b5f8 and 1 of afe40ae): the reads of the installed repositories
    are counted requests of the installation in the hub's meter, and a rate-limit answer is a held read; the token
    mint, a request with the App's JWT, counts in the App's own bucket (`app:<id>`), so its different limit, remaining
    and reset leave the installation's word and counts unchanged. Red before: the mint's answer was the
    installation's, which mixed two buckets into one budget and flipped its limit."""
    meter = hub_meter.Meter()
    monkeypatch.setattr(hub_meter, "METER", meter)
    rate = {"x-ratelimit-limit": "15000", "x-ratelimit-remaining": "14990", "x-ratelimit-reset": "1800000600"}
    app_rate = {"x-ratelimit-limit": "5000", "x-ratelimit-remaining": "4999", "x-ratelimit-reset": "1800003000"}

    def github(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            granted = json.loads(request.content)["permissions"]
            body = {"token": "ghs_metadata", "expires_at": "2099-01-01T00:00:00Z", "permissions": granted}
            return httpx.Response(201, headers=app_rate, json={**body, "repository_selection": "selected"})
        if request.url.params["page"] == "1":
            return httpx.Response(200, headers=rate, json={"repositories": [{"full_name": "synthetic-org/a"}] * 100})
        return httpx.Response(403, headers={**rate, "x-ratelimit-remaining": "0"}, json={"message": "limit"})

    found = github_access.installation_of(installation.config(github_api_url=API))
    assert found is not None
    source = github_access.InstalledRepositories(
        found, transport=httpx.MockTransport(github), clock=lambda: 1_800_000_000.0
    )
    assert source() is None  # the second page met the rate limit: no answer, the scope keeps its last one
    source.close()
    taken = {item.identity: item for item in meter.drain()}
    own_identity = hub_meter.identity_of(found.credentials.installation_id)
    app_identity = hub_meter.app_identity_of(found.credentials.app_id)
    assert own_identity is not None
    assert app_identity is not None
    assert set(taken) == {own_identity, app_identity}
    own = taken[own_identity]
    assert (own.resource, own.limit, own.remaining, own.reset) == ("core", 15000, 0, 1800000600)
    # the `403` of GitHub's rate limit is no counted request (ADR-2032 S0, the one count the meter takes), but a hold
    assert (dict(own.counted), dict(own.held), dict(own.longest)) == ({"read": 1}, {"read": 1}, {"read": 600})
    app = taken[app_identity]
    assert (app.resource, app.limit, app.remaining, app.reset) == ("core", 5000, 4999, 1800003000)
    assert (dict(app.counted), dict(app.held)) == ({"read": 1}, {})


NOW_EPOCH = 1_800_000_000.0
"""The clock of the exchange tests (epoch seconds; GitHub's `expires_at` is compared with it)."""
WRITE = {"contents": "write", "metadata": "read", "pull_requests": "write"}
EXCHANGE_CASES = (
    "widened",
    "widened-all",
    "no-permissions",
    "no-expiry",
    "expired",
    "within-margin",
    "malformed-expiry",
    "personal-token",
    "empty-token",
)
WRITER_CASES = (*EXCHANGE_CASES, "other-repository", "extra-repository", "no-repositories", "selection-all")


def _exchange(case: str, body: dict[str, Any]) -> dict[str, Any]:
    """GitHub's answer to a token exchange of `body`, exactly what was asked, then changed as `case` names."""
    names = body.get("repositories")
    answer: dict[str, Any] = {
        "token": "ghs_" + "t" * 36,
        "expires_at": "2027-01-15T09:00:00Z",  # an hour after NOW_EPOCH
        "permissions": dict(body["permissions"]),
        "repository_selection": "selected",
    }
    if names is not None:
        answer["repositories"] = [{"full_name": f"synthetic-org/{name}"} for name in names]
    changes: dict[str, dict[str, Any]] = {
        "widened": {"permissions": {**body["permissions"], "administration": "write"}},
        "widened-all": {"permissions": {**body["permissions"], "contents": "write"}, "repository_selection": "all"},
        "no-expiry": {"expires_at": None},
        "expired": {"expires_at": "2027-01-15T07:00:00Z"},
        "within-margin": {"expires_at": "2027-01-15T08:02:00Z"},  # 120 s after NOW_EPOCH, inside the 300 s margin
        "malformed-expiry": {"expires_at": "soon"},
        "personal-token": {"token": "ghp_" + "t" * 36},
        "empty-token": {"token": ""},
        "other-repository": {"repositories": [{"full_name": "synthetic-org/beta"}]},
        "extra-repository": {
            "repositories": [{"full_name": "synthetic-org/alpha"}, {"full_name": "synthetic-org/beta"}]
        },
        "selection-all": {"repository_selection": "all"},
    }
    answer.update(changes.get(case, {}))
    if case == "no-permissions":
        del answer["permissions"]
    if case == "no-repositories":
        del answer["repositories"]
    return answer


def _exchanging(case: str, calls: list[str]) -> httpx.MockTransport:
    def github(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/access_tokens"):
            return httpx.Response(201, json=_exchange(case, json.loads(request.content)))
        return httpx.Response(200, json={"total_count": 1, "repositories": [{"full_name": "synthetic-org/alpha"}]})

    return httpx.MockTransport(github)


def _writer_tokens(lifetime: float, now: list[float], calls: list[str]) -> github_access.InstallationTokens:
    """`InstallationTokens` on an exchange that answers exactly the asked token, expiring `lifetime` seconds after the
    exchange (by the clock `now`); it asks GitHub nothing else (follow-up of #4357: no read of the installation)."""

    def github(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST", request.url.path
        calls.append(request.url.path)
        answer = _exchange("exact", json.loads(request.content))
        answer["token"] = f"ghs_{len(calls):04d}" + "t" * 32
        answer["expires_at"] = datetime.fromtimestamp(now[0] + lifetime, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return httpx.Response(201, json=answer)

    found = github_access.installation_of(installation.config(github_api_url=API, github_writer=True))
    assert found is not None
    scope = github_access.Scope(ORG_A)
    scope.set_installed(frozenset({"synthetic-org/alpha"}))
    scope._listed = frozenset({"synthetic-org/alpha"})
    return github_access.InstallationTokens(
        found, scope, transport=httpx.MockTransport(github), clock=lambda: now[0], monotonic=lambda: now[0]
    )


def test_a_writer_token_expiring_within_the_margin_is_never_used() -> None:
    """As the shared provider refuses it (`invalid_answer` there): a token GitHub gives with less than
    `TOKEN_EXPIRY_MARGIN` left is refused `scope_refused`, is not kept, and each request exchanges again."""
    now, calls = [NOW_EPOCH], list[str]()
    tokens = _writer_tokens(120.0, now, calls)
    for _ in range(2):
        with pytest.raises(TokenUnavailable) as refused:
            tokens.token("synthetic-org/alpha", WRITE, org=ORG_A)
        assert refused.value.code == "scope_refused"
    assert tokens._tokens == {}
    assert len(calls) == 2
    tokens.close()


def test_a_writer_token_is_exchanged_again_once_less_than_the_margin_remains() -> None:
    """A token valid for 500 seconds is used and kept until `TOKEN_EXPIRY_MARGIN` before its expiry (200 seconds, before
    `KEPT_SECONDS`), then exchanged again."""
    now, calls = [NOW_EPOCH], list[str]()
    tokens = _writer_tokens(500.0, now, calls)
    first = tokens.token("synthetic-org/alpha", WRITE, org=ORG_A)
    now[0] += 500.0 - github_access.TOKEN_EXPIRY_MARGIN - 1  # just over the margin left
    assert tokens.token("synthetic-org/alpha", WRITE, org=ORG_A) == first
    assert len(calls) == 1
    now[0] += 2  # less than the margin left: exchanged again
    second = tokens.token("synthetic-org/alpha", WRITE, org=ORG_A)
    assert second != first
    assert len(calls) == 2
    tokens.close()


@pytest.mark.parametrize("permissions", ["write", "read"])
def test_a_kept_token_older_than_300_seconds_is_exchanged_anew(permissions: str) -> None:
    """Review 2 of #4357: a token valid for an hour is handed out up to `KEPT_SECONDS` (300 seconds) after its exchange
    and never later, the writer's write token and the token of its reads alike; the next ask exchanges anew, so GitHub
    judges the present grant. Nothing but the exchange is asked. Red on develop: kept up to `CONFIRM_SECONDS` (600
    seconds) after the last confirmation and up to `TOKEN_RENEW_SECONDS` (1,800 seconds) in all."""
    asked = WRITE if permissions == "write" else READ_ONLY
    assert github_access.KEPT_SECONDS == 300.0
    now, calls = [NOW_EPOCH], list[str]()
    tokens = _writer_tokens(3600.0, now, calls)
    first = tokens.token("synthetic-org/alpha", asked, org=ORG_A)
    now[0] = NOW_EPOCH + github_access.KEPT_SECONDS - 1
    assert tokens.token("synthetic-org/alpha", asked, org=ORG_A) == first
    now[0] = NOW_EPOCH + github_access.KEPT_SECONDS  # 300 seconds after the exchange: no longer handed out
    second = tokens.token("synthetic-org/alpha", asked, org=ORG_A)
    assert second != first
    assert calls == [calls[0]] * 2  # two exchanges, nothing else
    tokens.close()


READ_ONLY = {"metadata": "read", "pull_requests": "read"}
"""The permissions of the writer's read (`merge.read`)."""


class Installed:
    """The organization's own installation as GitHub answers its exchanges (finding 6 of Review 2 of #4187): its
    permissions, whether it is suspended or gone, and whether GitHub answers at all. Every other request is counted in
    `others`, which no test lets grow (Review 2 of #4357: no read of the installation)."""

    def __init__(self, now: list[float]) -> None:
        self.now = now
        self.permissions = {"metadata": "read", "contents": "write", "pull_requests": "write"}
        self.suspended = False
        self.gone = False
        self.status = 201
        self.down = False
        self.others: list[str] = []
        self.exchanges = 0
        self.slow: list[float] = []
        """Seconds each next given token's answer takes after GitHub evaluated the exchange (both clocks move on)."""
        self.withdrawn_in_flight = False
        """Whether `contents: write` is taken back while a slow answer is on its way."""
        self.during: dict[int, Callable[[], None]] = {}
        """What happens elsewhere while the exchange of that number is on its way, after GitHub gave the token."""

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method != "POST" or not path.endswith("/access_tokens"):
            self.others.append(f"{request.method} {path}")
            return httpx.Response(500, json={"message": "not asked for"})
        self.exchanges += 1
        if self.down:
            raise httpx.ConnectError("down")
        body = json.loads(request.content)
        if self.gone:
            return httpx.Response(404, json={"message": "Not Found"})
        if self.suspended:
            return httpx.Response(403, json={"message": "This installation has been suspended"})
        if self.status != 201:
            return httpx.Response(self.status, json={"message": "error"})
        if any(self.permissions.get(name) not in (level, "write") for name, level in body["permissions"].items()):
            return httpx.Response(422, json={"message": "The permissions requested are not granted"})
        answer = _exchange("exact", body)
        answer["token"] = f"ghs_{self.exchanges:04d}" + "t" * 32
        answer["expires_at"] = datetime.fromtimestamp(self.now[0] + 3600, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        if self.slow:
            self.now[0] += self.slow.pop(0)
            if self.withdrawn_in_flight:
                self.permissions["contents"] = "read"
        meanwhile = self.during.pop(self.exchanges, None)
        if meanwhile is not None:
            meanwhile()
        return httpx.Response(201, json=answer)


def _verifying(installed: Installed) -> github_access.InstallationTokens:
    """`InstallationTokens` of the organization's own installation behind `installed`, for `synthetic-org/alpha`."""
    found = github_access.installation_of(installation.config(github_api_url=API, github_writer=True))
    assert found is not None
    scope = github_access.Scope(ORG_A)
    scope.set_installed(frozenset({"synthetic-org/alpha"}))
    scope._listed = frozenset({"synthetic-org/alpha"})
    return github_access.InstallationTokens(
        found,
        scope,
        transport=httpx.MockTransport(installed.handler),
        clock=lambda: installed.now[0],
        monotonic=lambda: installed.now[0],
    )


def test_a_withdrawn_permission_ends_the_writers_kept_token_300_seconds_after_its_exchange() -> None:
    """Finding 6 of Review 2 of #4187 (security), as Review 2 of #4357 decided: the organization takes `contents:
    write` back from its own installation. The writer's kept token of it is handed out at most `KEPT_SECONDS` after its
    exchange; then each ask exchanges anew, GitHub refuses it (`not_granted`) and nothing is kept. The token of the
    reads, still granted, is exchanged anew as well. No request but the exchanges is sent."""
    installed = Installed([NOW_EPOCH])
    tokens = _verifying(installed)
    write = tokens.token("synthetic-org/alpha", WRITE, org=ORG_A)
    reads = tokens.token("synthetic-org/alpha", READ_ONLY, org=ORG_A)
    installed.permissions["contents"] = "read"
    installed.now[0] = NOW_EPOCH + github_access.KEPT_SECONDS - 1
    assert tokens.token("synthetic-org/alpha", WRITE, org=ORG_A) == write  # within the bound
    installed.now[0] = NOW_EPOCH + github_access.KEPT_SECONDS
    for exchanges in (3, 4):  # refused and nothing kept: each ask exchanges again
        with pytest.raises(TokenUnavailable, match="not_granted"):
            tokens.token("synthetic-org/alpha", WRITE, org=ORG_A)
        assert installed.exchanges == exchanges
    assert tokens.token("synthetic-org/alpha", READ_ONLY, org=ORG_A) != reads
    assert [key[1] for key in tokens._tokens] == [tuple(sorted(READ_ONLY.items()))]
    assert installed.others == []
    assert "ghs_" not in repr(tokens) + repr(list(tokens._tokens.values()))
    tokens.close()


@pytest.mark.parametrize(
    ("refusal", "code"),
    [("suspended", "scope_refused"), ("gone", "scope_refused"), ("error", "scope_refused"), ("down", "unreachable")],
)
def test_a_refused_new_exchange_keeps_nothing_and_hands_out_no_older_token(refusal: str, code: str) -> None:
    """Review 2 of #4357: 300 seconds after the exchange GitHub refuses the new one - the installation suspended or
    removed, a `500` - or does not answer. No older token is handed out in its place and nothing is kept, the write
    token and the reads' token alike; each later ask exchanges again."""
    installed = Installed([NOW_EPOCH])
    tokens = _verifying(installed)
    tokens.token("synthetic-org/alpha", WRITE, org=ORG_A)
    tokens.token("synthetic-org/alpha", READ_ONLY, org=ORG_A)
    if refusal == "error":
        installed.status = 500
    else:
        setattr(installed, refusal, True)
    installed.now[0] = NOW_EPOCH + github_access.KEPT_SECONDS
    for permissions in (WRITE, READ_ONLY):
        for _ in range(2):
            with pytest.raises(TokenUnavailable) as refused:
                tokens.token("synthetic-org/alpha", permissions, org=ORG_A)
            assert refused.value.code == code
    assert tokens._tokens == {}
    assert (installed.exchanges, installed.others) == (6, [])
    tokens.close()


def test_an_unchanged_grant_costs_one_exchange_per_300_seconds_and_no_read() -> None:
    """The budget (inventory H-02): a writer that asks every pass of 10 seconds for an hour costs 12 exchanges of its
    permission set and nothing else."""
    installed = Installed([NOW_EPOCH])
    tokens = _verifying(installed)
    for second in range(0, 3600, 10):
        installed.now[0] = NOW_EPOCH + second
        tokens.token("synthetic-org/alpha", WRITE, org=ORG_A)
    assert (installed.exchanges, installed.others) == (12, [])
    tokens.close()


@pytest.mark.parametrize(
    ("slow", "withdrawn", "handed", "exchanges"),
    [
        ([299.0], False, "ghs_0001", 1),  # within the bound: handed out and kept
        ([300.0], False, "ghs_0002", 2),  # the bound passed in flight: dropped, one fresh exchange
        ([300.0, 300.0], False, "unreachable", 2),  # late twice: the usual refusal, no third exchange
        ([300.0], True, "not_granted", 2),  # withdrawn in flight: GitHub refuses the fresh exchange
    ],
)
def test_a_token_whose_bound_passed_during_its_exchange_is_never_handed_out(
    slow: list[float], withdrawn: bool, handed: str, exchanges: int
) -> None:
    """Review 2 of #4390, finding 1 (security): the bound of `KEPT_SECONDS` is looked at again when the exchange
    answers. A token whose exchange took the whole bound may carry a permission withdrawn meanwhile: it is dropped and
    never handed out or kept; one fresh exchange follows, and a second late answer is `unreachable`. Red on develop:
    the late token was handed out once, and the withdrawn `contents: write` with it."""
    installed = Installed([NOW_EPOCH])
    installed.slow, installed.withdrawn_in_flight = list(slow), withdrawn
    tokens = _verifying(installed)
    if handed.startswith("ghs_"):
        assert tokens.token("synthetic-org/alpha", WRITE, org=ORG_A) == handed + "t" * 32
        assert [kept.value[:8] for kept in tokens._tokens.values()] == [handed]
    else:
        with pytest.raises(TokenUnavailable) as refused:
            tokens.token("synthetic-org/alpha", WRITE, org=ORG_A)
        assert refused.value.code == handed
        assert tokens._tokens == {}
    assert (installed.exchanges, installed.others) == (exchanges, [])
    tokens.close()


def test_a_kept_token_299_seconds_late_is_handed_out_only_for_the_rest_of_its_bound() -> None:
    """The bound counts from the start of the exchange, not from its answer: an answer 299 seconds late leaves one
    second."""
    installed = Installed([NOW_EPOCH])
    installed.slow = [299.0]
    tokens = _verifying(installed)
    first = tokens.token("synthetic-org/alpha", WRITE, org=ORG_A)
    installed.now[0] = NOW_EPOCH + github_access.KEPT_SECONDS - 0.5
    assert tokens.token("synthetic-org/alpha", WRITE, org=ORG_A) == first
    installed.now[0] = NOW_EPOCH + github_access.KEPT_SECONDS
    assert tokens.token("synthetic-org/alpha", WRITE, org=ORG_A) != first
    assert installed.exchanges == 2
    tokens.close()


@pytest.mark.parametrize("step", [-3600.0, 1000.0])
def test_the_age_of_a_kept_token_runs_on_the_monotonic_clock(step: float) -> None:
    """Review 2 of #4390, finding 1: a step of the wall clock - back by an hour, or ahead by 1,000 seconds, still
    before the expiry margin - neither lengthens nor shortens the bound of `KEPT_SECONDS`, which the monotonic clock
    measures. Red on develop: the bound ran on the wall clock, so the step back kept the token an hour longer and the
    step ahead exchanged it at once."""
    installed, monotonic = Installed([NOW_EPOCH]), [0.0]
    found = github_access.installation_of(installation.config(github_api_url=API, github_writer=True))
    assert found is not None
    scope = github_access.Scope(ORG_A)
    scope.set_installed(frozenset({"synthetic-org/alpha"}))
    scope._listed = frozenset({"synthetic-org/alpha"})
    tokens = github_access.InstallationTokens(
        found,
        scope,
        transport=httpx.MockTransport(installed.handler),
        clock=lambda: installed.now[0],
        monotonic=lambda: monotonic[0],
    )
    first = tokens.token("synthetic-org/alpha", WRITE, org=ORG_A)
    installed.now[0] += step
    monotonic[0] = github_access.KEPT_SECONDS - 1
    assert tokens.token("synthetic-org/alpha", WRITE, org=ORG_A) == first
    monotonic[0] = github_access.KEPT_SECONDS
    assert tokens.token("synthetic-org/alpha", WRITE, org=ORG_A) != first
    assert installed.exchanges == 2
    tokens.close()


@pytest.mark.parametrize("workflows", [False, True])
@pytest.mark.parametrize(
    ("slow", "removed_during", "exchanges"),
    [([], 1, 1), ([300.0], 1, 1), ([300.0], 2, 2)],
)
def test_a_repository_taken_off_the_list_during_an_exchange_gets_no_token(
    workflows: bool, slow: list[float], removed_during: int, exchanges: int
) -> None:
    """Review 2 of #4420, finding 1 (security): the organization takes the repository off its list while an exchange
    is on its way and GitHub still has it in the installation. The scope is judged again where the token is published:
    `repository_refused`, nothing kept, and no further exchange - after the first exchange, after a late first one, and
    after the second one that follows a late answer; a token of `workflows: write` alike. Red at a7c4a846: the token
    was handed out, also the fresh one after the late answer."""
    installed = Installed([NOW_EPOCH])
    installed.permissions["workflows"] = "write"
    installed.slow = list(slow)
    tokens = _verifying(installed)
    installed.during[removed_during] = lambda: setattr(tokens._scope, "_listed", frozenset())
    asked = {**WRITE, "workflows": "write"} if workflows else WRITE
    with pytest.raises(TokenUnavailable) as refused:
        tokens.token("synthetic-org/alpha", asked, org=ORG_A)
    assert refused.value.code == "repository_refused"
    assert tokens._tokens == {}
    assert (installed.exchanges, installed.others) == (exchanges, [])
    tokens.close()


class _WaitingLock:
    """The token source's lock, whose acquisitions each take the next of `waits` seconds on the clock `now` - another
    thread holds it meanwhile."""

    def __init__(self, now: list[float], waits: list[float]) -> None:
        self._lock = threading.Lock()
        self._now, self._waits = now, waits

    def __enter__(self) -> _WaitingLock:
        self._lock.acquire()
        if self._waits:
            self._now[0] += self._waits.pop(0)
        return self

    def __exit__(self, *_exc: object) -> None:
        self._lock.release()


@pytest.mark.parametrize(
    ("clock", "waits", "handed", "exchanges"),
    [
        ("both", [0.0, 300.0, 0.0], "ghs_0002", 2),  # past the age bound once it holds the lock: one fresh exchange
        ("both", [0.0, 300.0, 300.0], "unreachable", 2),  # twice: the usual refusal, no third exchange
        ("wall", [0.0, 3301.0, 0.0], "ghs_0002", 2),  # past GitHub's expiry margin once it holds the lock
        ("both", [0.0, 299.0], "ghs_0001", 1),  # within both bounds: published
    ],
)
def test_a_token_is_judged_where_it_is_published_under_the_lock(
    clock: str, waits: list[float], handed: str, exchanges: int
) -> None:
    """Review 2 of #4420, finding 2 (security): an exchange that answers within the bounds may still wait for the lock
    under which its token is published. The age (monotonic) and GitHub's expiry margin (wall clock) are judged inside
    that lock: a token past either is dropped, never kept or handed out, and the one fresh exchange runs outside the
    lock. Red at a7c4a846: the age was judged before the lock, the expiry not at all, and the late token was handed
    out."""
    installed, monotonic = Installed([NOW_EPOCH]), [0.0]
    found = github_access.installation_of(installation.config(github_api_url=API, github_writer=True))
    assert found is not None
    scope = github_access.Scope(ORG_A)
    scope.set_installed(frozenset({"synthetic-org/alpha"}))
    scope._listed = frozenset({"synthetic-org/alpha"})
    tokens = github_access.InstallationTokens(
        found,
        scope,
        transport=httpx.MockTransport(installed.handler),
        clock=lambda: installed.now[0],
        monotonic=(lambda: installed.now[0]) if clock == "both" else (lambda: monotonic[0]),
    )
    tokens._lock = _WaitingLock(installed.now, list(waits))  # type: ignore[assignment]
    if handed.startswith("ghs_"):
        assert tokens.token("synthetic-org/alpha", WRITE, org=ORG_A) == handed + "t" * 32
        assert [kept.value[:8] for kept in tokens._tokens.values()] == [handed]
    else:
        with pytest.raises(TokenUnavailable) as refused:
            tokens.token("synthetic-org/alpha", WRITE, org=ORG_A)
        assert refused.value.code == handed
        assert tokens._tokens == {}
    assert (installed.exchanges, installed.others) == (exchanges, [])
    tokens.close()


def test_an_executor_pass_without_a_write_asks_github_nothing(pool: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #4357, findings 1 and 2: on the organization's own installation the executor's passes ask GitHub
    nothing about the writer's tokens - no read of the installation (KONZEPT E-93) -, also for ten minutes after a
    kept token's exchange while GitHub answers nothing. Red on develop: from 300 seconds after the exchange each pass of
    10 seconds read the installation (`verify_due`), and a failed read was asked again at the next pass."""
    installed = Installed([NOW_EPOCH])
    made: list[github_access.InstallationTokens] = []
    original = github_access.InstallationTokens

    def wired(found: Any, scope: Any) -> github_access.InstallationTokens:
        tokens = original(
            found,
            scope,
            transport=httpx.MockTransport(installed.handler),
            clock=lambda: installed.now[0],
            monotonic=lambda: installed.now[0],
        )
        made.append(tokens)
        return tokens

    monkeypatch.setattr(github_access, "InstallationTokens", wired)
    # the scope's own read of the installation's repositories (H-02 and H-03 every 300 s) is not the writer's
    monkeypatch.setattr(github_access.Scope, "refresh_installed", lambda self: None)
    monkeypatch.setattr(executor, "run_pass", lambda pool, clock: 0)
    monkeypatch.setattr(jobs._Wired, "done", False)
    monkeypatch.setattr(jobs._Wired, "scope", None)
    config = installation.config(Switches("prd", frozenset({MERGE_EXECUTOR})), github_api_url=API, github_writer=True)
    context = SimpleNamespace(pool=pool, clock=FixedClock(), config=config)
    assert jobs.source_of(context, config) == (jobs.INSTALLATION, jobs.INSTALLATION)
    before = (policy.current(), policy.writer())
    try:
        assert jobs.execute(context) == 0
        (tokens,) = made
        scope = jobs._Wired.scope
        assert scope is not None
        scope.set_installed(frozenset({"synthetic-org/alpha"}))
        scope._listed = frozenset({"synthetic-org/alpha"})
        tokens.token("synthetic-org/alpha", WRITE, org=ORG_A)
        installed.down = True  # GitHub answers nothing any more
        for _ in range(60):  # ten minutes of passes, none of which writes
            installed.now[0] += jobs.INTERVAL_SECONDS
            assert jobs.execute(context) == 0
        assert (installed.exchanges, installed.others) == (1, [])
    finally:
        closing = getattr(policy.writer(), "close", None)
        if callable(closing):
            closing()
        policy.configure(assessor=before[0], writer_=before[1])
        github_access.reset()


@pytest.mark.parametrize("case", ["exact", *EXCHANGE_CASES])
def test_the_installation_s_repositories_are_read_only_with_exactly_a_metadata_token(case: str) -> None:
    """The token of the read must be exactly what was asked - an installation token of `metadata` read with a valid
    expiry -, as for every token of the shared provider (ADR-1759 section 3); with any other no read is sent and the
    scope stays unknown."""
    found = github_access.installation_of(installation.config(github_api_url=API))
    assert found is not None
    calls: list[str] = []
    source = github_access.InstalledRepositories(found, transport=_exchanging(case, calls), clock=lambda: NOW_EPOCH)
    scope = github_access.Scope(ORG_A, source)
    scope.refresh_installed()
    if case == "exact":
        assert scope.known
        assert scope.installed == frozenset({"synthetic-org/alpha"})
        assert calls[-1] == "/installation/repositories"
    else:
        assert scope.known is False
        assert "/installation/repositories" not in calls
        assert len(calls) == 1  # the exchange only
    source.close()


@pytest.mark.parametrize("case", ["exact", *WRITER_CASES])
def test_the_writer_keeps_only_exactly_the_asked_token(case: str) -> None:
    """`InstallationTokens` (`writer=yes`): a token for exactly the request's repository (selection `selected`, that one
    repository), exactly the asked permissions, a valid expiry and an installation token; any other answer is refused
    `scope_refused` and nothing is kept, so the next request exchanges again."""
    found = github_access.installation_of(installation.config(github_api_url=API, github_writer=True))
    assert found is not None
    scope = github_access.Scope(ORG_A)
    scope.set_installed(frozenset({"synthetic-org/alpha"}))
    scope._listed = frozenset({"synthetic-org/alpha"})
    calls: list[str] = []
    tokens = github_access.InstallationTokens(found, scope, transport=_exchanging(case, calls), clock=lambda: NOW_EPOCH)
    if case == "exact":
        assert tokens.token("synthetic-org/alpha", WRITE, org=ORG_A) == "ghs_" + "t" * 36
        assert tokens.token("synthetic-org/alpha", WRITE, org=ORG_A) == "ghs_" + "t" * 36
        assert len(calls) == 1  # kept, within the hour GitHub named
    else:
        for _ in range(2):
            with pytest.raises(TokenUnavailable) as refused:
                tokens.token("synthetic-org/alpha", WRITE, org=ORG_A)
            assert refused.value.code == "scope_refused"
        assert len(calls) == 2  # nothing kept: each request exchanges again, and nothing else is sent
        assert tokens._tokens == {}
    tokens.close()


def test_the_writer_never_keeps_a_token_of_workflows_write() -> None:
    """ADR-1759 section 3 (Review 2 of #4187 at 1b96196d): a token of `workflows: write` is exchanged for each write
    that asks for it and never kept, so GitHub judges the present grant every time, as the shared provider does
    (`dfx_app.provider.UNKEPT`); the token of `merge` stays kept."""
    found = github_access.installation_of(installation.config(github_api_url=API, github_writer=True))
    assert found is not None
    scope = github_access.Scope(ORG_A)
    scope.set_installed(frozenset({"synthetic-org/alpha"}))
    scope._listed = frozenset({"synthetic-org/alpha"})
    calls: list[str] = []
    tokens = github_access.InstallationTokens(
        found, scope, transport=_exchanging("exact", calls), clock=lambda: NOW_EPOCH
    )
    for _ in range(2):
        tokens.token("synthetic-org/alpha", {**WRITE, "workflows": "write"}, org=ORG_A)
    assert len(calls) == 2
    assert tokens._tokens == {}
    for _ in range(2):
        tokens.token("synthetic-org/alpha", WRITE, org=ORG_A)
    assert len(calls) == 3
    tokens.close()


@pytest.mark.parametrize(
    ("status", "headers", "content", "code"),
    [
        (422, {}, b'{"message": "The permissions requested are not granted to this installation."}', "not_granted"),
        (500, {}, b'{"message": "Server Error"}', "scope_refused"),
        (502, {}, b"<html>bad gateway</html>", "scope_refused"),
        (429, {"retry-after": "60"}, b'{"message": "too many"}', "scope_refused"),
        (403, {"x-ratelimit-remaining": "0"}, b'{"message": "API rate limit exceeded"}', "scope_refused"),
        (201, {}, b"not json", "unreachable"),  # a malformed answer: no lasting refusal either
    ],
)
def test_only_github_s_422_to_the_exchange_is_a_lasting_refusal_of_the_writer_token(
    status: int, headers: dict[str, str], content: bytes, code: str
) -> None:
    """ADR-1759 section 3: the writer ends a merge for the missing permission `workflows` only on a lasting refusal of
    the token (`github_writer.WORKFLOWS_TOKEN_REFUSALS`); of the organization's own installation that is GitHub's `422`
    alone (`not_granted`), every other answer stays a refusal the executor asks again."""
    found = github_access.installation_of(installation.config(github_api_url=API, github_writer=True))
    assert found is not None
    scope = github_access.Scope(ORG_A)
    scope.set_installed(frozenset({"synthetic-org/alpha"}))
    scope._listed = frozenset({"synthetic-org/alpha"})

    def github(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers=headers, content=content)

    tokens = github_access.InstallationTokens(
        found, scope, transport=httpx.MockTransport(github), clock=lambda: NOW_EPOCH
    )
    with pytest.raises(TokenUnavailable) as refused:
        tokens.token("synthetic-org/alpha", {**WRITE, "workflows": "write"}, org=ORG_A)
    assert refused.value.code == code
    assert tokens._tokens == {}
    tokens.close()


@pytest.mark.parametrize(
    ("status", "headers", "content", "ended"),
    [
        (422, {}, b'{"message": "The permissions requested are not granted to this installation."}', True),
        (500, {}, b'{"message": "Server Error"}', False),
        (429, {"retry-after": "60"}, b'{"message": "too many"}', False),
        (403, {"x-ratelimit-remaining": "0"}, b'{"message": "API rate limit exceeded"}', False),
        (201, {}, b"not json", False),
    ],
)
def test_the_writer_on_the_organization_s_own_installation_ends_a_workflow_merge_only_on_github_s_422(
    status: int, headers: dict[str, str], content: bytes, ended: bool
) -> None:
    """The review finding of #3831: the exchange of `merge.workflows` answers as named, the one of `merge` is given.
    Only GitHub's `422` ends a merge of a head that changes a workflow file (`workflows_permission_missing`); a `5xx`,
    a `429`, a rate-limit `403` and a malformed answer raise `WriterError` before anything is written, so the executor
    puts the request back and asks again, as before."""
    from agent_hub.merging.github_writer import AppWriter, WriterError  # noqa: PLC0415
    from agent_hub.merging.policy import WORKFLOWS_REFUSED, Pinned  # noqa: PLC0415

    found = github_access.installation_of(installation.config(github_api_url=API, github_writer=True))
    assert found is not None
    scope = github_access.Scope(ORG_A)
    scope.set_installed(frozenset({"synthetic-org/alpha"}))
    scope._listed = frozenset({"synthetic-org/alpha"})
    sent: list[str] = []

    def github(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/access_tokens"):
            sent.append(request.url.path)
            return httpx.Response(200, json={"sha": "c" * 40})
        body = json.loads(request.content)
        if "workflows" in body["permissions"]:
            return httpx.Response(status, headers=headers, content=content)
        return httpx.Response(201, json=_exchange("exact", body))

    tokens = github_access.InstallationTokens(
        found, scope, transport=httpx.MockTransport(github), clock=lambda: NOW_EPOCH
    )
    writer = AppWriter(tokens, access=lambda _org, _repo: True, transport=httpx.MockTransport(github))
    request = Pinned("r", "synthetic-org/alpha", 1, "develop", "b" * 40, "v", 0, org=ORG_A, workflows=True)
    if ended:
        written = writer.merge(request, "squash")
        assert (written.outcome, written.code) == ("refused", WORKFLOWS_REFUSED)
    else:
        with pytest.raises(WriterError):
            writer.merge(request, "squash")
    assert sent == []  # nothing written either way
    writer.close()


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

    def ready(self) -> bool:
        return True

    def organizations(self) -> frozenset[str]:
        return frozenset({ORG_A, ORG_B})  # the provider would serve either: the scope decides (ADR-1778)

    def token(self, repo: str, permissions: Any, *, org: str) -> str:
        self.asked.append(repo)
        return "ghs_synthetic"

    def drop(self, repo: str, permissions: Any, token: str, *, org: str) -> None:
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
    scope.set_installed(INSTALLED)
    with pool.connection() as connection:
        assert scope.refresh(connection) == frozenset({"synthetic-org/alpha"})
    tokens = Tokens()
    merger = AppWriter(tokens, access=scope.permission, transport=httpx.MockTransport(github), api_url=API)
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
        with pytest.raises(WriterError) as out:  # outside a known scope: the executor settles it (ADR-1778)
            merger.dequeue(_pinned(org, repo))
        refusals.add(("dequeue", out.value.code))
    assert refusals == {("refused", "not_found"), ("read", "not_found"), ("dequeue", "not_found")}
    assert len(tokens.asked) == asked  # no token was asked for a refused request
    assert len(seen) == 1


# --- one answer of GitHub per decision (ADR-2842) ---------------------------------------------------------------------

OWN, GIFT = "synthetic-org/alpha", "gift-org/shop"


@pytest.mark.parametrize("older", [(frozenset({OWN}), True), None], ids=["incomplete", "failed"])
def test_the_result_of_an_ask_that_a_later_one_overtook_changes_nothing(
    older: tuple[frozenset[str], bool] | None,
) -> None:
    """Two jobs ask at once and the one that began later ends first, with the complete answer. Before, the older result
    replaced it, and the further account's repositories were out of reach or undecided again."""
    asks: list[int] = []

    def reach() -> tuple[frozenset[str], bool] | None:
        asks.append(len(asks))
        if len(asks) > 1:
            return frozenset({OWN, GIFT}), False
        scope.refresh_installed()  # another job, while GitHub answers this one
        return older

    scope = github_access.Scope(ORG_A, reach=reach, clock=lambda: 0.0)
    scope.refresh_installed()
    assert len(asks) == 2
    assert (scope.installed, scope.decides(GIFT)) == (frozenset({OWN, GIFT}), True)
    assert (scope.answers, scope.failures, scope.failed_on) == (1, 0, None)


class Moving(github_access.Scope):
    """A scope for which another job's complete answer arrives right after each look at it."""

    def seen(self) -> github_access.Seen:
        found = super().seen()
        self.set_installed(frozenset({OWN, GIFT}))
        return found


@pytest.mark.parametrize("outside", [False, True], ids=["listed-only", "outside"])
def test_a_decision_of_the_merge_writer_is_one_look_at_the_scope(*, outside: bool) -> None:
    """The answer that may lack the further account is followed by the complete one between two questions: a merge there
    is put back, never refused for good on halves of two answers; the next look decides."""
    scope = Moving(ORG_A, reach=lambda: (frozenset({OWN}), True))
    switches = Switches("local", frozenset(FEATURES) if outside else frozenset())
    access = outside_merge.access(scope, switches)
    scope.refresh_installed()
    merger = AppWriter(Tokens(), access=access, transport=httpx.MockTransport(lambda _request: httpx.Response(503)))
    with pytest.raises(WriterError, match="scope_unknown"):
        merger.merge(_pinned(ORG_A, GIFT), "squash")
    # reached now, but not listed: only the hub's acting outside the list admits it
    assert access(ORG_A, GIFT) is outside


# --- scenario 4: a workgroup restriction and a user without the right ------------------------------------------------


def test_a_workgroup_restriction_and_a_user_without_the_right_are_refused(owner: psycopg.Connection[Any]) -> None:
    """The hub's merge path also needs the person's grant in the request's workgroup (ADR-1660 section 1): a grant of
    one workgroup covers no request of another, and a person without a grant is covered by none. The grant table checks
    only the form `owner/name` (migration `20261219110644_merge_repo_scope`; the organization's scope decides access),
    so the name is invented like every other here; no GitHub is involved."""
    person, other, wg, elsewhere = (UUID(str(uuid7())) for _ in range(4))
    repo = "synthetic-org/alpha"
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


def test_the_reader_s_token_is_exactly_the_one_app_s_reads() -> None:
    """The hub's read client asks for exactly the reads of the one App's `pulls.read` (`dfx_app.json`), never the
    installation's own permissions, so a `writer=yes` installation lends the reader no token that can write."""
    from agent_hub.dfx_app import identity  # noqa: PLC0415

    assert dict(READ_PERMISSIONS) == dict(identity.load().operations["pulls.read"].permissions)
    assert "write" not in READ_PERMISSIONS.values()
    client = github_access.client_for(installation.config(github_api_url=API, github_writer=True))
    assert client is not None
    assert client._permissions == dict(READ_PERMISSIONS)


def test_the_linked_pull_requests_are_read_in_every_repository_the_installation_reaches(pool: Any) -> None:
    """ADR-1316 D-2 (`linked_client_for`): the same installation and token of exactly the reads, bound to what the
    installation reaches (`Scope.reaches`) instead of what the organization lists; none without an installation."""
    context = _context(pool, FixedClock(), "prd")
    client = github_access.linked_client_for(context.config)
    scope = github_access.scope_of(context)
    assert client is not None
    assert scope is not None
    assert (scope.installed, scope.known) == (frozenset(), False)
    scope.set_installed(frozenset({"Synthetic-Org/Beta"}))
    assert scope.installed == frozenset({"synthetic-org/beta"})
    assert (scope.reaches("synthetic-org/BETA"), scope.covers("synthetic-org/beta")) == (True, False)
    assert not scope.reaches("synthetic-other/gamma")
    assert client._permissions == dict(READ_PERMISSIONS)
    assert client._scope is not None
    assert client._scope("synthetic-org/beta")
    assert github_access.linked_client_for(_context(pool, FixedClock(), "prd", org=None).config) is None


def test_the_covered_repositories_are_read_with_the_reads_alone_wherever_the_installation_reaches(pool: Any) -> None:
    """ADR-4518 (`covered_client_for`): the same installation and token of exactly the reads as the linked pull
    requests, bound to what the installation reaches; what the organization lists stays as it is."""
    context = _context(pool, FixedClock(), "prd")
    client, scope = github_access.covered_client_for(context.config), github_access.scope_of(context)
    assert client is not None
    assert scope is not None
    scope.set_installed(frozenset({"Synthetic-Org/Beta"}))
    assert client._permissions == dict(READ_PERMISSIONS)
    assert client._scope is not None
    assert (client._scope("synthetic-org/beta"), client._scope("synthetic-other/gamma")) == (True, False)
    assert not scope.covers("synthetic-org/beta")
    assert github_access.covered_client_for(_context(pool, FixedClock(), "prd", org=None).config) is None


@pytest.mark.parametrize("case", ["exact", *EXCHANGE_CASES])
def test_the_reader_reads_only_with_exactly_the_asked_token(case: str) -> None:
    """The reader App's client of a provisioned installation (`client_for`): GitHub's answer must be an installation
    token of exactly `READ_PERMISSIONS` with an expiry more than the margin away; otherwise it is refused
    `invalid_answer`, no read is sent and nothing is kept, so the next call exchanges again."""
    calls: list[tuple[str, Any]] = []

    def github(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            asked = json.loads(request.content)
            calls.append(("exchange", asked))
            return httpx.Response(201, json=_exchange(case, asked))
        calls.append(("read", request.url.path))
        return httpx.Response(200, json={"name": "main", "commit": {"sha": HEAD}})

    found = github_access.installation_of(installation.config(github_api_url=API, github_writer=True))
    assert found is not None
    client = GitHubApp(
        found.credentials,
        transport=httpx.MockTransport(github),
        clock=lambda: NOW_EPOCH,
        api_url=found.api_url,
        scope=lambda _repo: True,
        permissions=READ_PERMISSIONS,
    )

    async def read() -> RestAnswer:
        return await client.rest("/repos/synthetic-org/alpha/branches/main", keep=False)

    if case == "exact":
        assert asyncio.run(read()).data["commit"]["sha"] == HEAD
        assert calls == [
            ("exchange", {"permissions": dict(READ_PERMISSIONS)}),
            ("read", "/repos/synthetic-org/alpha/branches/main"),
        ]
        return
    for _ in range(2):
        with pytest.raises(GitHubAppError) as refused:
            asyncio.run(read())
        assert (refused.value.code, refused.value.message) == ("invalid_answer", TOKEN_NOT_AS_ASKED)
    assert [kind for kind, _ in calls] == ["exchange", "exchange"]  # no read sent, nothing kept
    assert client._token is None


def test_no_module_of_the_hub_builds_an_app_client_of_its_own() -> None:
    """Every GitHub path of the hub takes its client from `github_access.client_of` (ADR-1778): no other module
    constructs `GitHubApp`."""
    root = Path(github_access.__file__).parent
    allowed = {root / "github_access.py"}
    found = []
    for path in sorted(root.rglob("*.py")):
        if path in allowed:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) == "GitHubApp":
                found.append(str(path.relative_to(root)))
    assert found == []


# --- ADR-1191: the scope's one statement ---------------------------------------------------------------------------


def test_the_scope_is_one_keyed_statement(writer: psycopg.Connection[Any]) -> None:
    """The scope is read at the start of a job's pass, never in a request; its one statement goes by an index, with
    300 repositories of the organization beside 300 of another one. Its time is printed and judged by no test
    (ADR-3753)."""
    for org, prefix in ((ORG_A, "synthetic-org"), (ORG_B, "synthetic-other")):
        with writer.transaction():
            for index in range(300):
                writer.execute(
                    "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, now())",
                    (uuid7(), org, f"{prefix}/repo-{index:03d}"),
                )
    scope = github_access.Scope(ORG_A)
    reached = {f"{prefix}/repo-{index:03d}" for prefix in ("synthetic-org", "synthetic-other") for index in range(300)}
    scope.set_installed(frozenset(reached))
    worst = 0.0
    for _ in range(20):
        started = time.perf_counter()
        with writer.transaction():
            found = scope.refresh(writer)
        worst = max(worst, time.perf_counter() - started)
        assert len(found) == 300
    measured("github_access.scope", worst, "the slowest of 20 refreshes")  # the row `WORK github_access.scope`
    plan = writer.execute("EXPLAIN " + github_access.AUTHORIZED, (ORG_A,)).fetchall()
    assert any("core_repo" in str(row[0]) and "Index" in str(row[0]) for row in plan), plan
    assert scope.permits(ORG_A, "Synthetic-Org/Repo-007")
    assert not scope.permits(ORG_B, "synthetic-org/repo-007")
    assert not scope.permits(ORG_A, "synthetic-other/repo-007")


def test_a_listed_repository_leaves_the_scope_when_the_organization_unlists_it(writer: psycopg.Connection[Any]) -> None:
    clock = FixedClock()
    _list(writer, ORG_A, (ALPHA, BETA), clock)
    scope = github_access.Scope(ORG_A)
    scope.set_installed(INSTALLED)
    with writer.transaction():
        assert scope.refresh(writer) == frozenset({"synthetic-org/alpha", "synthetic-org/beta"})
    with writer.transaction():
        sync.write_list(writer, ORG_A, (ALPHA,), {}, clock())
    with writer.transaction():
        assert scope.refresh(writer) == frozenset({"synthetic-org/alpha"})
    assert not scope.permits(ORG_A, "synthetic-org/beta")


# --- central builds: the rule's own organization --------------------------------------------------------------------


class HeadApp:
    """The central builds' App client: the head of a branch for every path it is asked."""

    def __init__(self) -> None:
        self.paths: list[str] = []
        self.guard = RateGuard()
        self.guard.observe(4999, 1797440400.0, now=1797440000.0, limit=5000)

    def guard_on(self, _repo: str) -> RateGuard:
        return self.guard

    async def rest(self, path: str) -> RestAnswer:
        self.paths.append(path)
        return RestAnswer(data={"commit": {"sha": HEAD}})


def _rule(rule_id: str, repo: str, task: str) -> centralstore.RuleView:
    rule = {"repo": repo, "branch": "main", "task": task}
    return centralstore.RuleView({"id": rule_id, "version": 1, "label": rule_id, "removed": False, "rule": rule})


def test_a_build_rule_is_read_only_for_its_own_organization(writer: psycopg.Connection[Any]) -> None:
    """A rule whose task belongs to another organization, or to no task the hub holds, reads exactly what a repository
    outside the scope reads - `not_found` (404) with the same quota - and nothing is sent for it (ADR-1778)."""
    _list(writer, ORG_A, (ALPHA,), FixedClock())
    scope = github_access.Scope(ORG_A)
    scope.set_installed(INSTALLED)
    with writer.transaction():
        scope.refresh(writer)
    app = HeadApp()
    heads = centraljobs.Heads(app, scope)  # type: ignore[arg-type]
    task_a, task_b = str(uuid7()), str(uuid7())
    rules = [
        _rule("a-alpha", "synthetic-org/alpha", task_a),
        _rule("b-alpha", "synthetic-org/alpha", task_b),  # B's rule on A's repository
        _rule("b-nowhere", "synthetic-org/nowhere", task_b),
        _rule("a-beta", "synthetic-org/beta", task_a),  # A's rule outside A's scope
        _rule("x-alpha", "synthetic-org/alpha", str(uuid7())),  # a task the hub does not hold
    ]
    connection = SimpleNamespace(
        execute=lambda _sql, _params: SimpleNamespace(fetchall=lambda: [(task_a, ORG_A), (task_b, ORG_B)])
    )
    orgs = centraljobs.task_orgs(connection, rules)
    assert orgs == {"a-alpha": ORG_A, "b-alpha": ORG_B, "b-nowhere": ORG_B, "a-beta": ORG_A}
    read = heads.read(rules, orgs)
    assert read["a-alpha"] == centralstore.Read(HEAD)
    refused = {rule_id: read[rule_id] for rule_id in ("b-alpha", "b-nowhere", "a-beta", "x-alpha")}
    assert len(set(refused.values())) == 1
    assert next(iter(refused.values())).code == "not_found"
    assert next(iter(refused.values())).status == 404
    assert app.paths == ["/repos/synthetic-org/alpha/branches/main"]
    heads.loop.close()
