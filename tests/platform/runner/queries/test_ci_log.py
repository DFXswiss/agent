"""U-RUN-queries-ci-log: `get_task` with `ci_log` and `ci_log_offset` (`agent_runner.queries.cilog`; ADR-889, amendment
of 2026-12-29): a session reads the full log of a platform CI check of its task page by page. The hub hands on the page
the device that ran the check sealed; this device verifies and opens it, and a page of another task, read, job or author
never passes. Every answer is checked against `contracts/mcp/tools/get_task.output.json`."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.queries import cilog

from ..reconcile.rig import DEVICE, Rig, pid
from .kit import ORG, TASK, TASK_B, TS, WG, WG_ONE, RKit, run, sealed_event, task_row

JOB = "j-61dda3d0bf5e"
READ = "0193000c-0000-7000-8000-0000000000c1"
PATH = f"/v1/device/workgroups/{WG}/ci-logs/{JOB}"
PAGE = {"job_id": JOB, "offset": 0, "next_offset": 9, "size": 30, "missing": 0, "text": "1 failed\n"}


def answer(state: str, sealed: Any = None) -> tuple[int, dict[str, Any]]:
    return 200, {"id": READ, "state": state, "org_id": ORG, "sealed": sealed}


def sealed(k: RKit, body: dict[str, Any] | None = None, *, author: str = DEVICE, wg: str = WG, **extra: str) -> Any:
    kind = extra.pop("kind", "ci.log")
    place = {"task": TASK, "ref": READ, **extra}
    return sealed_event(
        k.events.spec, author, kind, scope="wg", scope_id=wg, label="page", body=body or PAGE, ts=TS, **place
    )


def test_the_pages_of_the_full_log_of_a_check(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        sid = await k.session(1)
        k.hub.tasks = [task_row(TASK, n=1)]
        k.hub.raw[PATH] = answer("ready", sealed(k))
        found = await k.ok(sid, "get_task", {"task_id": TASK, "ci_log": JOB})
        assert found["ci_log"] == {"state": "ready", **PAGE}
        assert "ci" not in found
        assert k.hub.queries[-1] == f"{PATH}?offset=0"
        last = {**PAGE, "offset": 9, "next_offset": None, "text": "ERROR: coverage\n12345"}
        k.hub.raw[PATH] = answer("ready", sealed(k, last))
        found = await k.ok(sid, "get_task", {"task_id": TASK, "ci_log": JOB, "ci_log_offset": 9})
        assert found["ci_log"]["text"] == last["text"]
        assert k.hub.queries[-1] == f"{PATH}?offset=9"
        wrongs: tuple[dict[str, Any], ...] = (
            {"ci_log": "ck-61dda3d0bf5e"},
            {"ci_log": JOB, "ci_log_offset": -1},
            {"ci_log": JOB, "ci_log_offset": "0"},
            {"ci_log": JOB, "ci_log_offset": True},
            {"ci_log": JOB, "ci_log_offset": cilog.OFFSET_MAX + 1},
            {"ci_log_offset": 0},
        )
        for wrong in wrongs:
            assert await k.error(sid, "get_task", {"task_id": TASK, **wrong}) == "params_invalid", wrong

    run(rig, body)


def test_a_state_without_a_page_is_passed_on(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cilog, "WAIT_S", 0.05)
    monkeypatch.setattr(cilog, "STEP_S", 0.01)

    async def body(k: RKit) -> None:
        sid = await k.session(1)
        k.hub.tasks = [task_row(TASK, n=1)]
        for state in ("asked", "not_kept", "no_answer"):
            k.hub.raw[PATH] = answer(state)
            found = (await k.ok(sid, "get_task", {"task_id": TASK, "ci_log": JOB, "ci_log_offset": 5}))["ci_log"]
            assert found == {
                "state": state,
                "job_id": JOB,
                "offset": 5,
                "next_offset": None,
                "size": None,
                "missing": None,
                "text": None,
            }
        for refused in ((404, {"error": "not_found"}), (200, {"id": READ, "state": "new"}), (200, {"state": "asked"})):
            k.hub.raw[PATH] = refused
            assert await k.error(sid, "get_task", {"task_id": TASK, "ci_log": JOB}) == "unavailable", refused

    run(rig, body)


def test_a_page_that_is_not_this_task_s_or_not_by_a_device_never_passes(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        sid = await k.session(1)
        k.hub.tasks = [task_row(TASK, n=1), task_row(TASK_B)]
        good = sealed(k)
        wrongs = {
            "another task": sealed(k, task=TASK_B),
            "another read": sealed(k, ref=pid("another/read")),
            "another kind": sealed(k, kind="ci.check"),
            "another workgroup": sealed(k, wg=WG_ONE),
            "a person": sealed(k, author="alice"),
            "a device of another workgroup": sealed(k, author="odev"),
            "another job": sealed(k, {**PAGE, "job_id": "j-000000000000"}),
            "another page": sealed(k, {**PAGE, "offset": 9, "next_offset": 18}),
            "a changed text": {**good, "ct": sealed(k, {**PAGE, "text": "0 failed\n"})["ct"]},
            "no envelope": None,
        }
        for name, wrong in wrongs.items():
            k.hub.raw[PATH] = answer("ready", wrong)
            assert await k.error(sid, "get_task", {"task_id": TASK, "ci_log": JOB}) == "unavailable", name

    run(rig, body)
