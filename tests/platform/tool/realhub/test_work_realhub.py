"""The agent tool and the switch of work management against the real hub (ADR-906 section 11, work package WM-01):
a paired agent reads `features.work_management` of `GET /v1/config` with its signed request - the hub admits an
agent's key to that route and signs the answer - outside a platform session and inside one, where the relay forwards
it. On, a command of work management runs and the hub's answers mean what they say; off, it ends with the sentence
before any request to a route of the feature."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest

from agent_hub import features
from agent_platform import relay, work
from agent_platform.account import Account
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_platform.state import Home
from tests.platform import feature_switches
from tests.platform.hub.conftest import HubDatabase

from ..test_session import RelayFake, short_dir
from .support import Person, RealHub, pair, person, real_hub, run_ok

__all__ = ["short_dir"]

SENTENCE = {
    "ok": False,
    "error": "hub_refused",
    "reason": "work_management_off",
    "next": NEXT_FOR_REASON[("hub_refused", "work_management_off")],
}


@pytest.fixture
def real_off(migrated_db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RealHub]:
    """The real hub with every feature off, work management included (`feature_switches.all_off`, whatever the shipped
    file says)."""
    monkeypatch.setattr(features, "switches", feature_switches.all_off)
    with real_hub(migrated_db, tmp_path) as served:
        yield served


@pytest.fixture
def relayed(short_dir: Path) -> Iterator[Any]:
    """Starts the relay of a session in front of a real hub: `orch.sock`, forwarding each line unchanged."""
    started: list[RelayFake] = []

    def start(real: RealHub) -> RelayFake:
        port = urlsplit(real.origin).port
        fake = RelayFake(str(short_dir / "orch.sock"), SimpleNamespace(port=port))  # type: ignore[arg-type]
        started.append(fake)
        return fake

    yield start
    for fake in started:
        fake.close()


def setup(real: RealHub) -> tuple[Person, str, str, str]:
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    task = str(run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", "Plan the sprint")["task_id"])
    return ada, org, wg, task


def test_on_the_tool_reads_the_switch_and_the_answers_mean_what_they_say(real: RealHub, relayed: Any) -> None:
    ada, org, wg, task = setup(real)
    # the real hub is a local one: work management is on (the test hub's switches, `tests/platform/feature_switches.py`)
    assert real.harness.config.features.enabled("work_management")
    assert real.harness.config.features.enabled("multi_agent")
    account = Account.open(Home.from_env(ada.tool.env))
    try:
        # the agent's signed request reaches the anonymous route, and the signed client verified the answer
        assert account.call("GET", work.CONFIG)["features"]["work_management"] is True
        assert work.enabled(account)
        work.require(account)

        def read(found: Account, args: Any, context: Any) -> dict[str, Any]:
            return {
                "reader": found.call("GET", f"/v1/tasks/{task}")["reader"],
                "readers": found.call("GET", f"/v1/workgroups/{wg}/tasks")["readers"],
            }

        # the two task answers carry the per-reader object of a hub that has the feature on (`watching`: Ada created
        # the task and watches it from then on, ADR-906 section 9; `children`: the progress of its sub-tasks, none
        # here, ADR-906 section 2; `time_children` and `time_total`: the time sums, none here, ADR-906 section 9;
        # `overdue`: the task has no due date, ADR-906 section 5; `points_children` and `points_total`: the story
        # points, none here, ADR-906 section 4)
        children = {"total": 0, "todo": 0, "inProgress": 0, "completed": 0}
        nothing = {"original": None, "remaining": None, "spent": 0}
        reader = {
            "task_id": task,
            "overdue": False,
            "watching": True,
            "children": children,
            "time_children": nothing,
            "time_total": nothing,
            "points_children": None,
            "points_total": None,
        }
        assert work.command(read)(account, None, None) == {"reader": reader, "readers": [reader]}

        # on, a `404` is what the hub says - a path no route serves, with and without a query - never the switch
        def unknown(found: Account, path: str, context: Any) -> dict[str, Any]:
            return found.call("GET", path)

        for path in (f"/v1/orgs/{org}/boards", f"/v1/orgs/{org}/boards?limit=10"):
            with pytest.raises(PlatformError) as error:
                work.command(unknown)(account, path, None)
            assert (error.value.fields.get("hub_error"), error.value.fields.get("reason")) == ("not_found", None)
    finally:
        account.close()  # its hub client's loop and threads end with the test

    # inside a platform session: the same question through the relay, verified the same way
    fake = relayed(real)
    with relay.session_mode({**ada.tool.env, relay.RELAY_ENV: fake.path}):
        inside = Account.open(Home.from_env(ada.tool.env))
        try:
            assert work.enabled(inside)
            work.require(inside)
        finally:
            inside.close()
    assert [line["args"]["target"] for line in fake.lines] == ["/v1/config", "/v1/config"]
    assert all("Agent-Signature" in line["args"]["headers"] for line in fake.lines)


def test_off_a_command_ends_with_the_sentence_before_its_work(real_off: RealHub, relayed: Any) -> None:
    ada, _org, wg, task = setup(real_off)
    assert real_off.harness.config.features == features.Switches("stg")
    ran: list[str] = []

    def never(found: Account, args: Any, context: Any) -> dict[str, Any]:
        ran.append("work")
        return {}

    account = Account.open(Home.from_env(ada.tool.env))
    try:
        assert account.call("GET", work.CONFIG)["features"]["work_management"] is False
        assert not work.enabled(account)
        with pytest.raises(PlatformError) as error:
            work.command(never)(account, None, None)
        assert error.value.to_json() == SENTENCE
        # what exists without the feature still works, and its answers carry no per-reader object
        assert "reader" not in account.call("GET", f"/v1/tasks/{task}")
        assert "readers" not in account.call("GET", f"/v1/workgroups/{wg}/tasks")
    finally:
        account.close()
    fake = relayed(real_off)
    with relay.session_mode({**ada.tool.env, relay.RELAY_ENV: fake.path}):
        inside = Account.open(Home.from_env(ada.tool.env))
        try:
            with pytest.raises(PlatformError) as refused:
                work.command(never)(inside, None, None)
            assert refused.value.to_json() == SENTENCE
        finally:
            inside.close()
    assert [line["args"]["target"] for line in fake.lines] == ["/v1/config"]
    assert ran == []
