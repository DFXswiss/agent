"""U-HUB-prflow dispatch (step 1.2 of the activation of docs/platform/pull-request-records.md;
`agent_hub.prflow.dispatch`): the hub carries out the start of the light checks itself while the review records decide.

The writer (`Dispatcher`) is tested against a fake provider and a fake coordination: only the provider's organization
and the repositories of its scope, through the role `coordinator` and its operation `actions.dispatch`, only the
dispatch of the light workflows (with `base` where the workflow takes it), refusals recorded by their codes. The job's
pass against a real PostgreSQL with a fake dispatcher and a fake assessor: only the marked starts in the mode `live`,
each at most once (also beside `prflow.live`), held without a record while the hub cannot write, revalidated as
`prflow.live` revalidates; nothing at all while a switch is off, and `live.WRITER` - and with it Ready
(`readying.writes_for`) - untouched."""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import features
from agent_hub.crypto.ids import uuid7
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.operations import readying
from agent_hub.prflow import dispatch, jobs, live, store
from agent_hub.prflow.dispatch import Dispatcher
from agent_hub.prflow.live import OrgWriters, Write, WriteRefused
from agent_hub.prflow.plan import CI_WAIT_SECONDS
from tests.platform.hub.conftest import FixedClock
from tests.platform.hub.prflow.test_live import (
    ALLOWING,
    HEAD,
    ORG,
    REPO,
    Assessing,
    Pool,
    Recording,
    _claims,
    _reopened,
    _runs,
    _seed,
    _trusted,
)

APP = "DFXswiss/app"
AGENT = "DFXswiss/agent"
BACKEND = "DFXswiss/backend"
BACKEND_LIGHT = [
    ".github/workflows/api-pr.yaml",
    ".github/workflows/api-migration-check.yaml",
    ".github/workflows/db-change-notice.yaml",
]
"""The `lifecycle.light_workflows` of DFXswiss/backend's trusted `.github/pr-guard.json` (develop 9b63591f): the
workflows `ci_dispatch` sent for #7172 at 07:48:04 UTC on 2026-12-24, whose runs no runner takes."""


@pytest.fixture(autouse=True)
def _fresh_position(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts with the oldest pending start (`dispatch.RESUME`), as the hub's first pass does."""
    monkeypatch.setattr(dispatch, "RESUME", [None])


class Client:
    """The provider's scoped client of one repository: keeps every request, answers `answers` by path (a status, or an
    error the provider raises)."""

    def __init__(self, calls: list[tuple[str, str, Any]], answers: dict[str, Any]) -> None:
        self.calls = calls
        self.answers = answers

    def request(self, method: str, path: str, *, json: Any = None) -> Any:
        self.calls.append((method, path, json))
        found = self.answers.get(path, 204)
        if isinstance(found, Exception):
            raise found
        return SimpleNamespace(status=found, data=None)


class Provider:
    """The shared provider of DFX Agent's App: its role and operation clients, each recorded."""

    def __init__(self, answers: dict[str, Any] | None = None, refuse: DfxAppError | None = None) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.clients: list[tuple[str, str, str, str]] = []
        self.answers = answers or {}
        self.refuse = refuse
        self.pausing = False

    def paused(self) -> bool:
        return self.pausing

    def role(self, role: str) -> Any:
        def client(operation: str, repo: str, *, tenant: str) -> Client:
            self.clients.append((role, operation, repo, tenant))
            if self.refuse is not None:
                raise self.refuse
            return Client(self.calls, self.answers)

        return SimpleNamespace(client=client)


UNDECIDED = "invented-org/not-answered-yet"
"""A repository of an account GitHub did not answer for yet (`Scope.decides`)."""


class Coordinating:
    """Whether and for whom the hub writes (`coordinator.writes.Coordination`): the provider is ready, acts for `org`,
    and the scope is known and names `repos`."""

    def __init__(self, *, ready: bool = True, org: UUID = ORG, known: bool = True, repos: tuple[str, ...] = ()) -> None:
        self.ready, self.org, self.scope_known = ready, org, known
        self.repos = {repo.lower() for repo in (REPO, APP, AGENT, *repos)}

    def available(self) -> bool:
        return self.ready

    def organizations(self) -> frozenset[str]:
        return frozenset({str(self.org).lower()}) if self.ready else frozenset()

    def known(self) -> bool:
        return self.scope_known

    def decides(self, repo: str) -> bool:
        return self.scope_known and repo != UNDECIDED

    def permission(self, org: str, repo: str) -> bool | None:
        if not self.decides(repo):
            return None
        return org == str(self.org).lower() and repo.lower() in self.repos


def _write(kind: str = "ci_dispatch", repo: str = REPO, org: UUID | None = ORG) -> Write:
    return Write(repo, 7, "feature", HEAD, kind, {"records": "true"}, org=org, base="develop")


def _dispatcher(provider: Provider | None, coordination: Coordinating | None = None) -> Dispatcher:
    light = {REPO: ("pr-check.yml", "static.yml"), APP: ("pr.yml",), AGENT: ("platform-pr-check.yml",)}
    source: Any = lambda: provider  # noqa: E731 - the fake stands for the shared provider (`shared.current`)
    return Dispatcher(coordination or Coordinating(), source, {name.lower(): files for name, files in light.items()})


def _path(repo: str, name: str) -> str:
    return f"/repos/{repo}/actions/workflows/{name}/dispatches"


@pytest.mark.parametrize("kind", ["ci_dispatch", "ci_recover"])
def test_a_start_goes_through_the_coordinator_role_for_the_provider_s_organization(kind: str) -> None:
    provider = Provider()
    _dispatcher(provider).write(_write(kind))
    assert provider.clients == [("coordinator", "actions.dispatch", REPO, str(ORG))]
    body = {"ref": "feature", "inputs": {"head": HEAD, "pr": "7"}}
    assert provider.calls == [("POST", _path(REPO, "pr-check.yml"), body), ("POST", _path(REPO, "static.yml"), body)]


def test_a_workflow_that_takes_the_base_gets_it() -> None:
    """DFXswiss/app's `pr.yml` takes the base as its gate passes it (`light.WITH_BASE`), else it runs its whole suite;
    the same holds for `prflow.live`, which shares the writer."""
    provider = Provider()
    _dispatcher(provider).write(_write(repo=APP))
    assert provider.calls == [
        ("POST", _path(APP, "pr.yml"), {"ref": "feature", "inputs": {"head": HEAD, "pr": "7", "base": "develop"}})
    ]
    assert live._inputs(_write(repo=APP), "pr.yml")["inputs"]["base"] == "develop"
    assert "base" not in live._inputs(_write(repo=AGENT), "platform-pr-check.yml")["inputs"]


def test_a_repository_the_light_list_does_not_name_gets_the_workflows_of_its_trusted_file() -> None:
    """Point 4 of the order of #2441: the CI controller starts nothing while the records decide, so the hub dispatches
    the `lifecycle.light_workflows` of a repository's trusted `.github/pr-guard.json` (kept with the head's facts,
    `dispatch.trusted_of`) where `light.LIGHT` does not name the repository, with the inputs `head` and `pr`; where it
    names it, its list wins."""
    other = "invented-org/listed-in-its-file"
    provider = Provider()
    dispatcher = _dispatcher(provider, Coordinating(repos=(other,)))
    dispatcher.bound(("ci.yml", "notice.yaml")).write(_write(repo=other))
    body = {"ref": "feature", "inputs": {"head": HEAD, "pr": "7"}}
    assert provider.calls == [("POST", _path(other, "ci.yml"), body), ("POST", _path(other, "notice.yaml"), body)]
    provider.calls.clear()
    dispatcher.write(_write(repo=APP), ("other.yml",))
    assert [path for _, path, _ in provider.calls] == [_path(APP, "pr.yml")]
    with pytest.raises(WriteRefused, match=r"^no_light_workflows$"):
        dispatcher.bound(()).write(_write(repo=other))


@pytest.mark.parametrize(
    ("kept", "names"),
    [
        ([".github/workflows/wallet-api-ci.yml"], ("wallet-api-ci.yml",)),
        ([".github/workflows/api-pr.yaml", ".github/workflows/notice.yaml"], ("api-pr.yaml", "notice.yaml")),
        (None, ()),
        ("x", ()),
        ([], ()),
        ([".github/workflows/a.yml", "elsewhere/b.yml"], ()),  # one out of form: none, so nothing half is started
        ([".github/workflows/../x.yml"], ()),
        ([7], ()),
    ],
)
def test_the_kept_light_workflows_are_read_strictly(kept: Any, names: tuple[str, ...]) -> None:
    assert dispatch.names_of(kept) == names


def test_the_hub_holds_what_it_cannot_write_now() -> None:
    assert _dispatcher(Provider()).held(ORG) is None
    assert _dispatcher(Provider(), Coordinating(ready=False)).held(ORG) == "no_provider"
    assert _dispatcher(Provider()).held(UUID(int=7)) == "other_org"
    assert _dispatcher(Provider(), Coordinating(known=False)).held(ORG) == "scope_unknown"
    assert [_dispatcher(Provider()).decides(repo) for repo in (REPO, UNDECIDED)] == [True, False]
    limited = Provider()
    limited.pausing = True  # a rate limit: the start waits instead of being spent on it
    assert _dispatcher(limited).held(ORG) == "throttled"


def test_the_dispatcher_answers_its_availability_and_the_light_list() -> None:
    """The writer `live._one` is given (`Dispatcher.bound`) answers the coordination's availability, and the light list
    names a repository in any case."""
    dispatcher = _dispatcher(Provider())
    assert dispatcher.available()
    assert dispatcher.bound(()).available()
    assert not _dispatcher(Provider(), Coordinating(ready=False)).bound(("ci.yml",)).available()
    assert dispatcher.lists(APP.upper())
    assert not dispatcher.lists("invented-org/no-light")


@pytest.mark.parametrize(
    ("write", "provider", "code"),
    [
        (_write("ci_rerun"), Provider(), "unknown_kind"),  # every other write stays behind `hub_pr_live`
        (_write("status"), Provider(), "unknown_kind"),
        (_write(repo="invented-org/outside"), Provider(), "not_found"),  # outside the organization's scope
        (_write(org=UUID(int=7)), Provider(), "not_found"),
        (_write(org=None), Provider(), "not_found"),
        (_write(), None, "not_configured"),
        (_write(), Provider(refuse=DfxAppError("cross_tenant")), "cross_tenant"),
        (_write("ci_recover", repo=AGENT), Provider(), "manual_retry"),  # its retries are a person's
        (_write(repo="invented-org/no-light"), Provider(), "no_light_workflows"),
        (_write(repo=BACKEND), Provider(), "platform_ci"),  # the platform runs its light checks: no workflow
        (_write("ci_recover", repo=BACKEND.upper()), Provider(), "platform_ci"),
    ],
)
def test_a_start_the_hub_may_not_send_is_refused_before_any_request(
    write: Write, provider: Provider | None, code: str
) -> None:
    dispatcher = _dispatcher(provider, Coordinating(repos=("invented-org/no-light", BACKEND)))
    with pytest.raises(WriteRefused, match=f"^{code}$"):
        dispatcher.write(write)
    assert provider is None or provider.calls == []


@pytest.mark.parametrize("kind", ["ci_recover", "ci_rerun"])
def test_where_retries_are_a_person_s_only_the_recovery_of_the_hub_s_own_base_merge_is_sent(kind: str) -> None:
    provider = Provider()
    write = dataclasses.replace(_write(kind, repo=AGENT), detail={"records": "true", "base_merge": "true"})
    if kind == "ci_recover":
        _dispatcher(provider).write(write)
        assert [path for _, path, _ in provider.calls] == [_path(AGENT, "platform-pr-check.yml")]
    else:
        with pytest.raises(WriteRefused, match=r"^manual_retry$"):
            live.GitHubWriter(Dispatcher._call(Client(provider.calls, {})), {}).write(write)
        assert provider.calls == []


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (422, "github_422"),
        (DfxAppError("rate_limited", 429), "github_429"),  # GitHub's answer, as every other one
        (DfxAppError("rate_limited", 403), "github_403"),
        (DfxAppError("timeout"), "timeout"),  # perhaps sent: recorded, never sent again
        (DfxAppError("throttled"), "throttled"),
    ],
)
def test_a_refusal_of_github_or_the_provider_is_recorded_by_its_code(answer: Any, code: str) -> None:
    provider = Provider({_path(REPO, "pr-check.yml"): answer})
    with pytest.raises(WriteRefused, match=f"^{code}$"):
        _dispatcher(provider).write(_write())


@pytest.mark.parametrize(
    ("provider", "unsent"),
    [
        (None, True),  # gone since the hold was read
        (Provider(refuse=DfxAppError("timeout")), True),  # no token, so no request
        (Provider(refuse=DfxAppError("cross_tenant")), False),  # it stays
        (Provider({_path(AGENT, "platform-pr-check.yml"): DfxAppError("throttled", unsent=True)}), True),
        (Provider({_path(AGENT, "platform-pr-check.yml"): DfxAppError("timeout")}), False),  # perhaps sent
        (Provider({_path(AGENT, "platform-pr-check.yml"): 422}), False),
    ],
)
def test_a_start_that_never_left_the_hub_is_refused_as_unsent(provider: Provider | None, *, unsent: bool) -> None:
    """The provider's `unsent` reaches the outcome, so the planner may record the start again."""
    with pytest.raises(WriteRefused) as raised:
        _dispatcher(provider).write(_write(repo=AGENT))
    assert raised.value.unsent is unsent


def test_the_call_sends_nothing_but_a_dispatch() -> None:
    provider = Provider()
    call = Dispatcher._call(Client(provider.calls, {}))
    for method, path in (("GET", _path(REPO, "x.yml")), ("POST", f"/repos/{REPO}/actions/runs/1/rerun")):
        with pytest.raises(WriteRefused, match="not_dispatch"):
            call(method, path, None)
    assert provider.calls == []
    assert call("POST", _path(REPO, "x.yml"), {"ref": "feature"}) == (204, None)


def test_the_shipped_dispatcher_writes_through_the_shared_provider() -> None:
    shipped = dispatch.DISPATCHER[0]
    assert isinstance(shipped, Dispatcher)
    assert (dispatch.ROLE, dispatch.OPERATION) == ("coordinator", "actions.dispatch")


# -- the job's pass ---------------------------------------------------------------------------------------------------


class Dispatching(Recording):
    """A fake dispatcher: keeps every write, holds every intent with `holding` while it is set."""

    def __init__(self, holding: str | None = None, listed: frozenset[str] | None = None) -> None:
        super().__init__()
        self.holding = holding
        self.listed = listed
        self.trusted: list[tuple[str, ...]] = []
        self.undecided: frozenset[str] = frozenset()

    def held(self, _org: UUID) -> str | None:
        return self.holding

    def decides(self, repo: str) -> bool:
        return repo not in self.undecided

    def lists(self, repo: str) -> bool:
        """`light.LIGHT` names the repository: every one unless `listed` says otherwise."""
        return self.listed is None or repo.lower() in self.listed

    def bound(self, trusted: tuple[str, ...]) -> Dispatching:
        self.trusted.append(tuple(trusted))
        return self


def _start(
    owner: psycopg.Connection[Any],
    repo: UUID,
    at: datetime,
    *,
    kind: str = "ci_dispatch",
    mode: str = "live",
    marked: bool = True,
    cycle: str = "0",
) -> str:
    """A start of the light checks as the planner records it (`plan.hub_starts`), or another intent."""
    key = UUID(str(uuid7())).hex * 2
    detail = {"cycle": cycle, **({"records": "true"} if marked else {})}
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
        " recorded_at) VALUES (%s, %s, %s, 7, %s, %s, %s, %s, %s, %s)",
        (uuid7(), ORG, repo, HEAD, kind, key, mode, json.dumps(detail), at),
    )
    return key


def test_a_pass_carries_out_only_the_marked_live_starts_each_once(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    start = _start(owner, repo, clock())
    recover = _start(owner, repo, clock(), kind="ci_recover")
    unmarked = _start(owner, repo, clock() - timedelta(seconds=live.GATE_SECONDS), marked=False)
    shadow = _start(owner, repo, clock(), mode="shadow", marked=False)
    old = _start(owner, repo, clock() - live.LIVE_WINDOW - timedelta(minutes=1))
    status = _start(owner, repo, clock(), kind="status")  # no planner marks another kind; never written here
    dispatcher = Dispatching()
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"done": 2, "ignored": 1}
    assert sorted(write.kind for write in dispatcher.writes) == ["ci_dispatch", "ci_recover"]
    assert _runs(owner) == {start: "done", recover: "done"}
    assert _claims(owner) == {start, recover}
    assert {unmarked, shadow, old, status}.isdisjoint(_runs(owner))
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"ignored": 1}
    assert len(dispatcher.writes) == 2
    _trusted(owner, repo, "pr-check.yml")
    # `prflow.live` with a writer of the organization leaves every marked row out: it writes only the unmarked start
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), OrgWriters({ORG: writer}), Assessing()) == {"done": 1}
    assert [write.kind for write in writer.writes] == ["ci_dispatch"]  # never a marked row, claimed or not
    assert _runs(owner) == {start: "done", recover: "done", unmarked: "done"}


QUOTA = DfxAppError("rate_limited", 403)


@pytest.mark.parametrize(
    ("first", "second", "outcome"),
    [
        (QUOTA, 204, "refused:limited_github_403"),
        (DfxAppError("rate_limited", 429), 204, "refused:limited_github_429"),
        (204, QUOTA, "refused:github_403"),  # one workflow started: never the whole start again
        (403, 403, "refused:github_403"),  # a missing permission
        (DfxAppError("timeout"), QUOTA, "refused:timeout"),  # one may have started
    ],
)
def test_the_kept_outcome_tells_the_rate_limit_from_a_missing_permission(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, *, first: Any, second: Any, outcome: str
) -> None:
    key = _start(owner, _seed(owner), clock())
    provider = Provider({_path(REPO, "pr-check.yml"): first, _path(REPO, "static.yml"): second})
    assert dispatch.run_pass(hub_pool, clock(), _dispatcher(provider), Assessing()) == {outcome: 1}
    assert _runs(owner) == {key: outcome}


def test_prflow_live_running_first_leaves_the_marked_starts_to_this_job(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Review 2 of #2441, finding 1: with `hub_pr_live` and a writer of the organization, `prflow.live` passing first
    claims none of the marked starts - its own writer would send them without the trusted workflows or refuse them -
    and this job then carries them out through the role `coordinator`."""
    repo = _seed(owner)
    start = _start(owner, repo, clock())
    recover = _start(owner, repo, clock(), kind="ci_recover")
    unmarked = _start(owner, repo, clock() - timedelta(seconds=live.GATE_SECONDS), marked=False)
    _trusted(owner, repo, "pr-check.yml")
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), OrgWriters({ORG: writer}), Assessing()) == {"done": 1}
    assert _runs(owner) == {unmarked: "done"}
    dispatcher = Dispatching()
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"done": 2}
    assert _runs(owner) == {unmarked: "done", start: "done", recover: "done"}


def test_a_start_without_any_light_workflows_is_held_not_spent(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Review 2 of #2441, hint 4: a repository that `light.LIGHT` does not name and whose kept facts name no
    `light_workflows` yet (none built, or built before this change) is held without a record,
    so the start is not spent on `refused:no_light_workflows`; once the facts name them it is carried out."""
    repo = _seed(owner, name="invented-org/listed-in-its-file")
    started = _start(owner, repo, clock())
    dispatcher = Dispatching(listed=frozenset())
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"held:no_light_workflows": 1}
    assert (_claims(owner), _runs(owner), dispatcher.writes) == (set(), {}, [])
    _kept(owner, repo, HEAD, [".github/workflows/ci.yml"])
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"done": 1}
    assert (_runs(owner), dispatcher.trusted) == ({started: "done"}, [("ci.yml",)])


def test_a_start_of_a_repository_whose_light_checks_the_platform_runs_sends_no_workflow(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """#7172 of DFXswiss/backend: the hub's `ci_dispatch` sent the three light workflows of its trusted file, whose runs
    no runner takes, while the CI controller started `agent/format`, `agent/checks` and `agent/ci` on the record. A
    start recorded for such a repository (`light.PLATFORM`) is held without a claim, a record or a write, also with its
    trusted list kept, and is never carried out."""
    repo = _seed(owner, name=BACKEND.lower())
    _kept(owner, repo, HEAD, BACKEND_LIGHT)
    _start(owner, repo, clock())
    _start(owner, repo, clock(), kind="ci_recover")
    dispatcher = Dispatching()
    for _ in range(2):
        assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"held:platform_ci": 2}
    assert (_claims(owner), _runs(owner), dispatcher.writes, dispatcher.trusted) == (set(), {}, [], [])


def test_a_held_start_gets_no_record_and_is_tried_again(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Limit 3 of the order of #2441: without the provider, for another organization or before the scope is known the
    start is held - counted and logged, no claim - and every pass tries it again; once the hub can write, it is
    carried out. After `store.LIVE_WINDOW` the planner records it again (`test_facts`)."""
    repo = _seed(owner)
    start = _start(owner, repo, clock())
    dispatcher = Dispatching("scope_unknown")
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"held:scope_unknown": 1}
    assert (_claims(owner), _runs(owner), dispatcher.writes) == (set(), {}, [])
    dispatcher.holding = None
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"done": 1}
    assert _runs(owner) == {start: "done"}


def test_a_start_for_an_account_github_did_not_answer_for_is_held(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """ADR-2842: the scope is known but does not decide on the start's repository, while one of another account runs;
    before, the start was spent on `refused:not_found`."""
    waiting = _start(owner, _seed(owner, name=UNDECIDED), clock())
    start = _start(owner, _seed(owner), clock())
    dispatcher = Dispatching()
    dispatcher.undecided = frozenset({UNDECIDED})
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"held:scope_unknown": 1, "done": 1}
    assert (_claims(owner), _runs(owner)) == ({start}, {start: "done"})
    dispatcher.undecided = frozenset()
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"done": 1}
    assert _runs(owner) == {start: "done", waiting: "done"}


def _kept(owner: psycopg.Connection[Any], repo: UUID, head: str, light: Any) -> None:
    """The facts of the pull request 7 at `head` as the reader keeps them, with the trusted `light_workflows`."""
    lifecycle = {"enabled": True, "required_workflows": [], **({} if light is None else {"light_workflows": light})}
    facts = {"fork": False, "merge_policy": {"config": {"lifecycle": lifecycle}, "release_gate": None}}
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, 7, %s, %s, 'develop', %s, true, now(), now())"
        " ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts",
        (repo, ORG, head, json.dumps(facts)),
    )


def test_a_start_takes_the_light_workflows_kept_with_the_facts_of_its_pull_request(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Also with the facts of an earlier head: the trusted file is the default branch's, not the head's."""
    repo = _seed(owner)
    row = (ORG, repo, 7, HEAD)
    assert dispatch.trusted_of(hub_pool, row) == (REPO, ())  # no facts yet
    _kept(owner, repo, HEAD, [".github/workflows/ci.yml", ".github/workflows/notice.yaml"])
    assert dispatch.trusted_of(hub_pool, row) == (REPO, ("ci.yml", "notice.yaml"))
    _kept(owner, repo, HEAD, None)  # a trusted file without the key
    assert dispatch.trusted_of(hub_pool, row) == (REPO, ())
    _kept(owner, repo, "b" * 40, [".github/workflows/ci.yml"])  # the facts of the head before
    assert dispatch.trusted_of(hub_pool, row) == (REPO, ("ci.yml",))
    _kept(owner, repo, HEAD, [".github/workflows/ci.yml"])
    _start(owner, repo, clock())
    dispatcher = Dispatching()
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"done": 1}
    assert dispatcher.trusted == [("ci.yml",)]


def test_an_intent_whose_repository_is_gone_has_no_trusted_workflows(hub_pool: Pool) -> None:
    assert dispatch.trusted_of(hub_pool, (ORG, UUID(int=1), 7, HEAD)) == ("", ())


def test_a_pass_ends_after_its_limit_of_outcomes_or_of_pages(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`run_pass` reads pages of `LIMIT` after the last one it read: a page that brought `LIMIT` outcomes ends the
    pass and leaves the rest to the next one, held starts are no outcome and let it read on, at most `PAGES` pages."""
    repo = _seed(owner)
    starts = [_start(owner, repo, clock() - timedelta(seconds=10 - n)) for n in range(3)]
    monkeypatch.setattr(dispatch, "LIMIT", 2)
    dispatcher = Dispatching()
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"done": 2}
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"done": 1}
    assert set(_runs(owner)) == set(starts)
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {}  # nothing pending
    for n in range(3):
        _start(owner, repo, clock() - timedelta(seconds=5 - n))
    monkeypatch.setattr(dispatch, "LIMIT", 1)
    monkeypatch.setattr(dispatch, "PAGES", 2)
    assert dispatch.run_pass(hub_pool, clock(), Dispatching("no_provider"), Assessing()) == {"held:no_provider": 2}


class FailingHold(Dispatching):
    """A dispatcher whose read of the hold fails for the first `failures` starts it is asked about."""

    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures

    def held(self, _org: UUID) -> str | None:
        if self.failures:
            self.failures -= 1
            raise RuntimeError("the hold could not be read")
        return None


def _position() -> object:
    """Where the next pass goes on (`dispatch.RESUME`), read anew after each pass."""
    return dispatch.RESUME[0]


def _failing_trusted(monkeypatch: pytest.MonkeyPatch, keys: set[str]) -> None:
    """`dispatch.trusted_of` fails for the starts of `keys` and reads the others."""
    reading = dispatch.trusted_of

    def trusted_of(pool: Any, row: Any) -> tuple[str, tuple[str, ...]]:
        if row[5] in keys:
            raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")
        return reading(pool, row)

    monkeypatch.setattr(dispatch, "trusted_of", trusted_of)


@pytest.mark.parametrize("read", ["held", "trusted_of"])
def test_a_failed_read_of_one_start_never_ends_the_pass(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    *,
    caplog: pytest.LogCaptureFixture,
    read: str,
) -> None:
    """The order of #2461: a start whose hold or trusted workflows cannot be read is that start's `read_failed`, logged
    with its reason, without a record, and the pass goes on with the next start in the same pass; with `LIMIT` 1 it
    is no outcome that ends the pass. A later pass carries the failed start out once its read works."""
    repo = _seed(owner)
    failing = _start(owner, repo, clock() - timedelta(seconds=2))  # the oldest, read first
    good = _start(owner, repo, clock() - timedelta(seconds=1))
    reading = dispatch.trusted_of
    monkeypatch.setattr(dispatch, "LIMIT", 1)
    if read == "held":
        dispatcher: Dispatching = FailingHold(1)
    else:
        dispatcher = Dispatching()
        _failing_trusted(monkeypatch, {failing})
    with caplog.at_level("ERROR", logger="agent_hub.prflow"):
        assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"read_failed": 1, "done": 1}
    assert f"key={failing}" in caplog.text
    assert "the read before the claim failed" in caplog.text
    assert ("could not be read" if read == "held" else "statement timeout") in caplog.text
    assert _runs(owner) == {good: "done"}
    assert failing not in _claims(owner)
    monkeypatch.setattr(dispatch, "trusted_of", reading)  # the read works again
    # the pass stopped after its one outcome: the next goes on after `good` and reads to the end, then the oldest again
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {}
    assert _position() is None
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"done": 1}
    assert _runs(owner) == {good: "done", failing: "done"}


def test_held_or_failing_oldest_starts_never_hide_newer_ones(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order of #2461: starts held or failing at the front fill every page of a pass (`PAGES` 2 of `LIMIT` 2
    here); the next pass goes on after them (`RESUME`) and reaches the newer start, and a pass that read to the end
    lets the next one start with the oldest again."""
    repo = _seed(owner)
    unlisted = _seed(owner, name="invented-org/no-light-yet")
    held = [_start(owner, unlisted, clock() - timedelta(seconds=20 - n)) for n in range(2)]
    failing = [_start(owner, repo, clock() - timedelta(seconds=10 - n)) for n in range(2)]
    newer = _start(owner, repo, clock())
    _failing_trusted(monkeypatch, set(failing))
    monkeypatch.setattr(dispatch, "LIMIT", 2)
    monkeypatch.setattr(dispatch, "PAGES", 2)
    dispatcher = Dispatching(listed=frozenset({REPO.lower()}))
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {
        "held:no_light_workflows": 2,
        "read_failed": 2,
    }
    assert _position() is not None
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"done": 1}
    assert _position() is None
    assert _runs(owner) == {newer: "done"}
    assert set(held + failing).isdisjoint(_claims(owner))
    # the next pass starts with the oldest again: the held and failing starts are tried again
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {
        "held:no_light_workflows": 2,
        "read_failed": 2,
    }


def test_an_error_after_the_claim_still_counts_towards_the_limit(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2461, hint 1: a failure inside `live._one` may follow a committed claim, so the start may have been
    sent; it stays `error` and counts towards `LIMIT`, so such failures never let a pass send more than `LIMIT`."""
    repo = _seed(owner)
    for n in range(2):
        _start(owner, repo, clock() - timedelta(seconds=2 - n))
    monkeypatch.setattr(dispatch, "LIMIT", 1)
    monkeypatch.setattr(live, "_one", lambda *_args, **_kwargs: "error")
    assert dispatch.run_pass(hub_pool, clock(), Dispatching(), Assessing()) == {"error": 1}


def test_a_pass_that_stops_after_its_outcomes_goes_on_after_them_next_time(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass ended by `LIMIT` outcomes leaves its position, so the next pass does not read the held starts before it
    again first; reaching the end resets it."""
    repo = _seed(owner)
    unlisted = _seed(owner, name="invented-org/no-light-yet")
    _start(owner, unlisted, clock() - timedelta(seconds=9))
    first = _start(owner, repo, clock() - timedelta(seconds=8))
    second = _start(owner, repo, clock() - timedelta(seconds=7))
    monkeypatch.setattr(dispatch, "LIMIT", 1)
    dispatcher = Dispatching(listed=frozenset({REPO.lower()}))
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"held:no_light_workflows": 1, "done": 1}
    assert _runs(owner) == {first: "done"}
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"done": 1}  # after `first`, not the held
    assert _runs(owner) == {first: "done", second: "done"}
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {}  # the end: the oldest again next time
    assert _position() is None


def test_a_start_in_the_last_minute_of_its_window_is_left_to_the_planner(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """The planner counts a start without a record as lost after `store.LIVE_WINDOW` and plans the next one."""
    repo = _seed(owner)
    edge = clock() - live.LIVE_WINDOW + live.MARGIN
    _start(owner, repo, edge)
    sent = _start(owner, repo, edge + timedelta(seconds=1))
    dispatcher = Dispatching()
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing(), clock=clock) == {"done": 1}
    assert (_runs(owner), _claims(owner)) == ({sent: "done"}, {sent})


def test_each_start_is_judged_and_recorded_at_its_own_time(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """The first start's call takes ten minutes: the second one's window ends meanwhile, so it is not sent and keeps no
    record; the third is claimed and recorded at its own times."""
    start = clock()
    repos = [_seed(owner, name=f"invented-org/slow-{n}") for n in range(3)]
    ages = (55, 50, 10)
    keys = [_start(owner, repo, start - timedelta(minutes=age)) for repo, age in zip(repos, ages, strict=True)]
    dispatcher = Dispatching()
    dispatcher.then = lambda: clock.advance(600)
    assert dispatch.run_pass(hub_pool, start, dispatcher, Assessing(), clock=clock) == {"done": 2}
    assert _runs(owner) == {keys[0]: "done", keys[2]: "done"}
    assert _claims(owner) == {keys[0], keys[2]}
    times = owner.execute(
        "SELECT outcome, ran_at FROM hub.core_pull_intent_run WHERE key = %s ORDER BY ran_at", (keys[2],)
    ).fetchall()
    assert times == [("claimed", start + timedelta(minutes=10)), ("done", start + timedelta(minutes=20))]


@pytest.mark.parametrize(("minutes", "sent"), [(8, True), (9, False)])
def test_a_start_whose_window_ends_while_it_is_checked_is_not_claimed(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, minutes: int, sent: bool
) -> None:
    """The start is 50 minutes old when the pass takes it, and the check before its claim takes `minutes`."""

    class Slow(Assessing):
        def assess(self, connection: Any, pull: Any) -> Any:
            clock.advance(minutes * 60)
            return super().assess(connection, pull)

    key = _start(owner, _seed(owner), clock() - timedelta(minutes=50))
    dispatcher = Dispatching()
    counted = dispatch.run_pass(hub_pool, clock(), dispatcher, Slow(), clock=clock)
    assert counted == ({"done": 1} if sent else {"deferred": 1})
    assert (_runs(owner), len(dispatcher.writes)) == (({key: "done"}, 1) if sent else ({}, 0))


def test_a_slow_check_before_the_claim_shortens_no_wait_of_the_planner(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """The check takes longer than `plan.CI_WAIT_SECONDS`: the wait for the runs still begins with the claim, so no
    recovery is planned at once."""
    began = clock()
    slow = timedelta(seconds=CI_WAIT_SECONDS + 60)

    class Slow(Assessing):
        def assess(self, connection: Any, pull: Any) -> Any:
            clock.advance(slow.total_seconds())
            return super().assess(connection, pull)

    repo = _seed(owner)
    _start(owner, repo, began)
    assert dispatch.run_pass(hub_pool, began, Dispatching(), Slow(), clock=clock) == {"done": 1}
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    assert store.read_done(owner, pull, clock(), records=True).dispatched_at == began + slow


def test_a_start_is_revalidated_as_prflow_live_revalidates_it(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    started = _start(owner, repo, clock())
    # the light checks run already: the start is stale, recorded and never written
    dispatcher = Dispatching()
    running = Assessing(dataclasses.replace(ALLOWING, light="pending"))
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, running) == {"stale": 1}
    assert (_runs(owner), dispatcher.writes) == ({started: "stale"}, [])
    # without an assessment of the head it waits for the next pass
    waiting = _start(owner, _seed(owner, name="invented-org/invented-other"), clock())
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing(None)) == {"deferred": 1}
    assert waiting not in _runs(owner)


@pytest.mark.parametrize("kind", ["ci_dispatch", "ci_recover"])
def test_a_waiting_start_is_stale_once_the_pull_request_was_reopened(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, kind: str
) -> None:
    """Closed and reopened at the same commit while the start was held: only the new cycle's dispatch is sent."""
    repo = _seed(owner)
    waiting = _start(owner, repo, clock() - timedelta(seconds=1), kind=kind)
    dispatcher = Dispatching("scope_unknown")
    assert dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing()) == {"held:scope_unknown": 1}
    _reopened(owner, repo, clock())
    anew = _start(owner, repo, clock(), cycle="1")
    dispatcher.holding = None
    found = dispatch.run_pass(hub_pool, clock(), dispatcher, Assessing())
    assert [write.detail["cycle"] for write in dispatcher.writes] == ["1"]
    assert found == {"stale": 1, "done": 1}
    assert (_runs(owner), _claims(owner)) == ({waiting: "stale", anew: "done"}, {anew})


def test_a_refusal_is_recorded_with_the_start(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    started = _start(owner, repo, clock())
    refusing = Dispatching()
    refusing.refuse = "ci_dispatch"
    assert dispatch.run_pass(hub_pool, clock(), refusing, Assessing()) == {"refused:not_now": 1}
    assert _runs(owner) == {started: "refused:not_now"}


def test_nothing_runs_with_a_switch_off_and_live_writer_stays_untouched(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Limit 1 of the order of #2441: the job follows `records_decide` (with `hub_pr_orchestration`) and nothing else;
    off, it reads and writes nothing. It never registers a writer in `live.WRITER`, so Ready stays the device's or the
    hub's as today (`readying.writes_for`) and `prflow.live` stays behind `hub_pr_live`."""
    repo = _seed(owner)
    started = _start(owner, repo, clock())
    dispatcher = Dispatching()
    monkeypatch.setattr(dispatch, "DISPATCHER", [dispatcher])
    monkeypatch.setattr(dispatch, "StartAssessor", Assessing)
    for names in (
        frozenset(),
        frozenset({features.HUB_PR_ORCHESTRATION}),
        frozenset({features.RECORDS_DECIDE}),
        frozenset({features.HUB_PR_ORCHESTRATION, features.HUB_PR_LIVE}),
    ):
        context = SimpleNamespace(
            pool=hub_pool, clock=clock, config=SimpleNamespace(features=features.Switches("dev", names))
        )
        assert dispatch.sweep(context) == {}
    assert (dispatcher.writes, _claims(owner)) == ([], set())
    on = features.Switches("dev", frozenset({features.HUB_PR_ORCHESTRATION, features.RECORDS_DECIDE}))
    context = SimpleNamespace(pool=hub_pool, clock=clock, config=SimpleNamespace(features=on))
    assert dispatch.sweep(context) == {"done": 1}
    assert _runs(owner) == {started: "done"}
    assert not live.WRITER[0].available()
    assert readying.writes_for(ORG) is False
    assert live.sweep(context) == {}  # `hub_pr_live` stays off: the live job runs nothing


def test_the_job_is_registered_beside_the_other_jobs_of_the_flow() -> None:
    assert [job.name for job in jobs.JOBS] == [
        "prflow.shadow",
        "prflow.live",
        "prflow.ready",
        "prflow.dispatch",
        "prflow.ci_status",
        "prflow.run_checks",
        "prflow.parity",
    ]
