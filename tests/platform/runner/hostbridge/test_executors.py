"""U-RUN-hostbridge (ADR-904 section 4, stage S4a): the executor of `host.exec` and `host.file` relays the attempt to
the hub, which decides the use and holds the request for the owner's laptop bridge, carries out the hub's answer
(`pending`: ask again; `failed`: the operation fails; `ok`: the bridge's sealed answer) and opens that answer only when
it verifies as the task owner's answer to this very operation. Nothing is retried: a host operation runs at most once.

Unit runs against the credential rig's hub (contract-checked `POST /v1/device/host/request`, org `a` with the owner
`alice` and the reader `bob`, the device holding the default workgroup's key) and a real store.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import urlsplit

import pytest

from agent_runner.crypto import event as event_format
from agent_runner.crypto.encoding import b64u_decode, body_json, parse_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log import vectors as v
from agent_runner.hostbridge import answer, executors
from agent_runner.hostbridge.executors import request
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.orgs.book import book_for
from agent_runner.sessions.records import LocalSession
from agent_runner.sync.runtime import runtime

from ..credentials.kit import ALICE, Env, kit_env
from ..loki.kit import ORG, SESSION, TASK, WG, OpEnv
from ..reconcile.rig import PlatformHub, device_keys, pid, scope_key

Json = dict[str, Any]
TARGET = "/v1/device/host/request"
EXEC_RESULT: Json = {
    "exit_code": 0,
    "stdout": "a\nb\n",
    "stderr": "",
    "stdout_bytes": 4,
    "stderr_bytes": 0,
    "truncated": False,
    "timed_out": False,
    "duration_ms": 12,
}
FILE_RESULT: Json = {"action": "read", "path": "~/notes.txt", "bytes": 5, "content": "hello", "encoding": "utf8"}


def serve(hub: PlatformHub, answers: list[tuple[int, Json]]) -> list[Json]:
    """Let the hub answer `POST /v1/device/host/request` with `answers` in order; the request bodies it received."""
    seen: list[Json] = []
    original = hub.route

    def route(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
        if method == "POST" and urlsplit(target).path == TARGET:
            hub.check("api/device-host-request.request.json", body)
            seen.append(body)
            status, found = answers.pop(0)
            if status == 200:
                hub.check("api/device-host-request.response.json", found)
            return status, found
        return original(method, target, body)

    hub.route = route  # type: ignore[method-assign]
    return seen


def answering(hub: PlatformHub, found: Any) -> None:
    """Let the hub answer every request with `found`."""

    def route(method: str, target: str, body: Any) -> tuple[int, Any]:
        return 200, found

    hub.route = route  # type: ignore[method-assign]


def operation(op_type: str = "host.exec", org: str = ORG, params: Json | None = None) -> Any:
    whole = params if params is not None else {"command": "ls"}
    return SimpleNamespace(
        id=uuid7(), task_id=TASK, session_id=SESSION, org_id=org, wg_id=WG, type=op_type, params=whole
    )


def context(env: Env, op_env: OpEnv, params: Json, *, op: Any = None, owner: str | None = ALICE) -> OperationContext:
    found = cast(LocalSession, SimpleNamespace(id=SESSION, task_id=TASK, org_id=ORG, wg_id=WG, owner_id=owner, depth=0))
    return OperationContext(
        context=env.context, operation=op or operation(), session=found, params=params, data={}, attempt=1, env=op_env
    )


def sealed(
    env: Env, op: Any, body: Any, *, author: str = "alice", epoch: int = 1, lh: int | None = None, **header: Any
) -> Json:
    """The bridge's answer as the owner's agent tool seals it (kind `host.answer`, the default workgroup's key)."""
    org = env.world.orgs[next(iter(env.world.orgs))]
    fields = {
        "id": uuid7(),
        "org": op.org_id,
        "scope": "wg",
        "scope_id": op.wg_id,
        "epoch": epoch,
        "author": pid(author),
        "kind": "host.answer",
        "ts": "2026-11-21T12:30:00.000Z",
        "lh": len(org.log.entries) - 1 if lh is None else lh,
        "wg": op.wg_id,
        "task": op.task_id,
        "session": op.session_id,
        "ref": op.id,
        **header,
    }
    head = event_format.new_header(**fields)
    return event_format.seal_event(scope_key("wg", op.wg_id, epoch), head, body_json(body), v.identity(author).sig)


def run(dsn: str, body: Callable[[Env, OpEnv], Awaitable[None]]) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await body(env, OpEnv(env))

    asyncio.run(main())


async def _fails(ctx: OperationContext) -> OperationFailed:
    with pytest.raises(OperationFailed) as failed:
        await request(ctx)
    assert failed.value.retryable is False  # a host operation runs at most once
    return failed.value


def test_the_hub_holds_the_request_and_the_bridges_sealed_answer_is_the_result(store_dsn: str) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        for op_type, result, params in (
            ("host.exec", EXEC_RESULT, {"command": "ls", "wait_seconds": 30}),
            ("host.file", FILE_RESULT, {"action": "read", "path": "~/notes.txt"}),
        ):
            op = operation(op_type, params=params)
            envelope = sealed(env, op, result)
            seen = serve(
                env.hub,
                [
                    (200, {"outcome": "pending"}),
                    (200, {"outcome": "pending"}),
                    (200, {"outcome": "ok", "answer": envelope}),
                ],
            )
            assert await request(context(env, op_env, params, op=op)) == result
            wait = params.get("wait_seconds", 0)
            asked = {"operation_id": op.id, "session_id": SESSION, "attempt": 1, "wait_seconds": wait}
            # the first ask carries the whole parameters sealed by this device (the hub holds them in memory only;
            # the `operation.params` event has their stored form, owner decision of 2026-12-12)
            first = seen[0].pop("params")
            assert seen == [asked] * 3
            header = first["header"]
            assert (header["kind"], header["ref"], header["session"], header["task"]) == (
                executors.PARAMS_KIND,
                op.id,
                SESSION,
                TASK,
            )
            key = scope_key("wg", WG, header["epoch"])
            opened = parse_json(event_format.open_event(key, first, b64u_decode(device_keys().sig_public)))
            assert opened == {"operation_id": op.id, "type": op_type, "params": op.params}
        assert op_env.audits() == []  # the hub audits the use, not the device
        assert "a\nb" not in env.log()

    run(store_dsn, body)


def test_the_hubs_failure_is_the_operations_failure(store_dsn: str) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        message = "The owner's laptop bridge is not connected (last seen never)."
        serve(env.hub, [(200, {"outcome": "failed", "code": "host_offline", "message": message})])
        failed = await _fails(context(env, op_env, {"command": "ls", "wait_seconds": True}))
        assert (failed.code, failed.message) == ("host_offline", message)

    run(store_dsn, body)


@pytest.mark.parametrize(
    "found",
    [
        {"outcome": "failed", "code": "forbidden", "message": "No."},
        {"outcome": "failed", "code": "timeout", "message": ""},
        {"outcome": "failed", "code": "timeout", "message": "a\nb"},
        {"outcome": "failed", "code": "timeout", "message": "x" * 1201},
        {"outcome": "failed", "code": "timeout", "message": 5},
        {"outcome": "later"},
        {},
    ],
)
def test_an_answer_outside_the_contract_is_an_upstream_error(store_dsn: str, found: Json) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        env.hub.route = lambda method, target, body: (200, found)  # type: ignore[method-assign]
        failed = await _fails(context(env, op_env, {"command": "ls"}))
        assert (failed.code, failed.message) == ("upstream_error", executors.BROKEN)

    run(store_dsn, body)


def test_a_hub_that_refuses_or_cannot_be_reached_fails_without_a_retry(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        serve(
            env.hub, [(503, {"error": "unavailable"}), (429, {"error": "rate_limited"}), (404, {"error": "not_found"})]
        )
        for _busy in range(2):
            failed = await _fails(context(env, op_env, {"command": "ls"}))
            assert (failed.code, failed.message) == ("hub_unreachable", executors.UNREACHABLE)
        failed = await _fails(context(env, op_env, {"command": "ls"}))
        assert (failed.code, failed.message) == ("upstream_error", executors.REFUSED.format(code="not_found"))
        env.hub.tamper.insert(0, "bad_signature")  # an answer that does not verify: a transport error
        serve(env.hub, [(200, {"outcome": "pending"})])
        failed = await _fails(context(env, op_env, {"command": "ls"}))
        assert failed.code == "hub_unreachable"
        monkeypatch.setattr(executors, "runtime", lambda _context: None)  # not enrolled (yet)
        failed = await _fails(context(env, op_env, {"command": "ls"}))
        assert failed.code == "hub_unreachable"

    run(store_dsn, body)


def _broken_cases(env: Env, op: Any) -> list[tuple[str, Any]]:
    other = uuid7()
    return [
        ("no mapping", "sealed"),
        ("no header", {"header": {"kind": "host.answer"}, "ct": "", "sig": ""}),
        ("another operation", sealed(env, op, EXEC_RESULT, ref=other)),
        ("another session", sealed(env, op, EXEC_RESULT, session=other)),
        ("another task", sealed(env, op, EXEC_RESULT, task=other)),
        ("another kind", sealed(env, op, EXEC_RESULT, kind="operation.result")),
        ("another member", sealed(env, op, EXEC_RESULT, author="bob")),
        ("unknown author", sealed(env, op, EXEC_RESULT, author="carol")),
        ("a later log", sealed(env, op, EXEC_RESULT, lh=999)),
        ("an epoch the device lacks", sealed(env, op, EXEC_RESULT, epoch=2)),
        ("no result", sealed(env, op, {"exit_code": 0})),
        ("no object", sealed(env, op, ["x"])),
    ]


def test_only_the_task_owners_answer_to_this_operation_is_opened(store_dsn: str) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        op = operation()
        for label, envelope in _broken_cases(env, op):
            answering(env.hub, {"outcome": "ok", "answer": envelope})
            failed = await _fails(context(env, op_env, {"command": "ls"}, op=op))
            assert (failed.code, failed.message) == ("upstream_error", answer.BROKEN), label
        tampered = sealed(env, op, EXEC_RESULT)
        tampered["ct"] = tampered["ct"][:-4] + ("AAAA" if not tampered["ct"].endswith("AAAA") else "BBBB")
        env.hub.route = lambda method, target, body: (200, {"outcome": "ok", "answer": tampered})  # type: ignore[method-assign]
        assert (await _fails(context(env, op_env, {"command": "ls"}, op=op))).message == answer.BROKEN
        # the session's owner unknown on this device, or an organization the device does not hold
        good = sealed(env, op, EXEC_RESULT)
        env.hub.route = lambda method, target, body: (200, {"outcome": "ok", "answer": good})  # type: ignore[method-assign]
        assert (await _fails(context(env, op_env, {"command": "ls"}, op=op, owner=None))).message == answer.BROKEN
        assert (await _fails(context(env, op_env, {"command": "ls"}, op=op, owner=pid("bob")))).message == answer.BROKEN
        assert await request(context(env, op_env, {"command": "ls"}, op=op)) == EXEC_RESULT

    run(store_dsn, body)


def test_an_organization_the_device_does_not_hold_is_not_opened(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        op = operation()
        good = sealed(env, op, EXEC_RESULT)
        env.hub.route = lambda method, target, body: (200, {"outcome": "ok", "answer": good})  # type: ignore[method-assign]
        book = book_for(env.context)
        monkeypatch.setattr(book, "log", lambda org: None)
        assert (await _fails(context(env, op_env, {"command": "ls"}, op=op))).message == answer.BROKEN
        monkeypatch.undo()
        monkeypatch.setattr(answer, "runtime", lambda _context: None)
        assert (await _fails(context(env, op_env, {"command": "ls"}, op=op))).message == answer.BROKEN

    run(store_dsn, body)


class Standing:
    """An organization state as the device holds it, with the author's standing changed: not an active member
    (`active` false: an agent revoked, a member removed) or acting for another user (`acting`)."""

    def __init__(self, real: Any, *, active: bool = True, acting: str | None = None) -> None:
        self.real = real
        self.principals = real.principals
        self.active = active
        self.acting_for = acting

    def member(self, principal: str) -> Any:
        return self.real.member(principal) if self.active else None

    def acting(self, principal: str) -> str:
        return self.acting_for or self.real.acting(principal)


class Shifted:
    """The organization's log with the author's standing at `lh` (`at`) and now (`now`) changed."""

    def __init__(self, log: Any, at: Json, now: Json) -> None:
        self.log, self.at, self.now = log, at, now
        self.head = log.head

    def state_at(self, lh: int) -> Standing:
        return Standing(self.log.state_at(lh), **self.at)

    @property
    def state(self) -> Standing:
        return Standing(self.log.state, **self.now)


@pytest.mark.parametrize(
    ("label", "at", "now"),
    [
        ("an agent revoked after it signed", {}, {"active": False}),
        ("a member removed after signing", {}, {"active": False}),
        ("not yet or no longer active when it signed", {"active": False}, {}),
        ("acting for another user when it signed", {"acting": "bob"}, {}),
        ("acting for another user now", {}, {"acting": "bob"}),
    ],
)
def test_the_author_stands_as_the_owners_at_lh_and_now(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, label: str, at: Json, now: Json
) -> None:
    """Review 2 of #998, defect 6: the author's standing is checked at `lh` and now, each condition on its own - an
    answer whose author changed standing between them is not opened; with the standing unchanged it is."""

    async def body(env: Env, op_env: OpEnv) -> None:
        op = operation()
        good = sealed(env, op, EXEC_RESULT)
        env.hub.route = lambda method, target, body: (200, {"outcome": "ok", "answer": good})  # type: ignore[method-assign]
        book = book_for(env.context)
        original = book.log
        changes = {key: pid(value) if key == "acting" else value for key, value in at.items()}
        later = {key: pid(value) if key == "acting" else value for key, value in now.items()}
        monkeypatch.setattr(book, "log", lambda org: Shifted(original(org), changes, later))
        assert (await _fails(context(env, op_env, {"command": "ls"}, op=op))).message == answer.BROKEN, label
        monkeypatch.setattr(book, "log", lambda org: Shifted(original(org), {}, {}))
        assert await request(context(env, op_env, {"command": "ls"}, op=op)) == EXEC_RESULT

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("op_type", "result", "fits"),
    [
        ("host.exec", EXEC_RESULT, True),
        ("host.exec", {**EXEC_RESULT, "exit_code": None, "timed_out": True}, True),
        ("host.exec", {**EXEC_RESULT, "exit_code": 256}, False),
        ("host.exec", {**EXEC_RESULT, "exit_code": True}, False),
        ("host.exec", {**EXEC_RESULT, "stdout": "x" * 65537}, False),
        ("host.exec", {**EXEC_RESULT, "stderr": 1}, False),
        ("host.exec", {**EXEC_RESULT, "stdout_bytes": -1}, False),
        ("host.exec", {**EXEC_RESULT, "stderr_bytes": "1"}, False),
        ("host.exec", {**EXEC_RESULT, "truncated": 0}, False),
        ("host.exec", {**EXEC_RESULT, "timed_out": None}, False),
        ("host.exec", {**EXEC_RESULT, "duration_ms": 1.5}, False),
        ("host.exec", {**EXEC_RESULT, "extra": 1}, False),
        ("host.exec", [], False),
        ("host.file", FILE_RESULT, True),
        ("host.file", {"action": "write", "path": "/tmp/x", "bytes": 3}, True),
        ("host.file", {**FILE_RESULT, "action": "delete"}, False),
        ("host.file", {**FILE_RESULT, "path": "x" * 1025}, False),
        ("host.file", {**FILE_RESULT, "bytes": 131073}, False),
        ("host.file", {**FILE_RESULT, "content": 5}, False),
        ("host.file", {**FILE_RESULT, "encoding": "latin1"}, False),
        ("host.file", {"action": "read", "path": "/x"}, False),
        ("host.file", {**FILE_RESULT, "command": "ls"}, False),
    ],
)
def test_the_result_must_fit_the_contract(op_type: str, result: Any, fits: bool) -> None:
    assert answer.fits(op_type, result) is fits


PAGE_RESULT: Json = {
    "ok": True,
    "url": "https://example.com/",
    "title": "Example",
    "snapshot": '- link "More" [ref=e1]',
    "truncated": False,
}


@pytest.mark.parametrize(
    ("op_type", "result", "fits"),
    [
        # ADR-904 stage S4b: host.applescript answers the result of host.exec, every host.browser.* the page
        ("host.applescript", EXEC_RESULT, True),
        ("host.applescript", FILE_RESULT, False),
        ("host.browser.navigate", PAGE_RESULT, True),
        ("host.browser.snapshot", {**PAGE_RESULT, "snapshot": None, "truncated": True}, True),
        ("host.browser.click", {**PAGE_RESULT, "ok": False, "error": "no element of that target"}, True),
        ("host.browser.evaluate", {**PAGE_RESULT, "value": "3"}, True),
        ("host.browser.screenshot", {**PAGE_RESULT, "image": {"format": "jpeg", "data": "/9j/4AAQ"}}, True),
        ("host.browser.navigate", {**PAGE_RESULT, "ok": "yes"}, False),
        ("host.browser.navigate", {**PAGE_RESULT, "truncated": None}, False),
        ("host.browser.navigate", {**PAGE_RESULT, "url": "x" * 4097}, False),
        ("host.browser.navigate", {**PAGE_RESULT, "title": 3}, False),
        ("host.browser.navigate", {**PAGE_RESULT, "snapshot": "x" * 60001}, False),
        ("host.browser.navigate", {**PAGE_RESULT, "error": "x" * 501}, False),
        ("host.browser.evaluate", {**PAGE_RESULT, "value": 3}, False),
        ("host.browser.navigate", {**PAGE_RESULT, "cookies": []}, False),
        ("host.browser.navigate", {key: PAGE_RESULT[key] for key in ("ok", "url", "title", "snapshot")}, False),
        ("host.browser.screenshot", {**PAGE_RESULT, "image": None}, False),
        ("host.browser.screenshot", {**PAGE_RESULT, "image": {"format": "gif", "data": "R0lG"}}, False),
        ("host.browser.screenshot", {**PAGE_RESULT, "image": {"format": "png", "data": "not base64!"}}, False),
        ("host.browser.screenshot", {**PAGE_RESULT, "image": {"format": "png", "data": "A" * 160001}}, False),
        ("host.browser.screenshot", {**PAGE_RESULT, "image": {"format": "png", "data": "AA", "x": 1}}, False),
        ("host.browser.click", EXEC_RESULT, False),
    ],
)
def test_the_results_of_stage_s4b_must_fit_the_contract(op_type: str, result: Any, fits: bool) -> None:
    assert answer.fits(op_type, result) is fits


def test_an_applescript_and_a_page_come_back_sealed_like_a_command(store_dsn: str) -> None:
    """Stage S4b adds operations on the same path: the hub holds them, the bridge's sealed answer is opened only as the
    task owner's answer to this operation and only when it fits the type's result."""

    async def body(env: Env, op_env: OpEnv) -> None:
        for op_type, result, params in (
            ("host.applescript", EXEC_RESULT, {"script": "beep", "wait_seconds": 120}),
            ("host.browser.navigate", PAGE_RESULT, {"url": "https://example.com/"}),
        ):
            op = operation(op_type)
            seen = serve(
                env.hub, [(200, {"outcome": "pending"}), (200, {"outcome": "ok", "answer": sealed(env, op, result)})]
            )
            assert await request(context(env, op_env, params, op=op)) == result
            assert seen[0]["wait_seconds"] == params.get("wait_seconds", 0)
        # a page where a command's result belongs (and the other way round) is never opened
        op = operation("host.browser.snapshot")
        answering(env.hub, {"outcome": "ok", "answer": sealed(env, op, EXEC_RESULT)})
        assert (await _fails(context(env, op_env, {}, op=op))).message == answer.BROKEN

    run(store_dsn, body)


def test_the_executors_and_their_types() -> None:
    assert dict.fromkeys(executors.TYPES, request) == executors.EXECUTORS
    assert executors.TYPES[:2] == ("host.exec", "host.file")
    assert {name for name in executors.TYPES if name.startswith("host.browser.")} == {
        f"host.browser.{action}" for action in ("navigate", "snapshot", "click", "type", "evaluate", "screenshot")
    }
    source = inspect.getsource(executors)
    # the parameters go to the hub only sealed by the device (owner decision of 2026-12-12), never in plaintext
    sent = [line.strip() for line in source.splitlines() if 'params"' in line]
    assert sent == [
        'PARAMS_KIND = "host.params"',
        'body={"operation_id": op.id, "type": op.type, "params": dict(op.params)},',
        '"params": await sealed_params(ctx, sync),',
        'body.pop("params", None)  # the hub holds them from the first ask on',
    ]
    assert "retryable=True" not in source


def test_without_a_workgroup_key_nothing_is_asked(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The parameters cannot be sealed while the device holds no key of the workgroup: the operation fails before the
    hub is asked (nothing ran)."""

    async def body(env: Env, op_env: OpEnv) -> None:
        seen = serve(env.hub, [])
        found = runtime(env.context)
        assert found is not None

        async def no_key(_conn: Any, _draft: Any, **_kw: Any) -> None:
            return None

        monkeypatch.setattr(found.pusher.sealer, "seal", no_key)
        failed = await _fails(context(env, op_env, {"command": "ls"}))
        assert (failed.code, failed.message) == ("upstream_error", executors.NO_KEY)
        assert seen == []

    run(store_dsn, body)
