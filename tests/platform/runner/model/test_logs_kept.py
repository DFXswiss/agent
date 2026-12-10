"""U-RUN-model (ADR-775 section 3): production logs stay with Anthropic after a model switch.

Once a `loki.query` of a task is executing or succeeded (its row in `runner.operation`), no start, resume or fallback
moves a session of that task to the platform access (OpenRouter), whatever the owner's fallback settings allow:

- **fallback**: a running session on a used-up own subscription waits with `model_quota_exhausted` (no DFX choice)
  instead of being switched to the platform access;
- **resume**: a suspended session whose own access was removed fails instead of resuming its transcript on the platform
  access;
- **subagent**: a child that requires a model of the platform access is refused with the plain reason, and its start
  fails `model_quota_exhausted` (towards an older hub `model_access_unavailable`); a new subagent that prefers the
  platform access is never started there, already while the query executes; once it ended `failed` it may again;
- **unaffected**: a query of another task, or one that ended `failed`, changes nothing;
- **bound sessions** (ADR-791): a session bound to its family never leaves it, read or not; the mark decides where a
  session's first resolution may go (a new subagent, the new main session of a reopened or moved task);
- **closed, wiped or moved**: once the task's local row is gone (the wipe of a closed task, ADR-776: its own deletion
  of every row of the task) or on a device that never ran the query, the hub's mark `logs_read` of the desired state
  keeps every start outside Anthropic refused.

Real session starts and resumes against the fake guest over the credential hub and a real store."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest

from agent_runner.model import access, fallback, limits, pauses, policy
from agent_runner.model.access import AccessRefused
from agent_runner.taskwipe import wipe

from ..sessions.kit import TASK, WG, desired, session_id
from .fallback_kit import AT, HOUR, FKit, entry, state
from .kit import ALICE, FLASH, Env, model_env, model_kit, store_record, subscription_body
from .test_fallback import mark, run, running, transitions
from .test_removed_access import remove_own

OWN = limits.own_key(ALICE)
OTHER_TASK = "01930004-0000-7000-8000-000000000002"


async def queried(pool: Any, *, task_id: str = TASK, op_state: str = "succeeded", op_type: str = "loki.query") -> str:
    """A `loki.query` (or another type) of a session of the task, in `op_state`, as the pipeline records it."""
    op_id = str(uuid.uuid4())
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params)"
            " VALUES (%s, %s, %s, %s, %s, %s, '{}')",
            (op_id, session_id(1), task_id, WG, op_type, op_state),
        )
    return op_id


UNAFFECTED = [
    pytest.param(None, id="no-query"),
    pytest.param({"task_id": OTHER_TASK}, id="other-task"),
    pytest.param({"op_state": "failed"}, id="failed-query"),
    pytest.param({"op_type": "dfx.debug"}, id="other-type"),
]


@pytest.mark.parametrize("query", UNAFFECTED)
def test_a_bound_session_without_a_read_stays_in_its_family(store_dsn: str, query: dict[str, str] | None) -> None:
    """ADR-791: a running session bound to its family never moves to the platform access, read or not: it waits as
    any session on a used-up access; the logs' mark is not what keeps it (no `model_logs_kept`)."""

    async def body(found: FKit) -> None:
        sid = await running(found)
        if query is not None:
            await queried(found.env.pool, **query)
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        last = (await transitions(found, sid))[-1]
        assert (last["state"], last["reason"]) == ("suspended", "model_quota_exhausted")
        assert [c["access"] for _s, c in found.credentials()] == []
        assert "model_logs_kept" not in found.log()

    run(store_dsn, None, body, desired_state=state(entry(1, own_to_dfx=True)))


def test_fallback_never_moves_a_session_that_read_production_logs(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        await queried(found.env.pool)
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        last = (await transitions(found, sid))[-1]
        assert (last["state"], last["reason"], last["wait_until"], last["dfx_choice"]) == (
            "suspended",
            "model_quota_exhausted",
            "2026-11-18T12:07:00.000Z",
            False,
        )
        assert [c["access"] for _s, c in found.credentials()] == []  # nothing provisioned on the platform access
        pause = await found.pause_row(sid)
        assert pause is not None
        assert pause.kind == pauses.WAIT
        # its own subscription is free again: it continues there, never on the platform access
        found.wall.now = AT + HOUR
        await fallback.run_once(found.deliverer)
        assert found.guest.texts() == [fallback.AVAILABLE]
        assert [c["access"] for _s, c in found.credentials()] == ["subscription"]
        assert await found.pause_row(sid) is None

    run(store_dsn, None, body, desired_state=state(entry(1, own_to_dfx=True, consent=True)))


@pytest.mark.parametrize("logs", [False, True])
def test_a_resume_keeps_the_transcript_off_the_platform_access(store_dsn: str, *, logs: bool) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, state_="idle")
        await found.state(sid, "suspended")
        if logs:
            await queried(found.env.pool)
        await remove_own(found)  # no own access left: only the platform access would serve the resume
        outcome = await found.deliverer.resumer.resume(await found.stored(sid))
        stored = await found.stored(sid)
        # the session is bound to its family (ADR-791): its transcript never resumes on the platform access, read or
        # not; without an access of its family the resume fails
        assert outcome == "model_access_unavailable"
        assert stored.state == "failed"
        assert found.credentials() == []

    run(store_dsn, None, body, desired_state=state(entry(1)))


def test_a_subagent_that_requires_a_platform_model_is_refused_with_the_reason(store_dsn: str) -> None:
    async def main() -> None:
        async with model_env(store_dsn) as env:
            await check_subagent(env)

    asyncio.run(main())


async def check_subagent(env: Env) -> None:
    store_record(env, "claude_subscription", subscription_body())
    found = await model_kit(env)
    senv = found.session_env
    child = desired(2, depth=1, parent_session_id=session_id(1), model_id_pref=FLASH, model_required=True)
    walked = await access.walk(senv, child, probe=True)
    assert (walked.found, walked.logs, walked.barred) == (None, False, True)  # before: only the crossing rule bars it
    assert "fallback.own_to_dfx" in (access.refusal(senv, child, walked) or ("", ""))[1]
    await queried(env.pool)
    walked = await access.walk(senv, child, probe=True)
    assert (walked.found, walked.releases, walked.logs) == (None, [], True)
    code, text = access.refusal(senv, child, walked) or ("", "")
    assert code == "model_not_allowed"
    assert text == f"The model {FLASH} needs DFX model access. {access.LOGS}"
    senv.desired = state(api=True)
    with pytest.raises(AccessRefused) as refused:
        await access.resolve(senv, child)
    assert refused.value.reason == "model_quota_exhausted"
    senv.desired = state(api=False)
    with pytest.raises(AccessRefused) as refused:
        await access.resolve(senv, child)
    assert refused.value.reason == "model_access_unavailable"
    assert f"model_logs_kept session_id={session_id(2)} to=-" in "\n".join(found.lines)
    # its main session still starts on the owner's own subscription
    assert (await access.resolve(senv, desired(1))).label == "subscription"


def test_a_new_subagent_never_starts_outside_anthropic_after_a_read(store_dsn: str) -> None:
    async def main() -> None:
        async with model_env(store_dsn) as env:
            store_record(env, "claude_subscription", subscription_body())
            found = await model_kit(env)
            senv = found.session_env
            senv.desired = state(api=True)

            def child(n: int, preference: str) -> Any:
                return desired(n, depth=1, parent_session_id=session_id(1), model_access_pref=preference)

            assert (await access.resolve(senv, child(2, "platform"))).label == "platform"  # before the read
            await queried(env.pool)
            with pytest.raises(AccessRefused) as refused:
                await access.resolve(senv, child(3, "platform"))
            assert refused.value.reason == "model_quota_exhausted"
            assert f"model_logs_kept session_id={session_id(3)} to=-" in "\n".join(found.lines)
            # a subagent that may run on Anthropic still starts there
            assert (await access.resolve(senv, child(4, "auto"))).label == "subscription"

    asyncio.run(main())


def test_a_new_subagent_stays_off_the_platform_while_a_query_executes(store_dsn: str) -> None:
    async def main() -> None:
        async with model_env(store_dsn) as env:
            store_record(env, "claude_subscription", subscription_body())
            found = await model_kit(env)
            senv = found.session_env
            senv.desired = state(api=True)

            def child(n: int) -> Any:
                return desired(n, depth=1, parent_session_id=session_id(1), model_access_pref="platform")

            op_id = await queried(env.pool, op_state="executing")  # `succeeded` is written only after it returned
            with pytest.raises(AccessRefused) as refused:
                await access.resolve(senv, child(2))
            assert refused.value.reason == "model_quota_exhausted"
            assert f"model_logs_kept session_id={session_id(2)} to=-" in "\n".join(found.lines)
            # the query ended failed: no line reached the transcript, the platform access is allowed again
            async with env.pool.connection() as conn:
                await conn.execute("UPDATE runner.operation SET state = 'failed' WHERE id = %s", (op_id,))
            assert (await access.resolve(senv, child(3))).label == "platform"

    asyncio.run(main())


def marked(n: int = 1, **over: Any) -> Any:
    """The session as the device state lists it once the hub's record holds a log query of its task (`logs_read`)."""
    return {**entry(n, **over), "logs_read": True}


def test_the_hubs_mark_keeps_a_closed_or_moved_task_off_the_platform(store_dsn: str) -> None:
    """Read logs -> the task is closed and its local traces wiped -> it is prompted again here or continues on another
    device: the local mark is gone, the hub's `logs_read` still refuses every start outside Anthropic."""

    async def main() -> None:
        async with model_env(store_dsn) as env:
            store_record(env, "claude_subscription", subscription_body())
            found = await model_kit(env)
            senv = found.session_env

            def child(n: int) -> Any:
                return desired(n, depth=1, parent_session_id=session_id(1), model_access_pref="platform")

            def main_session(n: int) -> Any:
                return desired(n, model_access_pref="platform")

            await queried(env.pool)  # the task read production logs on this device
            senv.desired = state(entry(1), api=True)
            with pytest.raises(AccessRefused):
                await access.resolve(senv, child(2))
            # the task is closed: the wipe removes its local traces, the `loki.query` row among them
            async with env.pool.connection() as conn:
                await conn.execute("DELETE FROM runner.operation WHERE task_id = %s", (TASK,))
            assert not await access.logs_read(senv, main_session(3))
            # prompted again (here, or on a device that never ran the query): the hub's mark holds
            senv.desired = state(marked(3, model_access_pref="platform"), api=True)
            for wanted in (main_session(3), child(4)):
                assert await access.logs_read(senv, wanted)
                with pytest.raises(AccessRefused) as refused:
                    await access.resolve(senv, wanted)
                assert refused.value.reason == "model_quota_exhausted"
                assert f"model_logs_kept session_id={wanted.session_id} to=-" in "\n".join(found.lines)
            # an Anthropic access still serves the task
            assert (await access.resolve(senv, desired(5))).label == "subscription"
            # without the hub's mark (the gap this closes) the platform access would serve it
            senv.desired = state(entry(3, model_access_pref="platform"), api=True)
            assert (await access.resolve(senv, main_session(6))).label == "platform"

    asyncio.run(main())


def test_the_wipe_of_a_closed_task_that_read_logs_leaves_the_hubs_mark_in_charge(store_dsn: str) -> None:
    """ADR-775 section 3 with ADR-776: read logs -> the task is closed and the wipe deletes every row of it in its
    transaction (`taskwipe.wipe.collect`, `delete_rows`: the `loki.query` row among them) -> the task is prompted again
    here or continues on another device: only the hub's `logs_read` is left, and it refuses every start outside
    Anthropic, of a main session and of a subagent."""

    async def main() -> None:
        async with model_env(store_dsn) as env:
            store_record(env, "claude_subscription", subscription_body())
            found = await model_kit(env)
            senv = found.session_env
            main_session = desired(3, model_access_pref="platform")
            child = desired(4, depth=1, parent_session_id=session_id(3), model_access_pref="platform")
            await queried(env.pool)  # the task read production logs on this device
            senv.desired = state(entry(1), api=True)
            assert await access.logs_read(senv, main_session)
            async with env.pool.connection() as conn, conn.transaction():
                ids = await wipe.collect(conn, TASK)
                assert await wipe.delete_rows(conn, ids.all, TASK) > 0
            assert not await access.logs_read(senv, main_session)  # the device's own mark went with the wipe
            senv.desired = state(marked(3, model_access_pref="platform"), api=True)
            for wanted in (main_session, child):
                with pytest.raises(AccessRefused) as refused:
                    await access.resolve(senv, wanted)
                assert refused.value.reason == "model_quota_exhausted"
            assert (await access.resolve(senv, desired(5))).label == "subscription"  # Anthropic still serves it

    asyncio.run(main())


@pytest.mark.parametrize(
    ("sessions", "read"),
    [
        pytest.param([], False, id="none"),
        pytest.param([{"task_id": TASK, "logs_read": False}], False, id="false"),
        pytest.param([{"task_id": TASK, "logs_read": "yes"}], False, id="malformed"),
        pytest.param([{"task_id": OTHER_TASK, "logs_read": True}], False, id="other-task"),
        pytest.param(["junk", {"task_id": TASK, "logs_read": True}], True, id="marked"),
        pytest.param("junk", False, id="not-a-list"),
    ],
)
def test_the_hubs_mark_of_a_task(sessions: Any, *, read: bool) -> None:
    assert policy.logs_read({"sessions": sessions}, TASK) is read
    assert policy.logs_read(None, TASK) is False


def test_which_steps_run_anthropic_models() -> None:
    assert [step for step in ("subscription", "api_key", access.OPERATOR, "platform") if access.anthropic(step)] == [
        "subscription",
        "api_key",
        access.OPERATOR,
    ]


@pytest.mark.parametrize(
    ("step", "logs", "left_out"),
    [("platform", False, False), (access.OPERATOR, True, False), ("platform", True, True)],
)
def test_a_step_outside_anthropic_is_left_out_only_after_a_read(step: str, *, logs: bool, left_out: bool) -> None:
    found = access.Walk()
    assert access.kept(found, step, logs=logs) is left_out
    assert found.logs is left_out
