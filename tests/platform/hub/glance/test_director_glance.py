"""The director route of the web suite for a task's glance (`POST /tasks/<id>/glance` of
`scripts/hub_test_director.py`, `scripts/hub_test_glance.py`): every scenario through the real HTTP handler of the
director, read back with `GET /v1/tasks/{task}/glance` of the real hub (checked against the contract by the client)."""

from __future__ import annotations

import importlib.util
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import httpx
import pytest
from psycopg.types.json import Jsonb

from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.pulls.decisions import EARLIER, UNJUDGED, settle
from tests.platform.hub.seeding import storing
from tests.platform.hub.tasks.support import frames

REPO_ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture(scope="module")
def director() -> ModuleType:
    if "hub_test_director" in sys.modules:
        return sys.modules["hub_test_director"]
    spec = importlib.util.spec_from_file_location("hub_test_director", REPO_ROOT / "scripts" / "hub_test_director.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["hub_test_director"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def origin(ops: Ops, director: ModuleType) -> Iterator[str]:
    """The director's HTTP handler on a free loopback port, with the hub's database."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), director.handler(SimpleNamespace(pool=ops.hub.pool)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _seed(origin: str, task: str, **body: Any) -> httpx.Response:
    return httpx.post(f"{origin}/tasks/{task}/glance", json=body, timeout=30)


def _glance(ops: Ops, task: str) -> dict[str, Any]:
    response = ops.scene.writer.browser.get(f"/v1/tasks/{task}/glance")
    assert response.status_code == 200, response.text
    return dict(response.json()["glance"])


def _stages(pull: dict[str, Any]) -> list[tuple[str, str, str | None, str | None]]:
    return [(s["branch"], s["state"], s["via"], s["reason"]) for s in pull["stages"]]


def test_each_scenario_shows_its_pull_requests_and_stages(ops: Ops, origin: str, published: MemoryPublisher) -> None:
    task, _session = ops.session()
    assert _seed(origin, task, scenario="none").json() == {"repo": "dfxswiss/agent", "numbers": []}
    assert _glance(ops, task)["pulls"] == []
    [opened] = _seed(origin, task, scenario="open").json()["numbers"]
    pull = next(p for p in _glance(ops, task)["pulls"] if p["number"] == opened)
    shown = (pull["state"], pull["ci"], pull["mergeable"], pull["review1"]["done"])
    assert shown == ("open", "pending", "conflict", True)
    several = _seed(origin, task, scenario="several").json()["numbers"]
    states = {p["number"]: p["state"] for p in _glance(ops, task)["pulls"]}
    assert [states[n] for n in several] == ["draft", "open", "closed"]
    [develop] = _seed(origin, task, scenario="develop").json()["numbers"]
    [staging] = _seed(origin, task, scenario="staging").json()["numbers"]
    [production] = _seed(origin, task, scenario="production").json()["numbers"]
    [reverted] = _seed(origin, task, scenario="reverted").json()["numbers"]
    pulls = {p["number"]: p for p in _glance(ops, task)["pulls"]}
    assert _stages(pulls[develop]) == [
        ("develop", "reached", "merge", None),
        ("staging", "outstanding", None, None),
        ("main", "outstanding", None, None),
    ]
    assert pulls[develop]["stages"][1]["release_pull"]["state"] == "open"
    assert _stages(pulls[staging])[1] == ("staging", "reached", "ancestor", None)
    assert pulls[staging]["stages"][1]["release_pull"]["state"] == "merged"
    assert _stages(pulls[production])[1:] == [
        ("staging", "reached", "release_pull", None),
        ("main", "reached", "ancestor", None),
    ]
    assert pulls[reverted]["reverted_by"] is not None
    assert len(_glance(ops, task)["pulls"]) == 1 + 3 + 4
    assert frames(published, "task")


def test_a_pull_request_the_hub_holds_names_the_condition_instead_of_ready(ops: Ops, origin: str) -> None:
    """ADR-1869 section 7: the glance follows the hub's stored merge decision, not the row alone."""
    task, _session = ops.session()
    [_draft, ready, _closed] = _seed(origin, task, scenario="several").json()["numbers"]

    def shown() -> tuple[bool, Any]:
        pull = next(p for p in _glance(ops, task)["pulls"] if p["number"] == ready)
        return pull["merge_ready"], pull["merge_hold"]

    assert shown() == (True, None)
    held = "UPDATE hub.core_pull_decision SET verdict = 'wait', blockers = '{checks}', rules = %s WHERE number = %s"
    with storing(ops.hub.pool) as connection:
        connection.execute(held, (Jsonb({"hold": EARLIER}), ready))
        settle(connection, datetime.now(UTC))
    assert shown() == (False, EARLIER)
    with storing(ops.hub.pool) as connection:
        # the hub may delete no row (E-66): from here on the decision is one of another pull request
        connection.execute("UPDATE hub.core_pull_decision SET number = number + 1000 WHERE number = %s", (ready,))
        settle(connection, datetime.now(UTC))
    assert shown() == (False, UNJUDGED)


def test_the_scenario_many_gives_more_pull_requests_than_the_head_shows(ops: Ops, origin: str) -> None:
    task, _session = ops.session()
    numbers = _seed(origin, task, scenario="many").json()["numbers"]
    assert len(numbers) == 12
    glance = _glance(ops, task)
    assert glance["pulls_total"] == 12
    assert {(p["state"], p["ci"]) for p in glance["pulls"]} == {("open", "success")}


@pytest.mark.parametrize(
    "reason",
    [
        "reader_not_configured",
        "throttled",
        "not_installed",
        "forbidden",
        "not_checked",
        "compare_failed",
        "merge_commit_unknown",
        "history_rewritten",
        "carrier_unknown",
        "base_not_listed",
    ],
)
def test_an_unknown_stage_says_its_reason(ops: Ops, origin: str, reason: str) -> None:
    task, _session = ops.session()
    [number] = _seed(origin, task, scenario="unknown", reason=reason).json()["numbers"]
    [pull] = [p for p in _glance(ops, task)["pulls"] if p["number"] == number]
    later = pull["stages"][1:]
    assert later
    assert {(s["state"], s["reason"]) for s in later} == {("unknown", reason)}


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"scenario": "nothing"}, "scenario"),
        ({"scenario": "unknown"}, "scenario"),
        ({"scenario": "open", "reason": "throttled"}, "scenario"),
        ({"scenario": "unknown", "reason": "guessed"}, "reason"),
    ],
)
def test_an_unknown_scenario_or_reason_is_refused(ops: Ops, origin: str, body: dict[str, Any], field: str) -> None:
    task, _session = ops.session()
    response = _seed(origin, task, **body)
    assert response.status_code == 400
    assert response.json() == {"error": "request_invalid", "field": field}


def test_an_unknown_task_is_refused(origin: str) -> None:
    response = _seed(origin, "01a27000-0000-7000-8000-000000000000", scenario="none")
    assert response.status_code == 400
    assert response.json()["field"] == "task"
