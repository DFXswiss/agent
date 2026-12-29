"""U-RUN-queries-ci: `get_task` with `ci`, `ci_check`, `ci_run` and `ci_before` (`agent_runner.queries.ci`; ADR-080
clarification of 2026-12-16). The session reads the platform's CI checks of its task - the task's `ci.check` events
newest first, with the failure tail of a red check - from the hub's `GET /v1/device/tasks/{task}/ci`, verified and
opened by this device and passed on in the hub's order; a hub that cannot answer refuses the read. Every answer is
checked against `contracts/mcp/tools/get_task.output.json`."""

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


def test_get_task_with_ci_passes_the_events_on_in_the_hub_s_order(rig: Rig) -> None:
    """The device groups nothing and ranks nothing (KONZEPT E-76): every opened event of the task, newest first, with
    its run and position; an event off the contract is left out and counted."""

    async def run_body(k: RKit) -> None:
        sid = await k.session(1)
        k.hub.tasks = [task_row(TASK, n=1), task_row(TASK_B)]
        check(k, RUN_A, body("checks", "running", check_id="ck-00000000000a"))
        check(k, RUN_A, body("checks", "failed", check_id="ck-00000000000a"))
        older = {
            key: value for key, value in body("lint", "passed", check_id="ck-00000000000b").items() if key != "tail"
        }
        check(k, RUN_A, older)  # an event without the field: tail null
        check(k, RUN_B, body("checks", "passed", sha=SHA_B, check_id="ck-00000000000c"))
        check(k, RUN_B, body("checks", "failed", sha=SHA_B), task=TASK_B)  # another task's check: not asked for
        k.events.add(DEVICE, "ci.check", {"broken": True}, task=TASK, ref=RUN_B, session=SESSION)  # counted
        plain = await k.ok(sid, "get_task", {"task_id": TASK})
        assert "ci" not in plain  # without the input the answer is as before
        found = (await k.ok(sid, "get_task", {"task_id": TASK, "ci": True}))["ci"]
        assert (found["unverified"], found["next_before"]) == (1, None)
        assert [(e["run"], e["check"], e["state"], e["tail"]) for e in found["events"]] == [
            (RUN_B, "checks", "passed", None),
            (RUN_A, "lint", "passed", None),
            (RUN_A, "checks", "failed", TAIL),
            (RUN_A, "checks", "running", None),
        ]
        seqs = [e["seq"] for e in found["events"]]
        assert seqs == sorted(seqs, reverse=True)
        assert k.hub.queries[-1] == f"/v1/device/tasks/{TASK}/ci?limit={ci.PAGE}"
        one = (await k.ok(sid, "get_task", {"task_id": TASK, "ci_check": "ck-00000000000a"}))["ci"]
        assert [(e["check_id"], e["state"]) for e in one["events"]] == [
            ("ck-00000000000a", "failed"),
            ("ck-00000000000a", "running"),
        ]
        none = (await k.ok(sid, "get_task", {"task_id": TASK, "ci_check": "ck-0000000000ff"}))["ci"]
        assert none["events"] == []
        wrongs: tuple[dict[str, Any], ...] = (
            {"ci": "yes"},
            {"ci_check": "ck-1"},
            {"ci_check": 5},
            {"ci_run": "run-1"},
            {"ci_run": None},
            {"ci_before": 0},
            {"ci_before": "5"},
        )
        for wrong in wrongs:
            assert await k.error(sid, "get_task", {"task_id": TASK, **wrong}) == "params_invalid"

    run(rig, run_body)


def test_the_older_pages_and_a_named_check_further_back(rig: Rig) -> None:
    async def run_body(k: RKit) -> None:
        sid = await k.session(1)
        k.hub.tasks = [task_row(TASK, n=1)]
        check(k, RUN_A, body("checks", "failed", check_id="ck-0000000000a1"))
        for n in range(ci.PAGE + 1):  # a later run whose events fill more than a page
            check(k, RUN_B, body(f"c{n}", "passed", sha=SHA_B, check_id=f"ck-{n:012x}"))
        newest = (await k.ok(sid, "get_task", {"task_id": TASK, "ci": True}))["ci"]
        assert len(newest["events"]) == ci.PAGE
        assert {e["run"] for e in newest["events"]} == {RUN_B}  # one page: the older run is not on it
        assert newest["next_before"] is not None
        rest = (await k.ok(sid, "get_task", {"task_id": TASK, "ci_before": newest["next_before"]}))["ci"]
        assert [e["run"] for e in rest["events"]] == [RUN_B, RUN_A]
        assert rest["next_before"] is None
        found = (await k.ok(sid, "get_task", {"task_id": TASK, "ci_check": "ck-0000000000a1"}))["ci"]
        assert [e["run"] for e in found["events"]] == [RUN_A]
        assert "before=" in k.hub.queries[-1]

    run(rig, run_body)


@pytest.mark.parametrize("ignored", [False, True])
def test_a_named_run_is_read_alone(rig: Rig, ignored: bool) -> None:
    """The hub is asked for the run by its `ref`; whatever it answers, an event of another run never passes."""

    async def run_body(k: RKit) -> None:
        sid = await k.session(1)
        k.hub.tasks = [task_row(TASK, n=1)]
        k.hub.ref_ignored = ignored
        check(k, RUN_A, body("checks", "failed", check_id="ck-0000000000a1"))
        for n in range(ci.PAGE - 1):
            check(k, RUN_B, body(f"c{n}", "passed", sha=SHA_B, check_id=f"ck-{n:012x}"))
        found = (await k.ok(sid, "get_task", {"task_id": TASK, "ci_run": RUN_A}))["ci"]
        assert [(e["run"], e["check"], e["tail"]) for e in found["events"]] == [(RUN_A, "checks", TAIL)]
        assert found["unverified"] == (ci.PAGE - 1 if ignored else 0)
        assert k.hub.queries[-1] == f"/v1/device/tasks/{TASK}/ci?limit={ci.PAGE}&ref={RUN_A}"

    run(rig, run_body)


def test_a_named_check_is_looked_for_at_most_pages_max_pages(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci, "PAGES_MAX", 1)

    async def run_body(k: RKit) -> None:
        sid = await k.session(1)
        k.hub.tasks = [task_row(TASK, n=1)]
        check(k, RUN_A, body("checks", "failed", check_id="ck-0000000000a1"))
        for n in range(ci.PAGE):
            check(k, RUN_B, body(f"c{n}", "passed", sha=SHA_B, check_id=f"ck-{n:012x}"))
        found = (await k.ok(sid, "get_task", {"task_id": TASK, "ci_check": "ck-0000000000a1"}))["ci"]
        assert found["events"] == []
        assert found["next_before"] is not None  # the older pages remain: ci_before reads on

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
        empty = (await k.ok(sid, "get_task", {"task_id": TASK, "ci": True}))["ci"]
        assert empty == {"events": [], "next_before": None, "unverified": 0}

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
