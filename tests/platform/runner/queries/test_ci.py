"""U-RUN-queries-ci: `get_task` with `ci` and `ci_check` (`agent_runner.queries.ci`; ADR-080 clarification of
2026-12-16). The session reads the platform's CI checks of its task - newest runs first, each check's newest state with
its failure tail - from the hub's `GET /v1/device/tasks/{task}/ci`, verified and opened by this device; a hub that
cannot answer refuses the read. Every answer is checked against `contracts/mcp/tools/get_task.output.json`."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.queries import ci, device_api
from agent_runner.queries.rights import ReadRefused

from ..reconcile.rig import DEVICE, Rig
from .kit import TASK, TASK_B, RKit, run, task_row

RUN_A = "0193000c-0000-7000-8000-0000000000a1"
RUN_B = "0193000c-0000-7000-8000-0000000000b2"
SHA_A, SHA_B = "a" * 40, "b" * 40
TAIL = "FAIL src/example.spec.ts\nTOKEN=[masked]\nTests: 1 failed, 41 passed, 42 total\n"


def body(check: str, state: str, *, sha: str = SHA_A, check_id: str | None = None, **changes: Any) -> dict[str, Any]:
    ended = state not in ("held", "queued", "running")
    found: dict[str, Any] = {
        "repo": "example-org/example-repo",
        "number": 7,
        "sha": sha,
        "check": check,
        "state": state,
        "reason": None,
        "check_id": check_id,
        "job_id": "j-0123456789ab" if ended else None,
        "queued_at": "2026-12-16T11:00:00.000Z",
        "started_at": "2026-12-16T11:00:20.000Z",
        "ended_at": "2026-12-16T11:04:08.000Z" if ended else None,
        "duration_ms": 228100 if ended else None,
        "exit_code": (0 if state == "passed" else 1) if ended else None,
        "summary": None,
        "log": {"bytes": 29594, "kept": "nowhere"} if ended else None,
        "tail": TAIL if state == "failed" else None,
    }
    found.update(changes)
    return found


SESSION = "01930005-0000-7000-8000-000000000001"
"""The session `k.session(1)` creates: a `ci.check` names the session that bears the check."""


def check(k: RKit, run_id: str, found: dict[str, Any], task: str = TASK) -> str:
    return k.events.add(DEVICE, "ci.check", found, task=task, ref=run_id, session=SESSION)


def test_get_task_with_ci_names_the_runs_and_the_failure_tail(rig: Rig) -> None:
    async def run_body(k: RKit) -> None:
        sid = await k.session(1)
        k.hub.tasks = [task_row(TASK, n=1), task_row(TASK_B)]
        check(k, RUN_A, body("checks", "running", check_id="ck-00000000000a"))
        check(k, RUN_A, body("checks", "failed", check_id="ck-00000000000a"))
        check(k, RUN_A, body("lint", "passed", check_id="ck-00000000000b"))
        check(k, RUN_A, body("lint", "passed", sha=SHA_B))  # another head in the same run: left out
        check(k, RUN_B, body("checks", "passed", sha=SHA_B, check_id="ck-00000000000c"))
        check(k, RUN_B, body("checks", "failed", sha=SHA_B), task=TASK_B)  # another task's check
        k.events.add(DEVICE, "ci.check", {"broken": True}, task=TASK, ref=RUN_B, session=SESSION)  # counted
        plain = await k.ok(sid, "get_task", {"task_id": TASK})
        assert "ci" not in plain  # without the input the answer is as before
        found = (await k.ok(sid, "get_task", {"task_id": TASK, "ci": True}))["ci"]
        assert found["unverified"] == 1
        assert [(r["run"], r["sha"], r["state"]) for r in found["runs"]] == [
            (RUN_B, SHA_B, "passed"),
            (RUN_A, SHA_A, "failed"),
        ]
        first = found["runs"][1]
        assert [(c["check"], c["state"], c["exit_code"]) for c in first["checks"]] == [
            ("checks", "failed", 1),
            ("lint", "passed", 0),
        ]
        assert first["checks"][0]["tail"] == TAIL
        assert first["checks"][1]["tail"] is None
        assert k.hub.queries[-1] == f"/v1/device/tasks/{TASK}/ci?limit={ci.PAGE}"
        one = (await k.ok(sid, "get_task", {"task_id": TASK, "ci_check": "ck-00000000000a"}))["ci"]
        assert [[c["check_id"] for c in r["checks"]] for r in one["runs"]] == [["ck-00000000000a"]]
        assert one["runs"][0]["checks"][0]["state"] == "failed"
        none = (await k.ok(sid, "get_task", {"task_id": TASK, "ci_check": "ck-0000000000ff"}))["ci"]
        assert none["runs"] == []
        for wrong in ({"ci": "yes"}, {"ci_check": "ck-1"}, {"ci_check": 5}):
            assert await k.error(sid, "get_task", {"task_id": TASK, **wrong}) == "params_invalid"

    run(rig, run_body)


def test_a_named_check_is_looked_for_page_by_page(rig: Rig) -> None:
    async def run_body(k: RKit) -> None:
        sid = await k.session(1)
        k.hub.tasks = [task_row(TASK, n=1)]
        check(k, RUN_A, body("checks", "failed", check_id="ck-0000000000a1"))
        for n in range(ci.PAGE + 1):  # a later run whose events fill more than a page
            check(k, RUN_B, body(f"c{n}", "passed", sha=SHA_B, check_id=f"ck-{n:012x}"))
        newest = (await k.ok(sid, "get_task", {"task_id": TASK, "ci": True}))["ci"]
        assert [r["run"] for r in newest["runs"]] == [RUN_B]  # one page: the older run is not on it
        assert len(newest["runs"][0]["checks"]) == ci.CHECKS_MAX
        found = (await k.ok(sid, "get_task", {"task_id": TASK, "ci_check": "ck-0000000000a1"}))["ci"]
        assert [r["run"] for r in found["runs"]] == [RUN_A]
        assert "before=" in k.hub.queries[-1]

    run(rig, run_body)


def test_a_hub_that_cannot_answer_refuses_the_read(rig: Rig) -> None:
    async def run_body(k: RKit) -> None:
        sid = await k.session(1)
        k.hub.tasks = [task_row(TASK, n=1)]
        path = f"/v1/device/tasks/{TASK}/ci"
        k.hub.raw[path] = (404, {"error": "not_found"})  # a hub of an older version: no route
        assert await k.error(sid, "get_task", {"task_id": TASK, "ci": True}) == "unavailable"
        k.hub.raw[path] = (200, {"events": [], "more": False, "next_before": "x"})
        assert await k.error(sid, "get_task", {"task_id": TASK, "ci": True}) == "unavailable"
        k.hub.raw[path] = (200, {"events": "x", "more": False, "next_before": None})
        assert await k.error(sid, "get_task", {"task_id": TASK, "ci": True}) == "unavailable"
        del k.hub.raw[path]
        assert (await k.ok(sid, "get_task", {"task_id": TASK, "ci": True}))["ci"] == {"runs": [], "unverified": 0}

    run(rig, run_body)


def test_a_body_without_the_contract_s_form_is_left_out() -> None:
    good = {**body("checks", "failed"), "repo": "example-org/example-repo"}
    assert ci.body_of(good) == good
    older = {key: value for key, value in good.items() if key != "tail"}
    assert ci.body_of(older) == {**older, "tail": None}  # an event of a runner before the tail
    for wrong in (
        None,
        {**good, "repo": "x"},
        {**good, "number": 0},
        {**good, "sha": "x"},
        {**good, "check": "A"},
        {**good, "state": "done"},
        {**good, "check_id": "ck-x"},
        {**good, "exit_code": 256},
        {**good, "tail": ""},
        {**good, "tail": "x" * (ci.TAIL_MAX + 1)},
        {key: value for key, value in good.items() if key != "log"},
    ):
        assert ci.body_of(wrong) is None, wrong


def test_a_device_that_is_not_enrolled_refuses_the_read() -> None:
    with pytest.raises(ReadRefused) as refused:
        asyncio.run(ci._page(SimpleNamespace(identity=None), TASK, None))
    assert refused.value is device_api.HUB_UNAVAILABLE


def test_the_state_of_a_run() -> None:
    assert ci._run_state([]) == "running"
    assert ci._run_state([{"state": "passed"}, {"state": "running"}]) == "running"
    assert ci._run_state([{"state": "passed"}, {"state": "superseded"}]) == "failed"
    assert ci._run_state([{"state": "passed"}]) == "passed"
