"""U-HUB-merging (the owner's rule of 2026-12-19): real DFX repositories are production's alone. Outside `prd` - DEV,
STG and a local hub - the merge writer cannot exist, no provider's token is taken, the executor runs no writer that
reaches GitHub, auto-merge hands nothing over, the coordinator's handoff queues nothing for a real repository, and the
executor's writer is the simulator, which works on synthetic fixture repositories alone and never contacts GitHub."""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_hub import app
from agent_hub.features import MERGE_CRITERIA_HUB, MERGE_EXECUTOR, Switches
from agent_hub.mergepolicy import engine as merge_engine
from agent_hub.merging import MERGE_REPOS, executor, jobs, policy
from agent_hub.merging.github_writer import AppWriter, WriterError
from agent_hub.prflow import handoff

NON_PRODUCTION = ("dev", "stg", "local")
HEAD = "b" * 40


def pinned(repo: str) -> policy.Pinned:
    return policy.Pinned(
        id="r", org="o", repo=repo, number=7, base="develop", head_sha=HEAD, policy_version="v", attempts=0
    )


class Provider:
    """A provider that records every ask; outside production nothing may ask it."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def token(self, repo: str, permissions: Mapping[str, str]) -> str:
        self.asked.append(repo)
        return "t"

    def drop(self, repo: str, permissions: Mapping[str, str], token: str) -> None:
        self.asked.append(f"drop {repo}")


class Never:
    """A transport that fails the test on any request: nothing may reach GitHub."""

    def __init__(self) -> None:
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        raise AssertionError(f"a request reached GitHub: {request.method} {request.url}")


@pytest.fixture(autouse=True)
def restore() -> Any:
    yield
    policy.set_environment("local")
    policy.set_hand_over(False)
    policy.configure()
    jobs._Wired.done = False


@pytest.mark.parametrize("environment", NON_PRODUCTION)
def test_outside_production_the_writer_cannot_exist_and_no_token_is_taken(environment: str) -> None:
    policy.set_environment(environment)
    assert policy.real_dfx() is False
    provider = Provider()
    with pytest.raises(policy.NotProduction):
        AppWriter(provider, transport=httpx.MockTransport(Never()))
    context = SimpleNamespace(github_tokens=provider)
    assert jobs.tokens_of(context) is None
    assert jobs.wire(context) is False
    assert isinstance(policy.writer(), policy.Simulator)
    assert provider.asked == []


def test_a_writer_made_in_production_asks_nothing_once_the_environment_is_another() -> None:
    """Defence in depth: every call checks the environment again before it asks for a token."""
    policy.set_environment(policy.PRODUCTION)
    provider, never = Provider(), Never()
    found = AppWriter(provider, transport=httpx.MockTransport(never))
    policy.set_environment("stg")
    with pytest.raises(WriterError, match="token_not_production"):
        found.merge(pinned("dfxswiss/agent"), "squash")
    with pytest.raises(WriterError, match="token_not_production"):
        found.merged_at(pinned("dfxswiss/agent"))
    assert provider.asked == []
    assert never.seen == []


@pytest.mark.parametrize("environment", NON_PRODUCTION)
def test_outside_production_the_executor_runs_no_writer_that_reaches_github(environment: str) -> None:
    policy.set_environment(environment)
    calls: list[str] = []

    class Real:
        touches_github = True

        def available(self) -> bool:
            return True

        def merge(self, request: policy.Pinned, method: str) -> policy.Written:
            calls.append("merge")
            return policy.Written("merged", merge_sha="c" * 40)

    pool = SimpleNamespace(connection=lambda: (_ for _ in ()).throw(AssertionError("no database read")))
    assert executor.run_pass(cast(Any, pool), lambda: None, writer=cast(Any, Real())) == 0  # type: ignore[arg-type,return-value]
    assert calls == []


def test_the_simulator_works_on_synthetic_fixtures_alone() -> None:
    simulator = policy.Simulator()
    assert simulator.available() is False  # the hub's queue holds only the mandate's real repositories
    assert simulator.touches_github is False
    for repo in sorted(MERGE_REPOS):
        with pytest.raises(policy.NotProduction):
            simulator.merge(pinned(repo), "squash")
        with pytest.raises(policy.NotProduction):
            simulator.merged_at(pinned(repo))
    synthetic = pinned(f"{policy.SYNTHETIC_OWNER}/fixture")
    assert simulator.merged_at(synthetic) is None
    written = simulator.merge(synthetic, "squash")
    assert written.outcome == "merged"
    assert written.merge_sha is not None
    assert len(written.merge_sha) == 40
    assert simulator.merged_at(synthetic) == written.merge_sha
    assert simulator.queued(synthetic) is False
    assert simulator.dequeue(synthetic) is True


@pytest.mark.parametrize("environment", NON_PRODUCTION)
def test_the_hand_over_flag_alone_never_opens_outside_production(environment: str) -> None:
    """`hands_over` checks the environment itself: a flag set directly opens nothing outside production."""
    policy.set_environment(environment)
    policy.set_hand_over(True)
    assert policy.hands_over() is False
    policy.set_environment(policy.PRODUCTION)
    assert policy.hands_over() is True


@pytest.mark.parametrize("environment", NON_PRODUCTION)
def test_outside_production_auto_merge_hands_nothing_over(environment: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(merge_engine, "WORKGROUP_CRITERIA", lambda _connection, _request: None)
    on = SimpleNamespace(features=Switches(environment, frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB})))
    provider = Provider()
    app._merging_started(SimpleNamespace(github_tokens=provider), cast(Any, on), run_jobs=False)
    assert policy.environment() == environment
    assert policy.hands_over() is False
    assert provider.asked == []
    # the same switches in production hand over
    prd = SimpleNamespace(features=Switches(policy.PRODUCTION, frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB})))
    app._merging_started(SimpleNamespace(github_tokens=provider), cast(Any, prd), run_jobs=False)
    assert policy.hands_over() is True
    app._merging_stopped(installed=False)
    assert policy.environment() == "local"
    assert policy.hands_over() is False


@pytest.mark.parametrize("environment", NON_PRODUCTION)
def test_outside_production_the_handoff_queues_nothing_for_a_real_repository(environment: str) -> None:
    policy.set_environment(environment)

    class NoDatabase:
        def execute(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("no database read or write")

        def transaction(self) -> Any:
            raise AssertionError("no enqueue")

    intent = SimpleNamespace(kind="merge_request", detail={"needs_person": "false"}, head_sha=HEAD, key="k")
    for repo in sorted(MERGE_REPOS):
        pull = SimpleNamespace(full_name=repo, repo_id=1, view=SimpleNamespace(number=7, base="develop"))
        found = handoff.hand_over(NoDatabase(), cast(Any, pull), [cast(Any, intent)], cast(Any, None))
        assert found == ["not_production"]
