"""U-RUN-operations: the pipeline "register-then-execute" with a contract-checking hub, fake executors and the rig's
fake clock (05-runner.md section 12, 03-api.md sections 8.3, 9, 12; ADR-012).

Every registration is validated against `api/device-operations.request.json` and every decision against the response
schema; every outbox item against `outbox/<kind>.json` when it is pushed.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.contexts import env as context_env
from agent_runner.crypto.ids import uuid7
from agent_runner.github import pulls, rights
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.operations import contentfree, drain, records, review_record, test_vm
from agent_runner.operations import pipeline as pipeline_module
from agent_runner.operations.extensions import (
    CheckFailed,
    OperationContext,
    OperationFailed,
    PrecheckRequest,
    PrecheckResult,
)
from agent_runner.operations.failures import HUB_REASONS
from agent_runner.operations.pipeline import Pipeline

from ..reconcile.rig import Rig
from ..sessions.kit import OWNER, TASK, WG
from .kit import OKit, ok, run, setup

REPO = "example-org/example-repo"
SHA = "c" * 40


async def comment_kit(env: Any, **kw: Any) -> tuple[OKit, list[OperationContext]]:
    calls: list[OperationContext] = []

    async def comment(ctx: OperationContext) -> dict[str, Any]:
        calls.append(ctx)
        return {"comment_id": 11, "url": "https://github.com/example-org/example-repo/pull/7#c11"}

    executors = {"github.comment": comment, "task.set_title": ok, **kw.pop("executors", {})}
    found = await setup(env, executors=executors, **kw)
    await found.settings([REPO])
    await found.connect()
    return found, calls


def test_set_title_writes_a_task_meta_event_then_the_result_and_the_transition(rig: Rig) -> None:
    async def body(env: Any) -> None:
        from agent_runner.operations.executors import EXECUTORS  # noqa: PLC0415

        ok_kit = await setup(env, executors=EXECUTORS)
        sid = await ok_kit.session()
        op = await ok_kit.run(sid, "task.set_title", {"title": "Fix the login"})
        assert (op.state, op.error_code, op.attempt) == ("succeeded", None, 1)
        assert op.answer == {"operation_id": op.id, "status": "succeeded", "result": {}}
        assert ok_kit.answers() == [op.answer]
        assert op.answered_at is not None
        # registration: passed, no dedupe slot for task.set_title, the params event carries the request
        (registration,) = ok_kit.hub.requests
        assert registration["local_check"] == "passed"
        assert registration["dedupe"] is None
        assert registration["type"] == "task.set_title"
        assert registration["requested_at"] == "2026-11-21T12:00:01.000Z"
        header, params = ok_kit.hub.params_event()
        assert (header["kind"], header["ref"], header["task"], header["session"]) == (
            "operation.params",
            op.id,
            TASK,
            sid,
        )
        assert params == {"operation_id": op.id, "type": "task.set_title", "params": {"title": "Fix the login"}}
        # outbox: executing, the task.meta event, the result event, then the transition (result before transition)
        items = await ok_kit.outbox()
        kinds = [(kind, b.get("state") or b.get("header", {}).get("kind")) for kind, b in items]
        assert kinds == [
            ("operation_transition", "executing"),
            ("event", "task.meta"),
            ("event", "operation.result"),
            ("operation_transition", "succeeded"),
        ]
        meta, result, final = items[1][1], items[2][1], items[3][1]
        assert meta["header"]["session"] == ""
        assert meta["header"]["ref"] == ""
        assert meta["header"]["task"] == TASK
        assert meta["body"] == {"title": "Fix the login"}
        assert result["body"] == {"operation_id": op.id, "status": "succeeded", "result": {}}
        assert result["header"]["ref"] == op.id
        assert final["result_event_id"] == result["header"]["id"] == op.result_event_id
        # the pushed items pass the hub's contract checks and the device-signed events open
        pushed = await ok_kit.kit.pushed_events()
        assert [h["kind"] for h, _ in pushed] == ["task.meta", "operation.result"]
        assert ok_kit.notified == []

    run(rig, body)


def test_a_comment_registers_a_dedupe_tag_and_returns_the_executor_result(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, calls = await comment_kit(env)
        sid = await kit_.session()
        params = {"repo": "Example-Org/Example-Repo", "number": 7, "body": "Looks good."}
        op = await kit_.run(sid, "github.comment", params)
        assert op.state == "succeeded"
        assert op.result == {"comment_id": 11, "url": "https://github.com/example-org/example-repo/pull/7#c11"}
        (registration,) = kit_.hub.requests
        assert registration["dedupe"]["epoch"] == 1
        assert len(registration["dedupe"]["tag"]) == 43
        assert op.dedupe_tag is None or op.dedupe_tag == registration["dedupe"]["tag"]
        (ctx,) = calls
        assert (ctx.attempt, ctx.params, ctx.data, ctx.session.id) == (1, params, {}, sid)
        # the same comment again gives the same tag (normalised repository)
        await kit_.run(sid, "github.comment", {**params, "repo": REPO})
        assert kit_.hub.requests[1]["dedupe"] == registration["dedupe"]

    run(rig, body)


def test_formal_check_failures_are_registered_as_rejected_with_their_code(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, calls = await comment_kit(env)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "rejected", "error_code": "repo_not_allowed"})
        op = await kit_.run(sid, "github.comment", {"repo": "other/repo", "number": 7, "body": "x"})
        assert (op.state, op.error_code) == ("rejected", "repo_not_allowed")
        (registration,) = kit_.hub.requests
        assert registration["local_check"] == "rejected"
        assert registration["error_code"] == "repo_not_allowed"
        assert registration["dedupe"] is None
        assert op.answer == {
            "operation_id": op.id,
            "status": "rejected",
            "error": {"code": "repo_not_allowed", "message": "The repository is not allowed for this workgroup."},
        }
        assert kit_.answers() == [op.answer]
        assert calls == []
        # the error result as an event (03 §9 "every operation has a result"); no transition: the hub decided
        ((kind, event),) = await kit_.outbox()
        assert kind == "event"
        error = op.answer["error"]
        assert event["body"] == {"operation_id": op.id, "status": "rejected", "connection_of": OWNER, "error": error}
        assert op.result_event_id == event["header"]["id"]
        await kit_.kit.pushed_events()

    run(rig, body)


def test_params_invalid_answers_carry_the_pointers(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        op = await kit_.run(sid, "github.comment", {"repo": REPO, "number": True, "body": "x"})
        assert op.answer is not None
        assert op.answer["error"]["pointers"] == ["/params/number"]
        assert op.checked == {"error": op.answer["error"]}

    run(rig, body)


def test_a_guest_rejection_is_binding_and_not_answered_again(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, calls = await comment_kit(env)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "rejected", "error_code": "unknown_type"})
        error = {"code": "unknown_type", "message": "The operation type is not known."}
        op = await kit_.run(sid, "Run Tests; rm -rf /", {"cmd": "rm -rf /"}, rejected=error)
        assert (op.state, op.error_code) == ("rejected", "unknown_type")
        (registration,) = kit_.hub.requests
        assert registration["type"] == "invalid.type"
        assert (registration["local_check"], registration["error_code"]) == ("rejected", "unknown_type")
        _, params = kit_.hub.params_event()
        assert params["type"] == "Run Tests; rm -rf /"
        assert params["params"] == {"cmd": "rm -rf /"}
        assert kit_.answers() == []
        assert op.answered_at is not None
        assert calls == []

    run(rig, body)


def test_a_guest_rejection_of_a_type_that_passes_the_runner_stays_rejected(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, calls = await comment_kit(env)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        params = {"repo": REPO, "number": 7, "body": "fine"}
        op = await kit_.run(sid, "github.comment", params, rejected={"code": "params_invalid", "pointers": ["/params"]})
        assert op.state == "rejected"
        assert calls == []
        assert kit_.hub.requests[0]["error_code"] == "params_invalid"

    run(rig, body)


def test_a_known_type_without_an_executor_is_unknown_on_this_device(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "rejected", "error_code": "unknown_type"})
        op = await kit_.run(sid, "github.get_pull_request", {"repo": REPO, "number": 1})
        assert op.state == "rejected"
        assert op.answer is not None
        assert op.answer["error"]["message"] == "The operation type is not enabled on this device."

    run(rig, body)


def test_denied_by_the_hub_is_answered_with_the_hub_code(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, calls = await comment_kit(env)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "denied", "error_code": "rights_denied"})
        op = await kit_.run(sid, "task.set_title", {"title": "x"})
        assert (op.state, op.error_code) == ("denied", "rights_denied")
        # the hub answers its code only; the runner names the reason (`failures.hub_reason`, #1145)
        error = {"code": "rights_denied", "message": HUB_REASONS["rights_denied"]}
        assert op.answer == {"operation_id": op.id, "status": "denied", "error": error}
        assert calls == []

    run(rig, body)


def test_a_hub_rejection_of_a_passed_request_uses_the_hub_code(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "rejected", "error_code": "limit_exceeded"})
        op = await kit_.run(sid, "task.set_title", {"title": "x"})
        error = {"code": "limit_exceeded", "message": HUB_REASONS["limit_exceeded"]}
        assert op.answer == {"operation_id": op.id, "status": "rejected", "error": error}

    run(rig, body)


def test_retryable_failures_are_retried_with_2_8_30_seconds_then_fail_retryable(rig: Rig) -> None:
    async def body(env: Any) -> None:
        attempts: list[int] = []

        async def flaky(ctx: OperationContext) -> dict[str, Any]:
            attempts.append(ctx.attempt)
            raise OperationFailed("upstream_error", retryable=True, message="GitHub answered 502.")

        kit_, _ = await comment_kit(env, executors={"github.comment": flaky})
        sid = await kit_.session()
        start = len(env.clock.sleeps)
        op = await kit_.run(sid, "github.comment", {"repo": REPO, "number": 7, "body": "x"})
        assert attempts == [1, 2, 3, 4]
        assert env.clock.sleeps[start:] == [2.0, 8.0, 30.0]
        assert (op.state, op.error_code, op.retryable, op.attempt) == ("failed", "upstream_error", True, 4)
        error = {"code": "upstream_error", "retryable": True, "message": "GitHub answered 502."}
        assert op.answer == {"operation_id": op.id, "status": "failed", "error": error}
        items = await kit_.outbox()
        assert [(k, b.get("state")) for k, b in items if k == "operation_transition"] == [
            ("operation_transition", "executing"),
            ("operation_transition", "failed"),
        ]
        final = items[-1][1]
        assert (final["error_code"], final["retryable"]) == ("upstream_error", True)
        # the executor ran with the task owner's connection (ADR-636): the result event names it, and it carries the
        # operation's dedupe tag
        assert op.dedupe_tag == kit_.hub.requests[0]["dedupe"]["tag"]
        assert items[-2][1]["body"] == {
            "operation_id": op.id,
            "status": "failed",
            "connection_of": OWNER,
            "dedupe_tag": op.dedupe_tag,
            "error": error,
        }
        await kit_.kit.pushed_events()  # contract-valid

    run(rig, body)


def test_a_retry_succeeds_and_honours_retry_after(rig: Rig) -> None:
    async def body(env: Any) -> None:
        failures = [OperationFailed("upstream_error", retryable=True, retry_after=12.0)]

        async def once(ctx: OperationContext) -> dict[str, Any]:
            if failures:
                raise failures.pop(0)
            return {"comment_id": 1, "url": "https://github.com/x/y/pull/1#c1"}

        kit_, _ = await comment_kit(env, executors={"github.comment": once})
        sid = await kit_.session()
        start = len(env.clock.sleeps)
        op = await kit_.run(sid, "github.comment", {"repo": REPO, "number": 7, "body": "x"})
        assert env.clock.sleeps[start:] == [12.0]
        assert (op.state, op.attempt) == ("succeeded", 2)

    run(rig, body)


def test_a_retry_after_beyond_a_minute_ends_the_retries(rig: Rig) -> None:
    async def body(env: Any) -> None:
        async def limited(ctx: OperationContext) -> dict[str, Any]:
            raise OperationFailed("upstream_error", retryable=True, retry_after=3600.0)

        kit_, _ = await comment_kit(env, executors={"github.comment": limited})
        sid = await kit_.session()
        op = await kit_.run(sid, "github.comment", {"repo": REPO, "number": 7, "body": "x"})
        assert (op.state, op.retryable, op.attempt) == ("failed", True, 1)

    run(rig, body)


def test_non_retryable_failures_and_crashing_executors_end_at_once(rig: Rig) -> None:
    async def body(env: Any) -> None:
        async def exists(ctx: OperationContext) -> dict[str, Any]:
            raise OperationFailed("branch_exists")

        async def crash(ctx: OperationContext) -> dict[str, Any]:
            raise RuntimeError("bug")

        async def wrong(ctx: OperationContext) -> Any:
            return ["not", "an", "object"]

        executors = {"github.create_branch": exists, "github.comment": crash, "task.set_title": wrong}
        kit_, _ = await comment_kit(env, executors=executors)
        sid = await kit_.session()
        op = await kit_.run(sid, "github.create_branch", {"repo": REPO, "branch": "feature/x", "from": "main"})
        assert (op.state, op.error_code, op.retryable, op.attempt) == ("failed", "branch_exists", False, 1)
        op = await kit_.run(sid, "github.comment", {"repo": REPO, "number": 7, "body": "x"})
        assert (op.state, op.error_code, op.retryable) == ("failed", "upstream_error", False)
        assert any("executor_failed" in line and "RuntimeError" in line for line in kit_.lines)
        op = await kit_.run(sid, "task.set_title", {"title": "x"})
        assert (op.state, op.error_code) == ("failed", "upstream_error")

    run(rig, body)


def test_an_existing_pull_request_succeeds_and_is_answered_as_duplicate(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pr = {"number": 5, "url": "https://github.com/example-org/example-repo/pull/5", "id": 99, "draft": True}

        async def existing(ctx: OperationContext) -> dict[str, Any]:
            assert ctx.params["draft"] is True  # the settings' default
            return {**pr, "existing": True}

        kit_, _ = await comment_kit(env, executors={"github.create_pull_request": existing})
        sid = await kit_.session()
        params = {"repo": REPO, "head": "refs/heads/feature/x", "base": "main", "title": "Fix"}
        op = await kit_.run(sid, "github.create_pull_request", params)
        assert op.state == "succeeded"
        assert op.answer == {"operation_id": op.id, "status": "duplicate", "result": {**pr, "existing": True}}
        assert op.checked is not None
        assert op.checked["params"]["head"] == "feature/x"

    run(rig, body)


def test_the_end_of_an_operation_decides_who_opened_what_another_session_found(rig: Rig) -> None:
    """A session's find waits for what another session sent; the end of that session's operation decides it in the
    pipeline itself, and the rounds that tell the hub are woken."""

    async def body(env: Any) -> None:
        async def existing(_ctx: OperationContext) -> dict[str, Any]:
            return {"number": 5, "url": f"https://github.com/{REPO}/pull/5", "id": 99, "draft": True, "existing": True}

        kit_, _ = await comment_kit(env, executors={"github.create_pull_request": existing})
        sid = await kit_.session()
        params = {"repo": REPO, "head": "feature/x", "base": "main", "title": "Fix"}
        found = await kit_.run(sid, "github.create_pull_request", params)
        post = uuid7()
        async with env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.creation_post (id, operation_id, session_id, repo, head, base, sent_at, ended_at,"
                " outcome) VALUES (%s, %s, %s, 'r', 'h', 'main', now(), now(), 'refused')",
                (post, uuid7(), uuid7()),
            )
            await conn.execute(
                "UPDATE runner.operation SET result = result || jsonb_build_object('undecided_by', jsonb_build_array("
                "%s::text)) WHERE id = %s",
                (post, found.id),
            )
        rounds = SimpleNamespace(involved=asyncio.Event(), wake=asyncio.Event())
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(context_env, "existing", lambda _context: rounds)
            await kit_.run(sid, "github.create_pull_request", {**params, "head": "feature/y"})
        async with env.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT result ? 'existing' OR result ? 'undecided_by' FROM runner.operation WHERE id = %s", (found.id,)
            )
            assert await cur.fetchone() == (False,)
        assert (rounds.involved.is_set(), rounds.wake.is_set()) == (True, True)

    run(rig, body)


def test_a_second_creation_of_one_pull_request_is_kept_as_a_find_of_it(rig: Rig) -> None:
    """Two operations of a session both claim pull request 5, as two finds decided apart do: the second one's result
    is stored as a find of the first in the same transaction, and its answer is the one it gave."""

    async def body(env: Any) -> None:
        pr = {"number": 5, "url": f"https://github.com/{REPO}/pull/5", "id": 99, "draft": True}

        async def claimed(_ctx: OperationContext) -> dict[str, Any]:
            return dict(pr)

        kit_, _ = await comment_kit(env, executors={"github.create_pull_request": claimed})
        sid = await kit_.session()
        params = {"repo": REPO, "head": "feature/x", "base": "main", "title": "Fix"}
        kept = []
        for head in ("feature/x", "feature/y"):
            op = await kit_.run(sid, "github.create_pull_request", {**params, "head": head})
            assert op.answer == {"operation_id": op.id, "status": "succeeded", "result": pr}
            async with env.pool.connection() as conn:
                cur = await conn.execute("SELECT result ? 'existing' FROM runner.operation WHERE id = %s", (op.id,))
                kept.append(await cur.fetchone())
        assert kept == [(False,), (True,)]

    run(rig, body)


PAGE_PREFIX = f"https://agent.example.org/github/{REPO}/pull/"


class PullsClient:
    """A GitHub client double of the creation executor (`pulls.create_pull_request`): no open pull request of the
    head, the created pull request 5, and every request recorded."""

    account = 77

    def __init__(self) -> None:
        self.seen: list[tuple[str, str, Any]] = []

    async def request(self, method: str, path: str, *, body: Any = None, params: Any = None) -> Any:
        self.seen.append((method, path, body))
        if method == "GET":
            return SimpleNamespace(data=[])
        pull = {"number": 5, "html_url": f"https://github.com/{REPO}/pull/5", "id": 99, "draft": True}
        return SimpleNamespace(data=pull)


ABSENT = object()
"""The hub's device state names no `limits.pull_page_link` (`page_kit`)."""


async def page_kit(env: Any, api: int, switch: object = True) -> tuple[OKit, PullsClient]:
    """The pipeline with the real creation executor over `PullsClient`, towards a hub of `limits.api` `api` that
    publishes its switch `pull_page_link` as `switch` (`ABSENT`: not at all) and whose answer names the page address for
    a registration that names its repository (PR-2279)."""
    client = PullsClient()

    async def create(ctx: OperationContext) -> dict[str, Any]:
        return await pulls.create_pull_request(ctx, client)  # type: ignore[arg-type]

    kit_, _ = await comment_kit(env, executors={"github.create_pull_request": create})
    limits: dict[str, Any] = {"api": api}
    if switch is not ABSENT:
        limits["pull_page_link"] = switch
    kit_.pipeline.env.desired = {"limits": limits}
    kit_.hub.decider = lambda body: (
        {"state": "accepted", "pull_page": {"prefix": PAGE_PREFIX}} if "pull_page" in body else None
    )
    return kit_, client


PAGE_PARAMS = {"repo": REPO, "head": "refs/heads/feature/x", "base": "main", "title": "Fix", "body": "EN:\nOne."}


@pytest.mark.parametrize("api", [test_vm.HUB_API - 1, test_vm.HUB_API])
def test_a_test_run_says_whether_its_command_runs(rig: Rig, api: int) -> None:
    """ADR-4759: the step to `executing` says that the test waits for its VM, and the start of its command that it runs;
    another type says nothing of it, and an older hub gets the items as before."""

    async def body(env: Any) -> None:
        async def tested(ctx: OperationContext) -> dict[str, Any]:
            await kit_.pipeline.test_vm(ctx.operation.id, test_vm.RUNNING)
            return {}

        kit_, _ = await comment_kit(env, executors={"test.run": tested})
        kit_.pipeline.env.desired = {"limits": {"api": api}}
        sid = await kit_.session()
        await kit_.run(sid, "test.run", {"kind": "unit", "command": "pytest"})
        await kit_.run(sid, "task.set_title", {"title": "x"})
        steps = [
            body.get("test_vm")
            for kind, body in await kit_.outbox()
            if kind == "operation_transition" and body["state"] == "executing"
        ]
        assert steps == (["waiting", "running", None] if api == test_vm.HUB_API else [None, None])

    run(rig, body)


@pytest.mark.parametrize("api", [rights.HUB_API - 1, rights.HUB_API])
def test_a_reading_operation_names_what_it_reads(rig: Rig, api: int) -> None:
    """ADR-2032 S9: the hub's mirror answers the operation for that alone; an older hub gets the registration as
    before."""

    async def body(env: Any) -> None:
        async def read(_ctx: OperationContext) -> dict[str, Any]:
            return {}

        kit_, _ = await comment_kit(env, executors={"github.list_reviews": read})
        kit_.pipeline.env.desired = {"limits": {"api": api}}
        sid = await kit_.session()
        await kit_.run(sid, "github.list_reviews", {"repo": REPO, "number": 7})
        named = {"mirror_target": rights.target(REPO, "number", 7)} if api == rights.HUB_API else {}
        assert {key: value for key, value in kit_.hub.requests[0].items() if key == "mirror_target"} == named

    run(rig, body)


@pytest.mark.parametrize("api", [review_record.HUB_READ - 1, review_record.HUB_READ])
def test_a_verdict_with_a_record_names_the_tasks_newest_read_of_the_pull_request(rig: Rig, api: int) -> None:
    """ADR-4405: the hub takes a head the session's task read on GitHub after its own last read; without a read the
    registration asks for the details alone, and an older hub gets it as before."""

    async def body(env: Any) -> None:
        heads = iter(("a" * 40, "b" * 40, SHA.upper()))

        async def read(_ctx: OperationContext) -> dict[str, Any]:
            return {"head": {"sha": next(heads)}}

        kit_, _ = await comment_kit(env, executors={"github.get_pull_request": read, "review.verdict": ok})
        kit_.pipeline.env.desired = {"limits": {"api": api}}
        sid = await kit_.session()
        record = {"run": 1, "passes": 1, "models": ["model-a"], "findings": []}
        verdict = {"repo": REPO, "number": 7, "head_sha": SHA, "outcome": "passed", "summary": "Clean."}
        await kit_.run(sid, "review.verdict", {**verdict, "record": record})
        await kit_.run(sid, "github.get_pull_request", {"repo": REPO, "number": 7})
        await kit_.run(sid, "github.get_pull_request", {"repo": REPO.upper(), "number": 8})
        newest = await kit_.run(sid, "github.get_pull_request", {"repo": REPO, "number": 7})
        await kit_.run(sid, "review.verdict", {**verdict, "summary": "Clean again.", "record": record})
        told = [
            {name: body["review_record"][name] for name in ("details", "read") if name in body["review_record"]}
            for body in kit_.hub.requests
            if body["type"] == "review.verdict"
        ]
        read_of = {"operation_id": newest.id, "head_sha": SHA}
        assert told == ([{"details": True}, {"details": True, "read": read_of}] if api == 21 else [{}, {}])

    run(rig, body)


def test_a_verdict_refused_before_its_read_was_reported_asks_to_repeat_it_later(rig: Rig) -> None:
    """A verdict the hub refuses with `not_reviewer` is told to read the pull request only while no operation of the
    task on it is on its way to the hub; else the same verdict is given again later. The registration of the read
    decides: none, `pending`, or `done` only after the verdict was asked for. Another reason keeps its own sentence."""

    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env, executors={"github.get_pull_request": ok, "review.verdict": ok})
        kit_.pipeline.env.desired = {"limits": {"api": review_record.HUB_READ}}
        sid = await kit_.session()
        record = {"run": 1, "passes": 1, "models": ["model-a"], "findings": []}
        verdict = {"repo": REPO, "number": 7, "head_sha": SHA, "outcome": "passed", "summary": "Clean."}

        async def told(reason: str = "not_reviewer") -> str:
            answer = {"refused": reason}
            refused: dict[str, Any] = {"state": "rejected", "error_code": "params_invalid", "review_record": answer}
            kit_.hub.decisions.append(refused)
            op = await kit_.run(sid, "review.verdict", {**verdict, "record": record})
            assert (op.state, op.error_code) == ("rejected", "params_invalid")
            assert op.answer is not None
            assert op.answer["error"]["code"] == "params_invalid"
            return str(op.answer["error"]["message"])

        async def registered(op_id: str, state: str | None, age: int = 0) -> None:
            async with env.pool.connection() as conn:
                await conn.execute("DELETE FROM runner.context_pr_involvement WHERE operation_id = %s", (op_id,))
                if state is not None:
                    await conn.execute(
                        "INSERT INTO runner.context_pr_involvement (operation_id, state, updated_at)"
                        " VALUES (%s, %s, now() - make_interval(secs => %s))",
                        (op_id, state, age),
                    )

        unlinked, later = review_record.message("not_reviewer"), review_record.unreported()
        await kit_.run(sid, "github.get_pull_request", {"repo": REPO, "number": 8})
        assert await told() == unlinked  # only another pull request was read
        read = await kit_.run(sid, "github.get_pull_request", {"repo": REPO.upper(), "number": 7})
        await registered(read.id, None)
        assert await told() == later
        assert await told("no_change_yet") == review_record.message("no_change_yet")
        for state, age, expected in (
            ("pending", 3600, later),
            ("done", -3600, later),  # reported after the verdict was asked for
            ("done", 3600, unlinked),
            ("skipped", 3600, unlinked),
            ("refused", 3600, unlinked),
        ):
            await registered(read.id, state, age)
            assert await told() == expected, (state, age)

    run(rig, body)


def test_a_hub_of_limits_api_11_answers_the_page_address_and_the_creation_writes_it_first(rig: Rig) -> None:
    """PR-2279: the registration names the repository, the hub's answer is kept with the checks, and the creation
    writes the text a second time with the page address first."""

    async def body(env: Any) -> None:
        kit_, client = await page_kit(env, 11)
        sid = await kit_.session()
        op = await kit_.run(sid, "github.create_pull_request", dict(PAGE_PARAMS))
        assert op.state == "succeeded"
        assert kit_.hub.requests[0]["pull_page"] == {"repo": REPO}
        assert op.checked is not None
        assert op.checked["pull_page"] == PAGE_PREFIX
        assert [(method, path) for method, path, _ in client.seen] == [
            ("GET", f"/repos/{REPO}/pulls"),
            ("POST", f"/repos/{REPO}/pulls"),
            ("PATCH", f"/repos/{REPO}/pulls/5"),
        ]
        assert client.seen[1][2]["body"] == "EN:\nOne."
        assert client.seen[2][2] == {"body": f"{PAGE_PREFIX}5\n\nEN:\nOne."}

    run(rig, body)


@pytest.mark.parametrize(
    ("api", "switch"),
    [(10, True), (11, False), (11, ABSENT), (11, "true")],
    ids=["below_api_11", "switch_off", "switch_absent", "switch_not_exactly_true"],
)
def test_without_api_11_and_the_published_switch_no_fact_is_sent_and_the_creation_is_one_write(
    rig: Rig, api: int, switch: object
) -> None:
    """Review 2 of a874790: below `limits.api` 11, and at 11 while the hub does not publish `pull_page_link` exactly
    true, the registration names no repository: the request is the one it was before the feature."""

    async def body(env: Any) -> None:
        kit_, client = await page_kit(env, api, switch)
        sid = await kit_.session()
        op = await kit_.run(sid, "github.create_pull_request", dict(PAGE_PARAMS))
        assert op.state == "succeeded"
        assert "pull_page" not in kit_.hub.requests[0]
        assert op.checked is not None
        assert "pull_page" not in op.checked
        assert [method for method, _path, _body in client.seen] == ["GET", "POST"]

    run(rig, body)


def test_a_result_too_large_for_an_event_fails_size_exceeded(rig: Rig) -> None:
    async def body(env: Any) -> None:
        async def huge(ctx: OperationContext) -> dict[str, Any]:
            return {"blob": "x" * 300_000}

        kit_, _ = await comment_kit(env, executors={"task.set_title": huge})
        sid = await kit_.session()
        op = await kit_.run(sid, "task.set_title", {"title": "x"})
        assert (op.state, op.error_code) == ("failed", "size_exceeded")

    run(rig, body)


def test_parameters_too_large_for_the_params_event_are_left_out_of_it(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        op = await kit_.run(sid, "github.comment", {"repo": REPO, "number": 7, "body": "x" * 300_000})
        # the body is too long (params_invalid) and too large for the event: the code stays, the params are left out
        registration = kit_.hub.requests[0]
        assert (registration["local_check"], registration["error_code"]) == ("rejected", "params_invalid")
        _, params = kit_.hub.params_event()
        assert params["params"] == {}
        assert op.state == "rejected"

    run(rig, body)


def test_a_huge_but_valid_request_is_rejected_size_exceeded(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, calls = await comment_kit(env)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "rejected", "error_code": "size_exceeded"})
        op = await kit_.run(sid, "github.comment", {"repo": REPO, "number": 7, "body": "\U0001f600" * 65_536})
        assert kit_.hub.requests[0]["error_code"] == "size_exceeded"
        assert op.answer is not None
        assert op.answer["error"]["code"] == "size_exceeded"
        assert op.checked == {"error": op.answer["error"]}
        assert calls == []

    run(rig, body)


def test_prechecks_add_dedupe_fields_and_data_for_the_executor(rig: Rig) -> None:
    async def body(env: Any) -> None:
        seen: list[PrecheckRequest] = []

        async def resolve(request: PrecheckRequest) -> PrecheckResult:
            seen.append(request)
            return PrecheckResult(dedupe={"ref": SHA}, data={"sha": SHA})

        async def checkout(ctx: OperationContext) -> dict[str, Any]:
            assert ctx.data == {"sha": SHA}
            return {"repo": REPO, "commit_sha": SHA, "dir": "repos/example-org/example-repo", "files": 1, "bytes": 2}

        kit_, _ = await comment_kit(
            env, executors={"github.checkout": checkout}, prechecks={"github.checkout": resolve}
        )
        sid = await kit_.session()
        op = await kit_.run(sid, "github.checkout", {"repo": REPO})
        assert op.state == "succeeded"
        (request,) = seen
        assert (request.session.id, request.params, request.operation.id) == (sid, {"repo": REPO}, op.id)
        assert REPO in request.settings.repositories
        assert op.checked == {"params": {"repo": REPO}, "dedupe": {"ref": SHA}, "data": {"sha": SHA}}
        assert kit_.hub.requests[0]["dedupe"] is not None

    run(rig, body)


def test_precheck_failures_and_missing_prechecks(rig: Rig) -> None:
    async def body(env: Any) -> None:
        async def inaccessible(request: PrecheckRequest) -> PrecheckResult:
            raise CheckFailed("repo_not_accessible", message="The repository is not accessible.")

        async def broken(request: PrecheckRequest) -> PrecheckResult:
            raise TimeoutError

        async def incomplete(request: PrecheckRequest) -> PrecheckResult:
            return PrecheckResult(dedupe={"parent_sha": SHA})

        kit_, _ = await comment_kit(
            env,
            executors={"github.checkout": ok, "github.comment": ok, "github.commit": ok, "github.create_branch": ok},
            prechecks={"github.comment": inaccessible, "github.create_branch": broken, "github.commit": incomplete},
        )
        sid = await kit_.session()
        for code in ("repo_not_accessible", "upstream_error", "unknown_type", "unknown_type"):
            kit_.hub.decisions.append({"state": "rejected", "error_code": code})
        op = await kit_.run(sid, "github.comment", {"repo": REPO, "number": 7, "body": "x"})
        assert kit_.hub.requests[-1]["error_code"] == "repo_not_accessible"
        assert op.state == "rejected"
        await kit_.run(sid, "github.create_branch", {"repo": REPO, "branch": "feature/y", "from": "main"})
        assert kit_.hub.requests[-1]["error_code"] == "upstream_error"
        assert any("precheck_failed" in line and "TimeoutError" in line for line in kit_.lines)
        # github.checkout needs a pre-check that resolves the ref; github.commit one with both SHAs
        await kit_.run(sid, "github.checkout", {"repo": REPO})
        assert kit_.hub.requests[-1]["error_code"] == "unknown_type"
        await kit_.run(sid, "github.commit", {"repo": REPO, "branch": "feature/y", "message": "m"})
        assert kit_.hub.requests[-1]["error_code"] == "unknown_type"

    run(rig, body)


def test_push_needs_a_commit_operation_of_the_task(rig: Rig) -> None:
    async def body(env: Any) -> None:
        async def commit(ctx: OperationContext) -> dict[str, Any]:
            return {"commit_sha": SHA, "parent_sha": "d" * 40, "tree_sha": "e" * 40, "files_changed": 1}

        async def snapshot(request: PrecheckRequest) -> PrecheckResult:
            return PrecheckResult(dedupe={"parent_sha": "d" * 40, "tree_sha": "e" * 40})

        async def push(ctx: OperationContext) -> dict[str, Any]:
            return {"branch": "feature/x", "sha": SHA, "url": "https://github.com/x/y/tree/feature/x"}

        kit_, _ = await comment_kit(
            env, executors={"github.commit": commit, "github.push": push}, prechecks={"github.commit": snapshot}
        )
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "rejected", "error_code": "not_found"})
        op = await kit_.run(sid, "github.push", {"repo": REPO, "branch": "feature/x", "commit_sha": SHA})
        assert op.state == "rejected"
        op = await kit_.run(sid, "github.commit", {"repo": REPO, "branch": "feature/x", "message": "m"})
        assert op.state == "succeeded"
        op = await kit_.run(sid, "github.push", {"repo": REPO, "branch": "feature/x", "commit_sha": SHA})
        assert op.state == "succeeded"

    run(rig, body)


def test_idempotency_keys_replace_the_dedupe_fields(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        await kit_.run(sid, "task.set_title", {"title": "a"}, key="client-1")
        await kit_.run(sid, "task.set_title", {"title": "b"}, key="client-1")
        first, second = kit_.hub.requests
        assert first["dedupe"] is not None
        assert first["dedupe"] == second["dedupe"]
        _, params = kit_.hub.params_event(0)
        assert params["idempotency_key"] == "client-1"

    run(rig, body)


def test_subagent_requests_keep_the_child_session_of_the_hub(rig: Rig) -> None:
    async def body(env: Any) -> None:
        child = "01930005-0000-7000-8000-000000000042"

        async def start(ctx: OperationContext) -> dict[str, Any]:
            assert ctx.operation.child_session_id == child
            return {"session_id": child}

        kit_, _ = await comment_kit(env, executors={"subagent.request": start})
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "accepted", "child_session_id": child})
        op = await kit_.run(sid, "subagent.request", {"purpose": "Review", "prompt": "Review PR 7."})
        assert (op.state, op.child_session_id, op.result) == ("succeeded", child, {"session_id": child})
        assert kit_.hub.requests[0]["dedupe"] is not None

    run(rig, body)


def test_the_executor_sees_a_missing_session_and_registry_changes(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        await kit_.pipeline.process(op_id)  # succeeded with `ok`
        # an accepted operation whose executor vanished (registry changed across a restart)
        other = Pipeline(
            kit_.kit.session_env,
            client=env.sync.client,
            sealer=env.sync.pusher.sealer,
            executors={},
            sleep=env.clock.sleep,
        )
        op_id = await kit_.request(sid, "task.set_title", {"title": "y"})
        await kit_.pipeline.process(op_id)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.operation SET state = 'accepted', answer = NULL WHERE id = %s", (op_id,))
        await other.process(op_id)
        op = await kit_.op(op_id)
        assert (op.state, op.error_code) == ("failed", "unknown_type")
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.operation SET state = 'accepted', answer = NULL WHERE id = %s", (op_id,))
            await conn.execute("DELETE FROM runner.session WHERE id = %s", (sid,))
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert (op.state, op.error_code) == ("failed", "not_found")

    run(rig, body)


def test_a_request_of_an_unknown_session_is_rejected_not_found(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.session WHERE id = %s", (sid,))
        kit_.hub.decisions.append({"state": "rejected", "error_code": "not_found"})
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert kit_.hub.requests[0]["error_code"] == "not_found"
        assert op.state == "rejected"

    run(rig, body)


def test_unknown_operations_are_ignored(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        await kit_.pipeline.process("01930009-0000-7000-8000-000000000001")
        assert kit_.hub.requests == []

    run(rig, body)


def test_answers_are_retried_and_a_refusal_ends_them(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        kit_.guest.answer_errors[:] = [GuestUnreachable("pending"), GuestUnreachable("pending")]
        start = len(env.clock.sleeps)
        op = await kit_.run(sid, "task.set_title", {"title": "x"})
        assert len(kit_.guest.answers()) == 3
        assert op.answered_at is not None
        assert env.clock.sleeps[start:][-2:] == [1.0, 2.0]
        # three failures: the answer stays open for the next scan
        kit_.guest.answer_errors[:] = [GuestUnreachable("pending")] * 3
        op = await kit_.run(sid, "task.set_title", {"title": "y"})
        assert op.answered_at is None
        assert any("answer_failed" in line for line in kit_.lines)
        # a refusal (unknown or already answered pending call) is final
        kit_.guest.answer_errors[:] = [GuestRefused("pending", 404, "not_found")]
        await kit_.pipeline.process(op.id)
        op = await kit_.op(op.id)
        assert op.answered_at is not None
        assert any("answer_refused" in line and "not_found" in line for line in kit_.lines)

    run(rig, body)


def test_an_answer_for_a_vm_that_is_gone_is_dropped(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.operation SET vm_id = 'vm-gone' WHERE id = %s", (op_id,))
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert op.answered_at is not None
        assert kit_.guest.answers() == []
        assert any("answer_unroutable" in line for line in kit_.lines)

    run(rig, body)


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("vm_stopped", "vm_stopped"),
        ("vm_deleted", "vm_deleted"),
        ("session_failed", "session_ended"),
        ("session_unknown", "session_ended"),
        ("session_moved", "session_moved"),
    ],
)
def test_an_answer_whose_guest_is_gone_for_good_ends_at_once(rig: Rig, case: str, reason: str) -> None:
    """2026-12-04: the VM of the session was stopped, and the runner tried the answer against its guest every scan for
    15 minutes (`guest_unreachable`). An answer no agent can take any more - the VM does not run, the session ended or
    runs elsewhere - is not tried: it ends at once with the reason, and a late one still gets its notice."""

    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        await kit_.age(op_id, 25)  # the MCP call already returned `pending`
        op = await kit_.op(op_id)
        async with env.pool.connection() as conn:
            if case.startswith("vm_"):
                await conn.execute("UPDATE runner.vm SET state = %s WHERE id = %s", (case[3:], op.vm_id))
            elif case == "session_failed":
                await conn.execute("UPDATE runner.session SET state = 'failed' WHERE id = %s", (sid,))
            elif case == "session_unknown":
                await conn.execute("DELETE FROM runner.session WHERE id = %s", (sid,))
            else:
                await conn.execute("UPDATE runner.session SET vm_id = 'vm-0000beef' WHERE id = %s", (sid,))
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        # a session the store no longer knows already fails the execution (`not_found`); its answer goes nowhere too
        expected = ("failed", "not_found") if case == "session_unknown" else ("succeeded", None)
        assert (op.state, op.error_code) == expected
        assert op.answered_at is not None
        assert kit_.guest.answers() == []
        assert f"runner.operations answer_undeliverable operation_id={op_id} vm_id={op.vm_id} reason={reason}" in (
            kit_.lines
        )
        assert not any("answer_failed" in line for line in kit_.lines)
        assert kit_.notified == [op_id]
        # the next scan has nothing left to do for it
        async with env.pool.connection() as conn:
            assert op_id not in await records.pending_work(conn, pipeline_module.ANSWER_WINDOW_S)

    run(rig, body)


def test_an_answer_to_a_guest_that_stays_unreachable_is_abandoned_after_a_while(rig: Rig) -> None:
    """The VM still runs but its guest does not answer: rounds of attempts go on for `ANSWER_GIVE_UP_S`, then the
    answer is abandoned with the reason; a round that reaches the guest before ends the count."""

    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        kit_.guest.answer_errors[:] = [GuestUnreachable("pending")] * 3
        op = await kit_.run(sid, "task.set_title", {"title": "x"})
        assert op.answered_at is None
        assert kit_.pipeline.unanswered == {op.id: env.clock()}  # counted from the end of the first failed round
        env.clock.now += pipeline_module.ANSWER_GIVE_UP_S
        kit_.guest.answer_errors[:] = [GuestUnreachable("pending")] * 3
        await kit_.pipeline.process(op.id)
        op = await kit_.op(op.id)
        assert op.answered_at is not None
        assert kit_.pipeline.unanswered == {}
        abandoned = [line for line in kit_.lines if "answer_abandoned" in line]
        assert abandoned == [
            f"runner.operations answer_abandoned operation_id={op.id} vm_id={op.vm_id} reason=guest_unreachable"
            f" seconds={int(pipeline_module.ANSWER_GIVE_UP_S) + 3}"
        ]
        # a round that reaches the guest ends the count of its operation
        kit_.guest.answer_errors[:] = [GuestUnreachable("pending")] * 3
        second = await kit_.run(sid, "task.set_title", {"title": "y"})
        assert second.id in kit_.pipeline.unanswered
        await kit_.pipeline.process(second.id)
        assert (await kit_.op(second.id)).answered_at is not None
        assert kit_.pipeline.unanswered == {}

    run(rig, body)


@pytest.mark.parametrize("margin", [0.0, pipeline_module.PERIOD_S / 2])
def test_an_answer_the_scan_would_not_come_back_to_is_abandoned_at_once(rig: Rig, margin: float) -> None:
    """The first failed round of an answer comes so late that its give-up time lies beyond the last scan of
    `ANSWER_WINDOW_S` (the window less `PERIOD_S`), after which the scan never looks at it again: it ends in that round
    instead of being left behind unanswered."""

    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        await kit_.age(op_id, pipeline_module.ANSWER_WINDOW_S - pipeline_module.ANSWER_GIVE_UP_S - margin)
        kit_.guest.answer_errors[:] = [GuestUnreachable("pending")] * 3
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert op.answered_at is not None
        assert kit_.pipeline.unanswered == {}
        assert [line for line in kit_.lines if "answer_abandoned" in line] == [
            f"runner.operations answer_abandoned operation_id={op_id} vm_id={op.vm_id} reason=guest_unreachable"
            " seconds=0"
        ]

    run(rig, body)


def test_a_late_final_answer_pings_operation_finished(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        await kit_.age(op_id, 25)  # the MCP call already returned `pending`
        await kit_.pipeline.process(op_id)
        assert kit_.notified == [op_id]
        assert len(kit_.guest.answers()) == 1  # the late answer is still given (get_operation reads it)

    run(rig, body)


def test_a_late_end_after_a_hub_restart_or_a_failure_pings_operation_finished(rig: Rig) -> None:
    """A main session that waits for its wake (`pings.wake`) gets the notice whatever the end: an operation the hub
    registers only once it is back after a restart, and one whose executor fails."""

    async def body(env: Any) -> None:
        async def exists(_ctx: OperationContext) -> dict[str, Any]:
            raise OperationFailed("branch_exists")

        kit_, _ = await comment_kit(env, executors={"github.create_branch": exists})
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        await kit_.age(op_id, 25)  # the MCP call already returned `pending`
        kit_.hub.unreachable = 2  # the hub restarts: the registration is retried until it answers
        await kit_.pipeline.process(op_id)
        assert ((await kit_.op(op_id)).state, kit_.notified) == ("succeeded", [op_id])
        failed_id = await kit_.request(sid, "github.create_branch", {"repo": REPO, "branch": "x", "from": "main"})
        await kit_.age(failed_id, 25)
        await kit_.pipeline.process(failed_id)
        failed = await kit_.op(failed_id)
        assert (failed.state, failed.error_code) == ("failed", "branch_exists")
        assert kit_.notified == [op_id, failed_id]

    run(rig, body)


def test_a_daemon_that_stops_after_the_notice_sends_it_again_after_its_start(rig: Rig) -> None:
    """The notice goes out before the answer is marked answered: a daemon that stops in between (here: while the
    notifier runs) leaves `answered_at` empty, and the next daemon delivers the answer again and sends the notice
    again (the ping ID is stable per operation, `pings.op_finished`), so a session waiting for its wake is not left
    waiting."""

    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        await kit_.age(op_id, 25)

        async def stopping(_context: Any, _op: Any) -> None:
            raise asyncio.CancelledError

        kit_.pipeline.notify = stopping
        with pytest.raises(asyncio.CancelledError):
            await kit_.pipeline.process(op_id)
        assert (await kit_.op(op_id)).answered_at is None
        notified: list[str] = []

        async def record(_context: Any, op: records.Operation) -> None:
            notified.append(op.id)

        restarted = Pipeline(
            kit_.kit.session_env,
            client=env.sync.client,
            sealer=env.sync.pusher.sealer,
            executors={"task.set_title": ok},
            notify=record,
            sleep=env.clock.sleep,
        )
        await restarted.process(op_id)
        assert notified == [op_id]
        assert (await kit_.op(op_id)).answered_at is not None
        await restarted.process(op_id)  # answered: nothing more
        async with env.pool.connection() as conn:  # delivered again by the same daemon: the notice went out once
            await records.update(conn, op_id, answered_at=None)
        await restarted.process(op_id)
        assert notified == [op_id]
        assert (await kit_.op(op_id)).answered_at is not None

    run(rig, body)


def test_without_a_notifier_the_finished_operation_is_logged_and_notifier_errors_are_contained(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env, notify=False)
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        await kit_.age(op_id, 25)
        await kit_.pipeline.process(op_id)
        assert any("finished_unrouted" in line for line in kit_.lines)

        async def failing(_context: Any, _op: Any) -> None:
            raise RuntimeError("ping")

        kit_.pipeline.notify = failing
        op_id = await kit_.request(sid, "task.set_title", {"title": "y"})
        await kit_.age(op_id, 25)
        await kit_.pipeline.process(op_id)
        assert any("notify_failed" in line for line in kit_.lines)
        assert (await kit_.op(op_id)).state == "succeeded"

    run(rig, body)


def test_an_operation_interrupted_while_executing_fails_timeout_and_is_never_run_again(rig: Rig) -> None:
    async def body(env: Any) -> None:
        runs: list[str] = []

        async def count(ctx: OperationContext) -> dict[str, Any]:
            runs.append(ctx.operation.id)
            return {}

        kit_, _ = await comment_kit(env, executors={"task.set_title": count})
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.operation SET state = 'executing' WHERE id = %s", (op_id,))
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert (op.state, op.error_code, op.retryable) == ("failed", "timeout", True)
        assert runs == []
        assert [b["state"] for k, b in await kit_.outbox() if k == "operation_transition"] == ["failed"]

    run(rig, body)


@pytest.mark.parametrize("op_type", sorted(drain.RESUMABLE))
def test_a_resumable_operation_found_executing_is_taken_up_again(rig: Rig, op_type: str) -> None:
    """PR 3021: the work of these types outlives the daemon, so an update of the runner never ends them `timeout`. The
    executor runs again with `resumed` on the attempt it was in; the hub, which has it `executing`, is not told so a
    second time."""

    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        calls: list[OperationContext] = []

        async def take_up(ctx: OperationContext) -> dict[str, Any]:
            calls.append(ctx)
            return {}

        kit_.pipeline.executors = {op_type: take_up}
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.operation SET state = 'executing', attempt = 2, type = %s WHERE id = %s",
                (op_type, op_id),
            )
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert (op.state, op.error_code, op.attempt) == ("succeeded", None, 2)
        assert [(ctx.resumed, ctx.attempt, ctx.last) for ctx in calls] == [(True, 2, False)]
        assert [b["state"] for k, b in await kit_.outbox() if k == "operation_transition"] == ["succeeded"]

    run(rig, body)


def test_a_resumed_operation_keeps_the_bound_of_its_attempts(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        lasts: list[bool] = []

        async def lost(ctx: OperationContext) -> dict[str, Any]:
            lasts.append(ctx.last)
            raise OperationFailed("upstream_error", retryable=True, message="The run was lost.")

        kit_.pipeline.executors = {"test.run": lost}
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.operation SET state = 'executing', attempt = 3, type = 'test.run' WHERE id = %s",
                (op_id,),
            )
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert (op.state, op.error_code, op.attempt) == ("failed", "upstream_error", 4)
        assert lasts == [False, True]

    run(rig, body)


@pytest.mark.parametrize(
    ("op_type", "action"), [("cloudflare.pages_deploy", "deploy"), ("cloudflare.pages_rollback", "roll back")]
)
def test_an_interrupted_pages_operation_is_not_retryable_and_says_to_check_first(
    rig: Rig, op_type: str, action: str
) -> None:
    """ADR-524 section 6: the daemon may have stopped after the request left the device, so a retry could deploy
    twice; the answer says to check the project's deployments first."""

    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.operation SET state = 'executing', type = %s WHERE id = %s", (op_type, op_id)
            )
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert (op.state, op.error_code, op.retryable) == ("failed", "timeout", False)
        assert op.answer is not None
        assert op.answer["error"]["message"] == pipeline_module.INTERRUPTED.format(action=action)

    run(rig, body)


def test_an_interrupted_telegram_send_is_not_retried(rig: Rig) -> None:
    """ADR-904 stage S2b: a `telegram.send` found executing may have sent its message (or was still held for the
    owner's confirmation); it ends without a retry and says to read the chat first."""

    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.operation SET state = 'executing', type = 'telegram.send' WHERE id = %s", (op_id,)
            )
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert (op.state, op.error_code, op.retryable) == ("failed", "timeout", False)
        assert op.answer is not None
        assert op.answer["error"]["message"] == pipeline_module.INTERRUPTED_TEXTS["telegram.send"]

    run(rig, body)


@pytest.mark.parametrize("op_type", ["mail.send", "mail.draft"])
def test_an_interrupted_mail_write_is_not_retryable_and_says_what_to_check(rig: Rig, op_type: str) -> None:
    """ADR-904 stage S2a: the daemon may have stopped after the mail left the device (or while the hub held it) or the
    draft reached the mailbox, so a retry could send or draft it twice; the answer says what to check first."""

    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.operation SET state = 'executing', type = %s WHERE id = %s", (op_type, op_id)
            )
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert (op.state, op.error_code, op.retryable) == ("failed", "timeout", False)
        assert op.answer is not None
        assert op.answer["error"]["message"] == pipeline_module.INTERRUPTED_TEXTS[op_type]

    run(rig, body)


def test_wg_scope_of_the_result_event(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        op = await kit_.run(sid, "task.set_title", {"title": "x"})
        events = [b for k, b in await kit_.outbox() if k == "event" and b["header"]["kind"] == "operation.result"]
        (event,) = events
        header = event["header"]
        assert (header["scope"], header["scope_id"], header["wg"], header["session"]) == ("wg", WG, WG, sid)
        assert header["ref"] == op.id

    run(rig, body)


PATCH = "@@ -1 +1 @@\n-print('old file content')\n+print('new file content')\n"


def test_the_result_event_carries_no_file_contents_and_the_answer_the_whole_result(rig: Rig) -> None:
    """Owner decision of 2026-12-12: the `operation.result` event that goes to the hub holds the stored form (a pull
    request's files without patches); the session's answer, given by this device, keeps the patches."""

    async def body(env: Any) -> None:
        whole = {
            "number": 7,
            "title": "Fix",
            "body": None,
            "state": "open",
            "draft": False,
            "head": {"ref": "fix", "sha": SHA},
            "base": {"ref": "main", "sha": "d" * 40},
            "url": "https://github.com/example-org/example-repo/pull/7",
            "files": [{"path": "a.py", "status": "modified", "additions": 1, "deletions": 1, "patch": PATCH}],
            "comments": [],
            "truncated": False,
        }

        async def read(_ctx: OperationContext) -> dict[str, Any]:
            return whole

        kit_, _ = await comment_kit(env, executors={"github.get_pull_request": read})
        sid = await kit_.session()
        op = await kit_.run(sid, "github.get_pull_request", {"repo": REPO, "number": 7, "brief": False})
        assert op.state == "succeeded"
        assert op.answer == {"operation_id": op.id, "status": "succeeded", "result": whole}
        assert kit_.answers()[-1] == {"operation_id": op.id, "status": "succeeded", "result": whole}
        (event,) = [b for k, b in await kit_.outbox() if k == "event" and b["header"]["kind"] == "operation.result"]
        assert event["body"]["result"] == contentfree.result("github.get_pull_request", whole)
        assert event["body"]["result"]["files"] == [
            {"path": "a.py", "status": "modified", "additions": 1, "deletions": 1}
        ]
        assert "file content" not in json.dumps(event)

    run(rig, body)


def test_the_params_event_carries_the_stored_form_of_a_command(rig: Rig) -> None:
    """Owner decision of 2026-12-12: the `operation.params` event of a `test.run` keeps the command's program name with
    its size and SHA-256, never a heredoc's body; the executor gets the whole command."""

    async def body(env: Any) -> None:
        seen: list[Any] = []

        async def test_run(ctx: OperationContext) -> dict[str, Any]:
            seen.append(ctx.params["command"])
            return {}

        kit_, _ = await comment_kit(env, executors={"test.run": test_run})
        sid = await kit_.session()
        command = "cat > conftest.py <<'EOF'\nSECRET_FIXTURE = 1\nEOF\npytest -q"
        await kit_.run(sid, "test.run", {"kind": "unit", "command": command})
        _, opened = kit_.hub.params_event()
        assert opened["params"] == contentfree.params("test.run", {"kind": "unit", "command": command})
        assert opened["params"]["command"] == "cat"
        assert "SECRET_FIXTURE" not in json.dumps(opened)
        assert seen == [command]

    run(rig, body)
