"""U-RUN-workvm executors: `workvm.request` and `workvm.release` (13-work-vm.md section 2).

`workvms_for` is replaced by a fake returning None (a device without work VMs) or a recording `WorkVms`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.operations.records import Operation
from agent_runner.sessions.records import LocalSession
from agent_runner.workvm import executors
from agent_runner.workvm.manager import NOT_ENABLED, Waiter

SESSION = cast(LocalSession, SimpleNamespace(id="0192f3a4-0000-7000-8000-00000000000a"))
CONTEXT = SimpleNamespace(name="daemon")
ACTOR = "0192f3a4-0000-7000-8000-0000000000a1"
OPERATION = "0192f3a4-0000-7000-8000-0000000000b1"


def operation_context(params: Mapping[str, Any]) -> OperationContext:
    return OperationContext(
        context=CONTEXT,
        operation=cast(Operation, SimpleNamespace(id=OPERATION, type="workvm.request", actor_id=ACTOR)),
        session=SESSION,
        params=params,
        data={},
        attempt=1,
        env=SimpleNamespace(),
    )


class FakeWorkVms:
    def __init__(self) -> None:
        self.calls: list[tuple[str, LocalSession, dict[str, Any]]] = []
        self.triggered: list[str | None] = []
        self.envs: list[Any] = []
        self.queued: list[str | None] = []

    async def request(
        self, session: LocalSession, params: Mapping[str, Any], *, triggered_by: str | None = None, env: Any = None
    ) -> dict[str, Any]:
        self.calls.append(("request", session, dict(params)))
        self.triggered.append(triggered_by)
        self.envs.append(env)  # the workspace of the session is read through it (ADR-390)
        self.queued.append(Waiter("t").operation_id)  # what a request it puts into the queue names
        return {"workvm_id": "wvm-0a1b2c3d"}

    async def release(self, session: LocalSession, params: Mapping[str, Any]) -> dict[str, Any]:
        self.calls.append(("release", session, dict(params)))
        return {"released": True}


def test_registered_executors() -> None:
    assert {
        "workvm.request": executors.request_workvm,
        "workvm.release": executors.release_workvm,
        "test.run": executors.run_tests,
        "browser.open": executors.open_browser,
        "browser.close": executors.close_browser,
    } == executors.EXECUTORS


def test_without_work_vms_request_fails_and_release_is_a_no_op(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    def none(context: Any) -> None:
        seen.append(context)

    monkeypatch.setattr(executors, "workvms_for", none)
    with pytest.raises(OperationFailed) as caught:
        asyncio.run(executors.request_workvm(operation_context({"cpus": 4})))
    assert (caught.value.code, caught.value.retryable, caught.value.message) == (
        "workvm_unavailable",
        False,
        NOT_ENABLED,
    )
    assert asyncio.run(executors.release_workvm(operation_context({}))) == {"released": False}
    assert seen == [CONTEXT, CONTEXT]


def test_with_work_vms_the_manager_decides(monkeypatch: pytest.MonkeyPatch) -> None:
    workvms = FakeWorkVms()
    monkeypatch.setattr(executors, "workvms_for", lambda context: workvms if context is CONTEXT else None)
    assert asyncio.run(executors.request_workvm(operation_context({"cpus": 8}))) == {"workvm_id": "wvm-0a1b2c3d"}
    assert asyncio.run(executors.release_workvm(operation_context({"scope": "session"}))) == {"released": True}
    assert workvms.calls == [("request", SESSION, {"cpus": 8}), ("release", SESSION, {"scope": "session"})]
    # the VM keeps the operation's acting user as the person who triggered it (ADR-083 section 2)
    assert workvms.triggered == [ACTOR]
    assert workvms.envs == [SimpleNamespace()]  # the operation's environment reads the declaration (ADR-390)
    # its queue request names the operation (a cut sets aside only that one while it waits), and only inside it
    assert (workvms.queued, Waiter("t").operation_id) == ([OPERATION], None)


def test_a_test_run_goes_to_the_test_runs_or_fails_without_work_vms(monkeypatch: pytest.MonkeyPatch) -> None:
    named: list[tuple[str | None, str | None]] = []

    class FakeRuns:
        async def execute(self, ctx: OperationContext) -> dict[str, Any]:
            named.append((Waiter("t").tells, Waiter("t").operation_id))
            return {"run_id": "tr-000000000001", "params": dict(ctx.params)}

    monkeypatch.setattr(executors, "testruns_for", lambda context: None)
    with pytest.raises(OperationFailed) as caught:
        asyncio.run(executors.run_tests(operation_context({"kind": "unit", "command": "x"})))
    assert caught.value.code == "workvm_unavailable"
    monkeypatch.setattr(executors, "testruns_for", lambda context: FakeRuns() if context is CONTEXT else None)
    result = asyncio.run(executors.run_tests(operation_context({"kind": "unit", "command": "x"})))
    assert result == {"run_id": "tr-000000000001", "params": {"kind": "unit", "command": "x"}}
    # its session is told why the test VM waits (VM-ROOM-WAITING), while a cut still sets aside no test run
    assert (named, Waiter("t").tells) == ([(OPERATION, None)], None)


def test_the_browser_operations_go_to_the_browsers_or_fail_without_work_vms(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeBrowsers:
        async def open(self, ctx: OperationContext) -> dict[str, Any]:
            return {"opened": dict(ctx.params)}

        async def close(self, ctx: OperationContext) -> dict[str, Any]:
            return {"closed": True}

    monkeypatch.setattr(executors, "browsers_for", lambda context: None)
    with pytest.raises(OperationFailed) as caught:
        asyncio.run(executors.open_browser(operation_context({})))
    assert caught.value.code == "workvm_unavailable"
    assert asyncio.run(executors.close_browser(operation_context({}))) == {
        "closed": False,
        "browser_id": None,
        "actions": 0,
        "reason": None,
    }
    monkeypatch.setattr(executors, "browsers_for", lambda context: FakeBrowsers() if context is CONTEXT else None)
    assert asyncio.run(executors.open_browser(operation_context({"url": "https://a.test/"}))) == {
        "opened": {"url": "https://a.test/"}
    }
    assert asyncio.run(executors.close_browser(operation_context({}))) == {"closed": True}
