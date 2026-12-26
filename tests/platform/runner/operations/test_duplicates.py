"""U-RUN-operations: duplicates return the original's result (03-api.md section 9 "Result delivery", 05-runner.md
section 12 step 6; ADR-012) - from the local row of an original that ran here, or from the verified
`operation.result` event of another device pulled by the real inbox; within the MCP wait, else `pending` with
`duplicate_of`; `get_operation` (`answer`, `wait_answer`) yields the result later."""

from __future__ import annotations

from typing import Any

from agent_runner.crypto.ids import uuid7
from agent_runner.inbox.pull import inbox_for
from agent_runner.operations.dedupe import dedupe_slot
from agent_runner.operations.extensions import OperationContext

from ..reconcile.rig import Rig, scope_key, seal
from ..sessions.kit import ORG, OWNER, TASK, WG
from .kit import OKit, run, setup

REPO = "example-org/example-repo"
RESULT = {"comment_id": 11, "url": "https://github.com/example-org/example-repo/pull/7#c11"}
PARAMS = {"repo": REPO, "number": 7, "body": "Looks good."}
OTHER_TASK = "01930077-0000-7000-8000-0000000000b1"


def tag_of(params: dict[str, Any]) -> str:
    """The dedupe tag every device of the workgroup computes for a `github.comment` with `params` (epoch 1)."""
    slot = dedupe_slot(
        "github.comment",
        params,
        session_id="",
        task_id=TASK,
        idempotency_key=None,
        extra={},
        workgroup_key=scope_key("wg", WG, 1),
        epoch=1,
    )
    assert slot is not None
    return str(slot["tag"])


TAG = tag_of(PARAMS)


async def comment_kit(env: Any) -> tuple[OKit, list[str]]:
    posted: list[str] = []

    async def comment(ctx: OperationContext) -> dict[str, Any]:
        posted.append(ctx.operation.id)
        return RESULT

    found = await setup(env, executors={"github.comment": comment})
    await found.settings([REPO])
    await found.connect()
    return found, posted


def duplicate_of(original: str, state: str = "succeeded") -> dict[str, Any]:
    return {"state": "duplicate", "duplicate_of": original, "original": {"state": state}}


def remote_result(
    kit_: OKit, original: str, body: dict[str, Any], *, label: str, ref: str | None = None, task: str = TASK
) -> None:
    """An `operation.result` event of the original, written by the device, served by the hub at the next seq."""
    kit_.scope_seq += 1
    org = kit_.env.world.orgs[ORG]
    sealed = seal(org, "rdev", "operation.result", label=label, body=body, ref=ref or original, task=task)
    kit_.env.world.add_event(WG, kit_.scope_seq, sealed)


def asked(env: Any, original: str) -> int:
    """How often the hub was asked for the result of `original` by its name."""
    named = f"kinds=operation.result&limit=200&ref={original}"
    return len([target for target in env.hub.targets("/v1/device/pull") if named in target])


def test_the_same_comment_twice_returns_the_original_result_and_posts_once(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, posted = await comment_kit(env)
        sid = await kit_.session()
        first = await kit_.run(sid, "github.comment", PARAMS)
        kit_.hub.decisions.append(duplicate_of(first.id))
        second = await kit_.run(sid, "github.comment", PARAMS)
        assert posted == [first.id]
        assert kit_.hub.requests[0]["dedupe"] == kit_.hub.requests[1]["dedupe"]
        assert (second.state, second.duplicate_of) == ("duplicate", first.id)
        assert first.dedupe_tag == second.dedupe_tag == TAG
        expected = {"operation_id": second.id, "status": "duplicate", "duplicate_of": first.id, "result": RESULT}
        assert second.answer == expected
        assert kit_.answers()[-1] == expected
        # a duplicate writes no event and no transition (the hub stored the decision)
        assert [b["operation_id"] for k, b in await kit_.outbox() if k == "operation_transition"] == [first.id] * 2
        # the original's result event carries its tag for duplicates on other devices
        (event,) = [b for k, b in await kit_.outbox() if k == "event" and b["header"]["kind"] == "operation.result"]
        assert event["body"] == {
            "operation_id": first.id,
            "status": "succeeded",
            "connection_of": OWNER,
            "dedupe_tag": TAG,
            "result": RESULT,
        }
        assert asked(env, first.id) == 0  # the original is local: nothing to ask for

    run(rig, body)


def test_a_duplicate_of_another_device_reads_the_pulled_result_event(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, posted = await comment_kit(env)
        sid = await kit_.session()
        original = uuid7()
        body_ = {"operation_id": original, "status": "succeeded", "dedupe_tag": TAG, "result": RESULT}
        remote_result(kit_, original, body_, label="r1")
        kit_.hub.decisions.append(duplicate_of(original))
        op = await kit_.run(sid, "github.comment", PARAMS)
        assert op.answer == {"operation_id": op.id, "status": "duplicate", "duplicate_of": original, "result": RESULT}
        assert posted == []
        assert asked(env, original) == 1

    run(rig, body)


def test_a_remote_original_without_the_requests_tag_is_never_answered(rig: Rig) -> None:
    """The hub names a genuine result of another request of the workgroup (another task, another comment, or a
    result without a tag) as the original: the session gets no result of it, only `pending` with `duplicate_of`."""

    async def body(env: Any) -> None:
        kit_, posted = await comment_kit(env)
        sid = await kit_.session()
        other = {"mails": [{"subject": "dummy mail of another task"}]}
        for label, extra in (("t-other", {"dedupe_tag": tag_of({**PARAMS, "number": 8})}), ("t-none", {})):
            original = uuid7()
            body_ = {"operation_id": original, "status": "succeeded", **extra, "result": other}
            remote_result(kit_, original, body_, label=label, task=OTHER_TASK)
            kit_.hub.decisions.append(duplicate_of(original))
            op = await kit_.run(sid, "github.comment", PARAMS)
            pending = {"operation_id": op.id, "status": "pending", "duplicate_of": original}
            assert (op.state, op.answer) == ("duplicate", pending)
            assert await kit_.pipeline.answer(op.id) == pending  # get_operation
        assert posted == []
        # both results were kept as valid events of the workgroup: only the binding refused them
        assert len(await env.rows("SELECT * FROM runner.operation_result")) == 2

    run(rig, body)


def test_an_original_that_failed_gives_its_error(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        original = uuid7()
        error = {"code": "upstream_error", "retryable": True, "message": "GitHub answered 502."}
        body_ = {"operation_id": original, "status": "failed", "dedupe_tag": TAG, "error": error}
        remote_result(kit_, original, body_, label="r2")
        kit_.hub.decisions.append(duplicate_of(original, "executing"))
        op = await kit_.run(sid, "github.comment", PARAMS)
        assert op.answer == {"operation_id": op.id, "status": "failed", "error": error}

    run(rig, body)


def test_an_original_failed_on_this_device_gives_its_code(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        first = await kit_.run(sid, "github.comment", PARAMS)
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.operation SET state = 'failed', error_code = 'timeout', retryable = NULL WHERE id = %s",
                (first.id,),
            )
        kit_.hub.decisions.append(duplicate_of(first.id, "executing"))
        op = await kit_.run(sid, "github.comment", PARAMS)
        error = {"code": "timeout", "message": "The operation failed with the code timeout."}  # always a message
        assert op.answer == {"operation_id": op.id, "status": "failed", "error": error}

    run(rig, body)


def test_nothing_final_within_the_mcp_wait_answers_pending_with_duplicate_of(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        original = uuid7()
        kit_.hub.decisions.append(duplicate_of(original, "executing"))
        start = len(env.clock.sleeps)
        op = await kit_.run(sid, "github.comment", PARAMS)
        assert op.answer == {"operation_id": op.id, "status": "pending", "duplicate_of": original}
        assert 19.0 <= sum(env.clock.sleeps[start:]) <= 20.5
        assert asked(env, original) >= 19
        assert kit_.notified == []  # not final: no operation.finished
        assert op.answered_at is not None
        # get_operation on the duplicate: still pending, then the original's result once it arrived
        assert await kit_.pipeline.answer(op.id) == op.answer
        body_ = {"operation_id": original, "status": "succeeded", "dedupe_tag": TAG, "result": RESULT}
        remote_result(kit_, original, body_, label="r3")
        await kit_.env.sync.pusher.drain()
        from .kit import pull  # noqa: PLC0415

        await pull(env)
        found = await kit_.pipeline.wait_answer(op.id, 5)
        assert found == {"operation_id": op.id, "status": "duplicate", "duplicate_of": original, "result": RESULT}

    run(rig, body)


def test_a_result_that_comes_while_waiting_is_read_beside_a_running_pull(rig: Rig) -> None:
    """The original ends while the duplicate waits, and a pull that never ends holds the inbox: the next poll asks for
    the result by its name."""

    async def body(env: Any) -> None:
        kit_, posted = await comment_kit(env)
        sid = await kit_.session()
        original = uuid7()
        kit_.hub.decisions.append(duplicate_of(original, "executing"))
        op_id = await kit_.request(sid, "github.comment", PARAMS)
        plain = kit_.pipeline.sleep

        async def sleep(seconds: float) -> None:
            await plain(seconds)
            if asked(env, original) == 3:
                body_ = {"operation_id": original, "status": "succeeded", "dedupe_tag": TAG, "result": RESULT}
                remote_result(kit_, original, body_, label="r-late")

        kit_.pipeline.sleep = sleep
        inbox = inbox_for(env.context)
        assert inbox is not None
        async with inbox.lock:  # a pull that never comes to its end
            await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert op.answer == {"operation_id": op_id, "status": "duplicate", "duplicate_of": original, "result": RESULT}
        assert (asked(env, original), posted) == (4, [])

    run(rig, body)


def test_a_late_duplicate_answers_pending_at_once(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        original = uuid7()
        kit_.hub.decisions.append(duplicate_of(original, "accepted"))
        op_id = await kit_.request(sid, "github.comment", PARAMS)
        await kit_.age(op_id, 30)
        start = len(env.clock.sleeps)
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert op.answer is not None
        assert op.answer["status"] == "pending"
        assert env.clock.sleeps[start:] == []

    run(rig, body)


def test_a_local_original_still_running_is_waited_for_without_pulls(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        first_id = await kit_.request(sid, "github.comment", PARAMS)
        async with env.pool.connection() as conn:
            # an original that runs went through its registration, which recorded its dedupe tag (#592)
            await conn.execute(
                "UPDATE runner.operation SET state = 'executing', dedupe_tag = %s WHERE id = %s", (TAG, first_id)
            )
        kit_.hub.decisions.append(duplicate_of(first_id, "executing"))
        dup_id = await kit_.request(sid, "github.comment", PARAMS)
        await kit_.pipeline.process(dup_id)
        dup = await kit_.op(dup_id)
        assert dup.answer == {"operation_id": dup_id, "status": "pending", "duplicate_of": first_id}
        assert asked(env, first_id) == 0
        # the original ends later: get_operation of the duplicate gives its result
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.operation SET state = 'succeeded', result = %s::jsonb WHERE id = %s",
                ('{"comment_id": 11, "url": "https://github.com/example-org/example-repo/pull/7#c11"}', first_id),
            )
        assert await kit_.pipeline.answer(dup_id) == {
            "operation_id": dup_id,
            "status": "duplicate",
            "duplicate_of": first_id,
            "result": RESULT,
        }

    run(rig, body)


def test_failed_reads_of_the_result_while_waiting_are_logged(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        original = uuid7()
        route = env.hub.route

        def down(method: str, target: str, body: Any) -> Any:
            if f"ref={original}" in target:
                return 503, {"error": "unavailable"}
            return route(method, target, body)

        env.hub.route = down
        kit_.hub.decisions.append(duplicate_of(original, "executing"))
        op_id = await kit_.request(sid, "github.comment", PARAMS)
        await kit_.age(op_id, 18)
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert op.answer == {"operation_id": op_id, "status": "pending", "duplicate_of": original}
        assert f"runner.operations result_fetch_failed operation_id={original} error=" in env.log()

    run(rig, body)


def test_get_operation_answers(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, _ = await comment_kit(env)
        sid = await kit_.session()
        assert await kit_.pipeline.answer(uuid7()) is None
        assert await kit_.pipeline.wait_answer(uuid7(), 5) is None
        op = await kit_.run(sid, "github.comment", PARAMS)
        assert await kit_.pipeline.wait_answer(op.id, 5) == op.answer
        # an operation that is still being registered is pending, also after the wait
        op_id = await kit_.request(sid, "github.comment", PARAMS)
        assert await kit_.pipeline.answer(op_id) == {"operation_id": op_id, "status": "pending"}
        start = len(env.clock.sleeps)
        assert await kit_.pipeline.wait_answer(op_id, 2.5) == {"operation_id": op_id, "status": "pending"}
        assert env.clock.sleeps[start:] == [1.0, 1.0, 0.5]

    run(rig, body)
