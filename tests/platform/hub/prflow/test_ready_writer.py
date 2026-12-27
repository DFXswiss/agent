"""U-HUB-prflow ready writer (docs/platform/pull-request-records.md, "The hub acts outside the core repositories";
`agent_hub.prflow.ready_writer`): the Ready-only writer of the organization of the hub's installation.

- it writes only Ready and the way back to draft, for its organization, in a repository the installation reaches, with
  the node ID it is given and exactly the provider's lifecycle mutations (which equal what `prflow.live` sends);
- every other write, organization or repository is refused before the provider is asked;
- the start registers it only while the switch `pull_records_outside_hub` acts, `hub_pr_live` is off (on, the full
  writer takes its place, `test_full_writer.py`) and the one App is configured, never over a writer that can write, and
  the stop removes exactly it;
- a caller's predicate (`wanted`) registers it with `pull_records_outside_hub` off, under the same other conditions."""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.dfx_app import provider as dfx_provider
from agent_hub.dfx_app import shared as dfx_shared
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.prflow import live, ready_writer
from tests.platform.feature_switches import without

ORG = UUID("01a2a490-eeb3-7f15-8710-acb6e2607e87")
REPO = "example-org/outside"
HEAD, NEWER = "a" * 40, "b" * 40
NODE = "PR_kwDOexample"


class Client:
    """The provider's scoped client of `pull.lifecycle`: keeps each GraphQL request, answers GitHub's body."""

    def __init__(self, head: str = HEAD, error: DfxAppError | None = None) -> None:
        self.sent: list[tuple[str, Mapping[str, Any] | None]] = []
        self.head, self.error = head, error

    def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> SimpleNamespace:
        folded = " ".join(query.split())
        assert folded in dfx_provider.MUTATIONS[ready_writer.OPERATION]  # the provider admits exactly these
        if self.error is not None:
            raise self.error
        self.sent.append((folded, variables))
        marked = {"pullRequest": {"headRefOid": self.head, "isDraft": False}}
        return SimpleNamespace(status=200, data={"data": {"markPullRequestReadyForReview": marked}})


class Provider:
    """The shared provider (`dfx_app.shared.current`) of the tenant `ORG`, with its role's clients."""

    def __init__(self, client: Client, *, ready: bool = True, tenant: str = str(ORG)) -> None:
        self.client_of, self._ready, self.tenant = client, ready, tenant
        self.asked: list[tuple[str, str, str, str]] = []

    def ready(self) -> bool:
        return self._ready

    def role(self, role: str) -> Any:
        def client(operation: str, repo: str, *, tenant: str) -> Client:
            self.asked.append((role, operation, repo, tenant))
            return self.client_of

        return SimpleNamespace(client=client)


class Reaches:
    """The installation's scope (`github_access.Scope.reaches`): `REPO` only, and it decides on every repository."""

    def seen(self) -> Reaches:
        return self

    def decides(self, _repo: str) -> bool:
        return True

    def reaches(self, repo: str) -> bool:
        return repo.lower() == REPO


def writer(provider: Provider | None, scope: Any = None) -> ready_writer.ReadyWriter:
    found = Reaches() if scope is None else scope
    scope_of: Any = lambda: found  # noqa: E731 - the fakes stand for the scope and the provider
    source: Any = lambda: provider  # noqa: E731
    return ready_writer.ReadyWriter(str(ORG), scope_of, source)


def write(kind: str = "ready", *, repo: str = REPO, org: UUID | None = ORG, head: str = HEAD) -> live.Write:
    return live.Write(repo, 7, "", head, kind, {"node_id": NODE}, org=org)


def test_a_ready_is_the_lifecycle_mutation_with_the_given_node_and_names_the_head_github_marked() -> None:
    client = Client(head=NEWER)
    provider = Provider(client)
    assert writer(provider).write(write()) == NEWER
    assert provider.asked == [("coordinator", "pull.lifecycle", REPO, str(ORG))]
    assert client.sent == [(" ".join(live._READY.split()), {"id": NODE})]


def test_the_way_back_to_draft_is_the_other_lifecycle_mutation() -> None:
    client = Client()
    assert writer(Provider(client)).write(write("draft_hold")) is None
    assert client.sent == [(" ".join(live._DRAFT.split()), {"id": NODE})]


@pytest.mark.parametrize("kind", ["status", "dispatch", "rerun", "cancel", "approve", "merge"])
def test_every_other_write_is_refused_before_the_provider_is_asked(kind: str) -> None:
    provider = Provider(Client())
    with pytest.raises(live.WriteRefused) as refused:
        writer(provider).write(write(kind))
    assert refused.value.code == ready_writer.READY_ONLY
    assert provider.asked == []


@pytest.mark.parametrize(
    ("changed", "code"),
    [
        ({"org": UUID(int=7)}, live.ORG_REFUSED),
        ({"org": None}, live.ORG_REFUSED),
        ({"repo": "example-org/elsewhere"}, "not_found"),
    ],
)
def test_another_organization_or_a_repository_the_installation_does_not_reach_is_refused(
    changed: dict[str, Any], code: str
) -> None:
    provider = Provider(Client())
    with pytest.raises(live.WriteRefused) as refused:
        writer(provider).write(write(**changed))
    assert refused.value.code == code
    assert provider.asked == []


def test_a_refusal_of_the_provider_is_its_code_and_a_rate_limit_githubs_status() -> None:
    with pytest.raises(live.WriteRefused) as refused:
        writer(Provider(Client(error=DfxAppError("graphql_refused")))).write(write())
    assert refused.value.code == "graphql_refused"
    with pytest.raises(live.WriteRefused) as limited:
        writer(Provider(Client(error=DfxAppError("rate_limited", status=403)))).write(write())
    assert limited.value.code == "github_403"
    with pytest.raises(live.WriteRefused) as missing:
        writer(None).write(write())
    assert missing.value.code != ""


def test_it_is_available_only_while_the_provider_is_ready_for_its_organization() -> None:
    assert writer(Provider(Client())).available()
    assert not writer(Provider(Client(), ready=False)).available()
    assert not writer(Provider(Client(), tenant="another")).available()
    assert not writer(None).available()


@pytest.fixture
def empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, "WRITER", [live.OrgWriters()])
    monkeypatch.setattr(ready_writer, "REGISTERED", [None])
    provider = Provider(Client())
    monkeypatch.setattr(dfx_shared, "current", lambda: provider)


APP = SimpleNamespace(app_id=1)
"""The one App of DFX Agent, configured (`config.dfx_app`)."""
ACTING = without(features.HUB_PR_LIVE)
"""The hub acts outside the core repositories, and `prflow.live` writes nothing."""


def config(switches: features.Switches = ACTING, *, app: Any = APP, org: Any = ORG) -> SimpleNamespace:
    return SimpleNamespace(core_repos_org=org, dfx_app=app, features=switches)


@pytest.mark.usefixtures("empty")
def test_the_start_registers_it_only_while_the_hub_acts_outside_and_the_stop_removes_it() -> None:
    for off in (
        config(without(features.HUB_PR_LIVE, features.PULL_RECORDS_OUTSIDE_HUB)),
        config(without(features.HUB_PR_LIVE, features.PULL_RECORDS_ALL_REPOSITORIES)),
        config(app=None),
        config(org=None),
    ):
        assert not ready_writer.register(off)
        assert live.WRITER[0].writer_of(ORG) is None
    assert ready_writer.register(config())
    assert isinstance(live.WRITER[0].writer_of(ORG), ready_writer.ReadyWriter)
    assert live.WRITER[0].writer_of(UUID(int=7)) is None
    ready_writer.unregister()
    assert live.WRITER[0].writer_of(ORG) is None


@pytest.mark.usefixtures("empty")
def test_a_callers_predicate_registers_it_without_the_switch_and_keeps_the_other_guards() -> None:
    outside_off = config(without(features.HUB_PR_LIVE, features.PULL_RECORDS_OUTSIDE_HUB))
    assert not ready_writer.register(outside_off)  # the default is `outside_read.acting`
    assert live.WRITER[0].writer_of(ORG) is None
    for guarded in (config(app=None), config(org=None)):
        assert not ready_writer.register(guarded, wanted=lambda _switches: True)
        assert live.WRITER[0].writer_of(ORG) is None
    assert ready_writer.register(outside_off, wanted=lambda _switches: True)
    assert isinstance(live.WRITER[0].writer_of(ORG), ready_writer.ReadyWriter)
    ready_writer.unregister()
    assert live.WRITER[0].writer_of(ORG) is None


@pytest.mark.usefixtures("empty")
def test_the_hubs_start_registers_it_for_its_own_merge_as_well() -> None:
    itself = features.Switches("dev", frozenset({features.HUB_SELF_MERGE}))
    assert ready_writer.wanted(itself)
    assert ready_writer.wanted(ACTING)
    assert not ready_writer.wanted(features.Switches("dev"))
    assert ready_writer.register(config(itself), wanted=ready_writer.wanted)
    ready_writer.unregister()


@pytest.mark.usefixtures("empty")
def test_a_writer_that_can_write_stays_and_the_stop_leaves_it() -> None:
    other = live.OrgWriters({ORG: live.GitHubWriter(lambda *_: (200, {}), {})})
    live.WRITER[0] = other
    assert not ready_writer.register(config())
    ready_writer.unregister()
    assert live.WRITER[0] is other
