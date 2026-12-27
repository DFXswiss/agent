"""U-HUB-prflow full writer (ADR-1661, "Addendum: the full writer"; `agent_hub.prflow.full_writer`): every write of the
hub's orchestration over the one GitHub App's installation.

- each kind goes through the role `coordinator` with exactly its operation, and sends exactly the requests its write
  names, each of which the provider admits for that operation; anything else, a read included, is refused unsent;
- another organization and a repository the installation does not reach are refused before the provider is asked;
- it is available only while the provider is ready and the scope is known;
- the hub's start registers it while `hub_pr_orchestration` and `hub_pr_live` are on and the App is configured, the
  Ready-only writer otherwise as before, and nothing without the App; the stop removes exactly what it registered;
- with the switch on, the hub's own Ready and its compensation back to draft go through it."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import features, github_access
from agent_hub.dfx_app import provider as dfx_provider
from agent_hub.dfx_app import shared as dfx_shared
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.operations import readying
from agent_hub.prflow import full_writer, live, plan, ready_writer
from tests.platform.feature_switches import without
from tests.platform.hub.conftest import FixedClock

ORG = UUID("01a2a490-eeb3-7f15-8710-acb6e2607e87")
REPO = "example-org/core"
HEAD, NEWER = "a" * 40, "b" * 40
NODE = "PR_kwDOexample"
ON = features.Switches("local", frozenset(features.FEATURES))
OFF = without(features.HUB_PR_LIVE)
FILES = ("pr-check.yml", "static.yml")


class Client:
    """The provider's scoped client of one operation: admits only what the provider admits for it."""

    def __init__(self, operation: str, sent: list[tuple[str, str, Any]], error: DfxAppError | None, head: str) -> None:
        self.operation, self.sent, self.error, self.head = operation, sent, error, head

    def request(self, method: str, path: str, *, json: Any = None) -> SimpleNamespace:
        inside = path.removeprefix(f"/repos/{REPO}/")
        allowed = dfx_provider.WRITES[self.operation]
        assert any(verb == method and pattern.fullmatch(inside) for verb, pattern in allowed), path
        if self.error is not None:
            raise self.error
        self.sent.append((method, path, json))
        return SimpleNamespace(status=201, data={})

    def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> SimpleNamespace:
        folded = " ".join(query.split())
        assert folded in dfx_provider.MUTATIONS[self.operation]
        self.sent.append(("POST", "/graphql", variables))
        marked = {"pullRequest": {"headRefOid": self.head, "isDraft": False}}
        return SimpleNamespace(status=200, data={"data": {"markPullRequestReadyForReview": marked}})


class Provider:
    """The shared provider of the tenant `ORG`."""

    def __init__(self, *, ready: bool = True, error: DfxAppError | None = None, head: str = HEAD) -> None:
        self.tenant = str(ORG)
        self.is_ready, self.error, self.head, self.limited = ready, error, head, False
        self.asked: list[tuple[str, str, str, str]] = []
        self.sent: list[tuple[str, str, Any]] = []

    def ready(self) -> bool:
        return self.is_ready

    def paused(self) -> bool:
        return self.limited

    def role(self, role: str) -> Any:
        def client(operation: str, repo: str, *, tenant: str) -> Client:
            self.asked.append((role, operation, repo, tenant))
            return Client(operation, self.sent, self.error, self.head)

        return SimpleNamespace(client=client)


class Scope:
    """The installation's scope (`github_access.Scope`): `REPO` alone, once GitHub reported it."""

    def __init__(self, *, known: bool = True, undecided: str = "") -> None:
        self.known, self.undecided = known, undecided

    def seen(self) -> Scope:
        return self

    def decides(self, repo: str) -> bool:
        return self.known and repo != self.undecided

    def reaches(self, repo: str) -> bool:
        return self.known and repo.lower() == REPO


def writer(provider: Provider | None, scope: Scope | None = None) -> full_writer.FullWriter:
    found = Scope() if scope is None else scope
    scope_of: Any = lambda: found  # noqa: E731 - the fakes stand for the scope and the provider
    source: Any = lambda: provider  # noqa: E731
    return full_writer.FullWriter(str(ORG), scope_of, source)


def write(kind: str, **changes: Any) -> live.Write:
    base = live.Write(
        REPO,
        7,
        "feature",
        HEAD,
        kind,
        {"node_id": NODE, "description": "light_pending"},
        org=ORG,
        base="develop",
        runs=(3, 6),
        workflows=FILES,
    )
    return dataclasses.replace(base, **changes)


RUN = f"/repos/{REPO}/actions/runs"
START = [f"/repos/{REPO}/actions/workflows/{name}/dispatches" for name in FILES]


@pytest.mark.parametrize(
    ("kind", "operation", "paths"),
    [
        ("status", "status.hub", [f"/repos/{REPO}/statuses/{HEAD}"]),
        ("ready", "pull.lifecycle", ["/graphql"]),
        ("draft_hold", "pull.lifecycle", ["/graphql"]),
        ("ci_dispatch", "actions.dispatch", START),
        ("ci_recover", "actions.dispatch", START),
        ("ci_cancel", "actions.runs", [f"{RUN}/3/cancel", f"{RUN}/6/cancel"]),
        ("ci_rerun", "actions.runs", [f"{RUN}/3/rerun-failed-jobs", f"{RUN}/6/rerun-failed-jobs"]),
        ("ci_approve", "actions.runs", [f"{RUN}/3/approve", f"{RUN}/6/approve"]),
    ],
)
def test_each_kind_uses_its_one_operation_and_sends_exactly_its_requests(
    kind: str, operation: str, paths: list[str]
) -> None:
    provider = Provider()
    writer(provider).write(write(kind))
    assert provider.asked == [("coordinator", operation, REPO, str(ORG))]
    assert [(method, path) for method, path, _ in provider.sent] == [("POST", path) for path in paths]


def test_every_write_of_the_planner_has_an_operation_and_no_other_kind_is_written() -> None:
    assert set(full_writer.OPERATIONS) == set(plan.WRITES)
    provider = Provider()
    with pytest.raises(live.WriteRefused, match="unknown_kind"):
        writer(provider).write(write("merge_request"))
    assert provider.asked == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", f"{RUN}/3"),
        ("GET", f"/repos/{REPO}/pulls/7"),
        ("POST", f"{RUN}/4/cancel"),  # a run the write does not name
        ("POST", f"{RUN}/3/approve"),
        ("POST", f"/repos/{REPO}/statuses/{HEAD}"),
        ("DELETE", f"{RUN}/3/cancel"),
    ],
)
def test_a_request_the_write_does_not_name_is_refused_unsent(method: str, path: str) -> None:
    """The narrowing itself, as if the code above it asked for more than the write: a read never goes out (E-93)."""
    provider = Provider()
    client = provider.role("coordinator").client("actions.runs", REPO, tenant=str(ORG))
    call = full_writer._call(client, full_writer._requests(write("ci_cancel")))
    with pytest.raises(live.WriteRefused, match=full_writer.NOT_THIS_WRITE):
        call(method, path, None)
    assert provider.sent == []


@pytest.mark.parametrize("kind", sorted(plan.WRITES))
@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"org": UUID(int=7)}, live.ORG_REFUSED),
        ({"org": None}, live.ORG_REFUSED),
        ({"repo": "example-org/elsewhere"}, "not_found"),
    ],
)
def test_another_organization_or_a_repository_outside_the_scope_is_refused_before_any_call(
    kind: str, changes: dict[str, Any], code: str
) -> None:
    provider = Provider()
    with pytest.raises(live.WriteRefused, match=code):
        writer(provider).write(write(kind, **changes))
    assert (provider.asked, provider.sent) == ([], [])


@pytest.mark.parametrize("kind", sorted(plan.WRITES))
def test_a_write_to_an_account_github_did_not_answer_for_is_planned_again(kind: str) -> None:
    """ADR-2842: such a write is unsent, never refused for good."""
    provider = Provider()
    scope = Scope(undecided="example-org/elsewhere")
    with pytest.raises(live.WriteRefused, match=f"^{live.SCOPE_UNKNOWN}$") as raised:
        writer(provider, scope).write(write(kind, repo="example-org/elsewhere"))
    assert (raised.value.unsent, raised.value.limited) == (True, False)
    assert (provider.asked, provider.sent) == ([], [])
    orgs = live.OrgWriters({ORG: writer(provider, scope)})
    assert [orgs.decides(ORG, repo) for repo in (REPO, "example-org/elsewhere")] == [True, False]
    assert not orgs.decides(UUID(int=7), REPO)  # no writer of that organization
    asked = ((ORG, REPO), (ORG, "example-org/elsewhere"), (UUID(int=7), REPO), (None, REPO))
    assert [orgs.undecided(org, repo) for org, repo in asked] == [False, True, False, False]


def test_a_start_without_light_workflows_sends_nothing() -> None:
    provider = Provider()
    with pytest.raises(live.WriteRefused, match="no_light_workflows"):
        writer(provider).write(write("ci_dispatch", workflows=()))
    assert provider.sent == []


def test_a_rate_limit_is_githubs_status_and_another_failure_its_code() -> None:
    limited = Provider(error=DfxAppError("rate_limited", status=429))
    with pytest.raises(live.WriteRefused, match="github_429"):
        writer(limited).write(write("status"))
    refused = Provider(error=DfxAppError("permission_missing"))
    with pytest.raises(live.WriteRefused, match="permission_missing"):
        writer(refused).write(write("status"))


@pytest.mark.parametrize(
    ("error", "code", "unsent", "limited"),
    [
        (DfxAppError("throttled", unsent=True), "throttled", True, True),
        (DfxAppError("timeout", unsent=True), "timeout", True, False),
        (DfxAppError("rate_limited", status=403, unsent=True), "github_403", True, True),  # the mint of the token
        (DfxAppError("not_granted", status=422, unsent=True), "not_granted", False, False),  # it stays
        (DfxAppError("timeout"), "timeout", False, False),  # perhaps sent
        (DfxAppError("rate_limited", status=403), "github_403", False, True),
    ],
)
@pytest.mark.parametrize("kind", ["status", "draft_hold"])
def test_only_a_failure_before_anything_was_sent_that_passes_is_unsent(
    kind: str, error: DfxAppError, code: str, *, unsent: bool, limited: bool
) -> None:
    def failing(*_args: Any, **_kwargs: Any) -> Any:
        raise error

    client = SimpleNamespace(request=failing, graphql=failing)
    lifecycle = kind == "draft_hold"
    call = ready_writer._call(client) if lifecycle else full_writer._call(client, full_writer._requests(write(kind)))
    with pytest.raises(live.WriteRefused, match=f"^{code}$") as raised:
        live.GitHubWriter(call, {}).write(write(kind))
    assert (raised.value.unsent, raised.value.limited) == (unsent, limited)


def test_a_client_that_could_not_be_had_sent_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = Provider()

    def role(_role: str) -> Any:
        def client(*_args: Any, **_kwargs: Any) -> Client:
            raise DfxAppError("timeout")  # the verification or the mint, never the write

        return SimpleNamespace(client=client)

    monkeypatch.setattr(provider, "role", role)
    with pytest.raises(live.WriteRefused, match=r"^timeout$") as raised:
        writer(provider).write(write("ci_cancel"))
    assert raised.value.unsent


def test_it_is_available_only_while_the_provider_is_ready_and_the_scope_known() -> None:
    assert writer(Provider()).available()
    assert not writer(Provider(ready=False)).available()
    assert not writer(Provider(), Scope(known=False)).available()  # it waits instead of refusing every write
    assert not writer(None).available()


# --- the registration at the hub's start --------------------------------------------------------------------------


@pytest.fixture
def empty(monkeypatch: pytest.MonkeyPatch) -> Provider:
    """No writer registered yet, the shared provider and the scope of the installation as fakes."""
    provider = Provider()
    monkeypatch.setattr(live, "WRITER", [live.OrgWriters()])
    monkeypatch.setattr(ready_writer, "REGISTERED", [None])
    monkeypatch.setattr(dfx_shared, "current", lambda: provider)
    monkeypatch.setattr(github_access, "scope_for", lambda _config: Scope())
    return provider


APP = SimpleNamespace(app_id=1)


def config(switches: features.Switches, *, app: Any = APP, org: Any = ORG) -> SimpleNamespace:
    return SimpleNamespace(core_repos_org=org, dfx_app=app, features=switches)


def test_the_start_registers_the_full_writer_while_the_switch_is_on(empty: Provider) -> None:
    flow = features.Switches("dev", frozenset({features.HUB_PR_ORCHESTRATION, features.HUB_PR_LIVE}))
    for switches in (ON, flow):  # whatever the predicate of the Ready-only writer says
        assert ready_writer.register(config(switches), wanted=ready_writer.wanted)
        assert type(live.WRITER[0].writer_of(ORG)) is full_writer.FullWriter
        assert not live.WRITER[0].registered(UUID(int=7))
        ready_writer.unregister()
        assert not live.WRITER[0].registered(ORG)


def test_with_the_switch_off_the_start_registers_the_ready_only_writer_as_before(empty: Provider) -> None:
    assert ready_writer.register(config(OFF), wanted=ready_writer.wanted)
    assert type(live.WRITER[0].writer_of(ORG)) is ready_writer.ReadyWriter
    ready_writer.unregister()
    alone = features.Switches("dev", frozenset({features.HUB_PR_LIVE}))  # the orchestration itself is off
    for nothing in (features.Switches("dev"), alone):
        assert not ready_writer.register(config(nothing), wanted=ready_writer.wanted)
        assert not live.WRITER[0].registered(ORG)


@pytest.mark.parametrize("missing", [{"app": None}, {"org": None}])
def test_without_the_app_nothing_is_registered(empty: Provider, missing: dict[str, Any]) -> None:
    """DEV and STG never have the App's configuration: the switch alone writes nothing."""
    assert not ready_writer.register(config(ON, **missing), wanted=ready_writer.wanted)
    assert not live.WRITER[0].available()
    assert not live.WRITER[0].registered(ORG)


def test_it_is_registered_before_it_can_write_and_its_writes_wait(empty: Provider) -> None:
    """Right after a start the provider is not verified yet: the organization's writes wait, none is refused."""
    empty.is_ready = False
    assert ready_writer.register(config(ON), wanted=ready_writer.wanted)
    writers = live.WRITER[0]
    assert (writers.registered(ORG), writers.waits(ORG), writers.writer_of(ORG)) == (True, True, None)
    empty.is_ready = True
    assert (writers.waits(ORG), writers.available()) == (False, True)


def test_its_writes_wait_while_the_provider_waits_out_a_rate_limit_and_ready_keeps_its_own_way(
    empty: Provider,
) -> None:
    assert ready_writer.register(config(ON), wanted=ready_writer.wanted)
    empty.limited = True
    assert live.WRITER[0].waits(ORG)
    assert readying.writes_for(ORG)  # `prflow.ready` has its own attempts; no task is told that the writer is missing
    empty.limited = False
    assert not live.WRITER[0].waits(ORG)
    assert not writer(None).paused()


def test_a_start_with_the_switch_off_again_brings_the_ready_only_writer_back(
    hub_pool: Any, owner: psycopg.Connection[Any], clock: FixedClock, empty: Provider
) -> None:
    """The way back: intents recorded `live` while the switch was on are not carried out once it is off, neither by the
    job nor by the writer that is registered then, and they expire unwritten."""
    from tests.platform.hub.prflow import test_live  # noqa: PLC0415 - its seed

    repo = test_live._seed(owner, name=REPO, org=ORG, draft=False)
    for kind in ("status", "draft_hold", "ci_dispatch"):
        test_live._intent(owner, repo, kind, clock() - timedelta(minutes=5), org=ORG)
    assert ready_writer.register(config(ON), wanted=ready_writer.wanted)
    assert type(live.WRITER[0].writer_of(ORG)) is full_writer.FullWriter
    ready_writer.unregister()  # the hub stops, and starts again with the switch off
    off = config(OFF)
    assert ready_writer.register(off, wanted=ready_writer.wanted)
    back = live.WRITER[0].writer_of(ORG)
    assert type(back) is ready_writer.ReadyWriter
    context = SimpleNamespace(pool=hub_pool, clock=clock, config=off)
    assert live.sweep(context) == {}
    assert (test_live._runs(owner), test_live._claims(owner), empty.sent) == ({}, set(), [])
    for kind in sorted(plan.WRITES - ready_writer.KINDS):
        with pytest.raises(live.WriteRefused, match=ready_writer.READY_ONLY):
            back.write(write(kind))
    assert back.write(write("ready")) == HEAD  # the hub's own Ready goes on
    # with the switch on again after the window, what was recorded before is not written late
    late = clock() + live.LIVE_WINDOW
    assert live.run_pass(hub_pool, late, live.OrgWriters({ORG: writer(empty)}), test_live.Assessing()) == {}


def test_a_writer_that_can_write_stays_and_the_stop_leaves_it(empty: Provider) -> None:
    other = live.OrgWriters({ORG: live.GitHubWriter(lambda *_: (200, {}), {})})
    live.WRITER[0] = other
    assert not ready_writer.register(config(ON), wanted=ready_writer.wanted)
    ready_writer.unregister()
    assert live.WRITER[0] is other


# --- Ready and its compensation while the switch is on ------------------------------------------------------------


@pytest.mark.parametrize("switches", [ON, OFF], ids=["on", "off"])
def test_the_hub_s_own_ready_and_its_compensation_are_written_with_the_switch_on_and_off(
    empty: Provider, switches: features.Switches
) -> None:
    """What `prflow.ready` hands over: the Ready answers the head GitHub marked, so a raced head goes back to draft; and
    auto-merge, whose self-merge needs that Ready, finds that the hub writes for the organization."""
    empty.head = NEWER
    assert ready_writer.register(config(switches), wanted=ready_writer.wanted)
    assert readying.writes_for(ORG)
    assert live.WRITER[0].write(write("ready")) == NEWER
    assert live.WRITER[0].write(write("draft_hold", head_sha=NEWER)) is None
    assert empty.sent == [("POST", "/graphql", {"id": NODE})] * 2


def test_prflow_live_and_prflow_ready_never_write_the_same_ready(
    hub_pool: Any, owner: psycopg.Connection[Any], clock: FixedClock, empty: Provider
) -> None:
    """The live job never takes a `ready`, in whatever mode it was recorded."""
    from tests.platform.hub.prflow import test_live  # noqa: PLC0415 - its seed

    repo = test_live._seed(owner, name=REPO, org=ORG)
    for mode in ("live", "hub", "shadow"):
        test_live._intent(owner, repo, "ready", clock() - timedelta(minutes=1), mode=mode, org=ORG)
    status = test_live._intent(owner, repo, "status", clock(), org=ORG)
    assert ready_writer.register(config(ON), wanted=ready_writer.wanted)
    assert live.run_pass(hub_pool, clock(), live.WRITER[0], test_live.Assessing()) == {"done": 1}
    assert test_live._runs(owner) == {status: "done"}
    assert [path for _, path, _ in empty.sent] == [f"/repos/{REPO}/statuses/{HEAD}"]
