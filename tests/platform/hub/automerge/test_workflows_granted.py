"""U-HUB-automerge (ADR-1759 section 3, finding 4 of Review 2 of #3831): a head the executor's request ended refused for
the missing permission `workflows` keeps its facts, so the same facts order nothing again; once the organization grants
`workflows` to the installation, the hub's synchronized verification of it (the job `dfx_app.verify`, memory only)
changes the facts key of exactly the heads that need it, and the hub orders the head again with the same head and the
same kept facts, without a person and without a read of GitHub. The ended request stays as it was.

Red on the old state: the facts key held no grant, so the link waited `refused` until a new head or new facts came."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import conditions, hubdecide, hubfacts
from agent_hub.dfx_app import jobs as verify_jobs
from agent_hub.dfx_app.provider import Account, DfxAppProvider, Verified
from agent_hub.dfx_app.tokens import HubTokens
from agent_hub.merging import jobs as merging_jobs
from agent_hub.merging import policy
from agent_hub.pulls import told
from tests.platform.hub.automerge.test_decision import facts, ready
from tests.platform.hub.automerge.test_executor_handover import core_repo
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass, requests, state_of
from tests.platform.hub.contexts.support import Checkpoints


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    hubdecide.TRIED.clear()
    yield
    hubdecide.TRIED.clear()
    told.TOLD.clear()
    policy.set_hand_over(False)
    policy.configure()


class Grant:
    """The installation's grant of `workflows` as the provider's last verification names it (`HubTokens.granted`):
    None while none is kept; every repository it is asked for recorded."""

    def __init__(self, level: bool | None) -> None:
        self.level = level
        self.asked: list[str] = []

    def __call__(self, repo: str) -> bool | None:
        self.asked.append(repo)
        return self.level


def ended(checkpoints: Checkpoints, reason: str) -> None:
    """The executor ends the link's one request refused with `reason` (`merging.executor._record`)."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET state = 'refused', reason = %s, ended_at = now() WHERE state = 'queued'", reason
    )


def requests_of(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    rows = checkpoints.outbox.desk.rows("SELECT state, reason FROM hub.merge_request ORDER BY created_at, id")
    return [tuple(row) for row in rows]


def refused_for_workflows(checkpoints: Checkpoints, grant: Grant, workflows: bool | None = True) -> None:
    """The finished link of a head that changes a workflow file (`workflows`: the kept fact) is ordered while the
    installation lacks `workflows`, and the executor's request ends refused for it; passes after it order nothing."""
    ready(checkpoints)
    core_repo(checkpoints)
    policy.set_hand_over(True, granted=grant)  # as the hub's start wires it (`merging.jobs.granted_of`)
    finished(checkpoints, facts(**{hubfacts.WORKFLOWS: workflows}))
    assert hub_pass(checkpoints) == 1
    ended(checkpoints, policy.WORKFLOWS_REFUSED)
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:3] == ("waiting", "refused", False)
    for _ in range(3):
        hubdecide.TRIED.clear()  # even without the memory of the hub: the same facts order nothing
        assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 1


@pytest.mark.parametrize("workflows", [True, None])
def test_granting_workflows_orders_the_refused_head_again_with_the_same_facts(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, workflows: bool | None
) -> None:
    grant = Grant(False)
    refused_for_workflows(checkpoints, grant, workflows)
    assert "dfxswiss/agent" in grant.asked  # the repository of the kept facts, from memory
    [(kept_before,)] = checkpoints.outbox.desk.rows("SELECT facts::text FROM hub.core_pull_facts")
    woken: list[str] = []
    monkeypatch.setattr(hubdecide, "wake", woken.append)
    grant.level = True  # the organization granted it; the next verification names it
    verify_jobs._granted({"dfxswiss": None}, {"dfxswiss": "write"})
    assert woken == [hubdecide.JOB]  # decided again at once, not after the sweep's wait
    assert hubdecide.TRIED == {}
    assert hub_pass(checkpoints) == 1
    assert requests_of(checkpoints) == [("refused", policy.WORKFLOWS_REFUSED), ("queued", None)]  # the end stays
    assert state_of(checkpoints)[:4] == ("merging", None, True, True)
    [(kept_after,)] = checkpoints.outbox.desk.rows("SELECT facts::text FROM hub.core_pull_facts")
    assert kept_after == kept_before  # the same head and the same kept facts


def test_a_grant_not_known_decides_nothing_again(checkpoints: Checkpoints) -> None:
    """After a start of the hub, before the first verification, the grant is not known (None): the key with the known
    lack names the same facts (`conditions.Facts.facts_alike`), so the refused head is not ordered on a guess; once the
    verification names the lack again nothing changes either."""
    grant = Grant(False)
    refused_for_workflows(checkpoints, grant)
    for level in (None, False, None):
        grant.level = level
        hubdecide.TRIED.clear()
        assert hub_pass(checkpoints) == 0
        assert state_of(checkpoints)[:2] == ("waiting", "refused")
    assert requests(checkpoints) == 1


def test_a_start_of_the_hub_stops_no_attempt_of_a_granted_installation(checkpoints: Checkpoints) -> None:
    """A head ordered while `workflows` is granted keeps its attempt while the grant is not known after a start
    (`store._gone` compares with `same_facts`): its request stays queued, nothing is ordered twice."""
    grant = Grant(True)
    ready(checkpoints)
    core_repo(checkpoints)
    policy.set_hand_over(True, granted=grant)
    finished(checkpoints, facts(**{hubfacts.WORKFLOWS: True}))
    assert hub_pass(checkpoints) == 1
    for level in (None, True):
        grant.level = level
        hubdecide.TRIED.clear()
        assert hub_pass(checkpoints) == 0
        assert state_of(checkpoints)[:4] == ("merging", None, True, True)
    assert requests_of(checkpoints) == [("queued", None)]


def kept(found: dict[str, Any]) -> hubfacts.Kept:
    return hubfacts.Kept(UUID(int=1), 7, "a" * 40, found, True, (), "dfxswiss/agent")


@pytest.mark.parametrize("workflows", [True, None, False])
def test_only_a_known_lack_keys_a_head_that_needs_workflows(workflows: bool | None) -> None:
    """The part `WORKFLOWS_MISSING` keys exactly the heads that change a workflow file or may, and only while the lack
    is known; a granted permission and one not known leave the key of every head as it was, so a start of the hub or a
    granted installation stops no attempt (`store._gone`)."""
    found = kept({**facts(), hubfacts.WORKFLOWS: workflows})
    decided = {}
    for level in (None, True, False):
        policy.set_hand_over(True, granted=Grant(level))
        decided[level] = hubfacts.facts_of(found, conditions.Conditions())
    policy.set_hand_over(False)
    keys = {level: made.facts_key for level, made in decided.items()}
    assert keys[None] == keys[True] == hubfacts.facts_of(found, conditions.Conditions()).facts_key
    assert (keys[False] != keys[True]) is (workflows is not False)
    # while the grant is not known, the key of the known lack names the same facts, and only then
    needs = workflows is not False
    assert decided[None].facts_alike == (frozenset({keys[False]}) if needs else frozenset())
    assert decided[True].facts_alike == decided[False].facts_alike == frozenset()
    assert conditions.same_facts(keys[False], decided[None]) is True
    assert conditions.same_facts(keys[False], decided[True]) is (not needs)


def test_the_grant_comes_from_the_kept_verification_in_memory() -> None:
    """`DfxAppProvider.granted` answers the permissions of the provider's own verification for a repository of its
    account and those of a further installation for one of that account, None while none is kept; `HubTokens.granted`
    makes of it whether `workflows` is granted at write. No request and no statement (KONZEPT E-93, ADR-1191)."""
    own = Account(1, "DFXswiss")
    further = SimpleNamespace(account=Account(2, "other"), permissions={"workflows": "read"})
    provider: Any = SimpleNamespace(
        _account=own,
        _verified=Verified(0.0, {"workflows": "write", "contents": "write"}),
        _further={9: further},
        further_on=lambda owner: further if owner.lower() == "other" else None,
    )
    assert DfxAppProvider.granted(provider, "dfxswiss/agent") == {"workflows": "write", "contents": "write"}
    assert DfxAppProvider.granted(provider, "Other/repo") == {"workflows": "read"}
    assert DfxAppProvider.granted(provider, "nobody/repo") is None
    assert DfxAppProvider.granted_levels(provider, "workflows") == {"dfxswiss": "write", "other": "read"}
    provider.granted = lambda repo: DfxAppProvider.granted(provider, repo)
    tokens = HubTokens(lambda: provider)
    assert (tokens.granted("dfxswiss/agent"), tokens.granted("other/x"), tokens.granted("nobody/x")) == (
        True,
        False,
        None,
    )
    # the hub's start wires exactly that source for the shared provider, and none for any other token source
    wired = merging_jobs.granted_of(SimpleNamespace(github_tokens=tokens), SimpleNamespace(core_repos_org="o"))
    assert wired is not None
    assert wired("dfxswiss/agent") is True
    invalid = SimpleNamespace(github_tokens=object())  # no provider: the writer stays fail-closed, nothing is wired
    assert merging_jobs.granted_of(invalid, SimpleNamespace(core_repos_org="o")) is None
    provider._verified = None  # refused: nothing of the own installation is kept
    assert tokens.granted("dfxswiss/agent") is None
    assert HubTokens(lambda: None).granted("dfxswiss/agent") is None


def test_only_a_changed_grant_wakes_the_decisions(monkeypatch: pytest.MonkeyPatch) -> None:
    """The job `dfx_app.verify` wakes auto-merge's decisions only when an installation it kept names another grant of
    `workflows` now; a first verification after a start and an unchanged one wake nothing."""
    woken: list[str] = []
    monkeypatch.setattr(hubdecide, "wake", woken.append)
    verify_jobs._granted({}, {"dfxswiss": None})
    verify_jobs._granted({"dfxswiss": "write"}, {"dfxswiss": "write"})
    verify_jobs._granted({"dfxswiss": "write"}, {"dfxswiss": "write", "other": None})
    assert woken == []
    verify_jobs._granted({"dfxswiss": "write", "other": None}, {"dfxswiss": "write", "other": "write"})
    assert woken == [hubdecide.JOB]
