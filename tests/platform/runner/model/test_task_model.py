"""U-RUN-model (ADR-641 sections 2 and 6, 05-runner.md section 10.7): the model chosen for a task is a required model.
The hub names it in the session's entry (`model_required`); the main session starts on it or not at all, a subagent
that names no model of its own runs on it (from the parent's entry until the hub lists the subagent), one that names
its own keeps it, and a subscription whose latest reading shows the week of that model's family used up is skipped
for it until that week's reset - which is the release time of the main session's wait. A running session on such a
subscription moves to another file with the week left, or waits like on a used-up access."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from agent_runner.model import access, fallback, gateways, limits, operator, pauses, policy
from agent_runner.model.limits import EXHAUSTED, Limit
from agent_runner.prompts.resume import desired_of
from agent_runner.quota.reader import Reading
from agent_runner.sessions.desired import Desired, desired_sessions
from agent_runner.sessions.start import Starter
from agent_runner.subagents.controller import child_desired, model_refusal

from ..sessions.kit import OWNER, TASK, desired, session_id
from .fallback_kit import AT, HOUR, T0, FKit, entry, fallback_kit, state
from .kit import ALICE, FLASH, OPUS, TOKEN, model_env
from .test_limits import window
from .test_operator import pool_dir, token

SONNET = "claude-sonnet-5-5"
OWN = limits.own_key(ALICE)
Body = Callable[[FKit], Awaitable[None]]


def run(dsn: str, tmp_path: Path, body: Body, **options: Any) -> None:
    async def main() -> None:
        async with model_env(dsn) as env, fallback_kit(env, pool_dir(tmp_path), **options) as found:
            await body(found)

    asyncio.run(main())


def task_entry(n: int = 1, model: str = SONNET, **over: Any) -> Any:
    """The session's entry when its task has the model `model` (ADR-641 section 2)."""
    return entry(n, model_id_pref=model, model_required=True, **over)


def parsed(item: Any) -> Desired:
    """The entry as the session step reads it from the device state."""
    [found] = desired_sessions({"sessions": [item]})
    return found


def created_model(found: FKit, sid: str) -> object:
    requests = [value for name, value in found.guest.calls if name == "create_session" and value["session_id"] == sid]
    return requests[-1]["model"]["model_id"]


def credential_of(found: FKit, sid: str) -> str:
    return str([credential["auth_value"] for given, credential in found.credentials() if given == sid][-1])


async def week_used_up(found: FKit, key: str, until: float | None, name: str = "weekly:Sonnet") -> None:
    """The latest reading of `key`: the week of `name` used up until `until` (None: no known reset), the whole windows
    free."""
    windows = (window("five_hour", 10, AT + HOUR), window("seven_day", 5, AT + 7 * 24 * HOUR), window(name, 100, until))
    await limits.apply(found.context, key, Reading(True, windows, T0))


def test_a_main_session_starts_on_its_tasks_model_or_not_at_all(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        main = parsed(task_entry())
        assert (main.model_id_pref, main.model_required) == (SONNET, True)
        report = await Starter(senv).start(main)
        assert report.started, (report.reason, found.log())
        # the guest's `POST /v1/sessions` names the task's model: Claude Code runs it with `--model`
        assert created_model(found, session_id()) == SONNET
        assert credential_of(found, session_id()) == f"Bearer {TOKEN}"
        assert (await found.stored(session_id())).model_id == SONNET
        # a task model no access of the owner's preference serves fails the start, never another model
        other = parsed(task_entry(2, FLASH, model_access_pref="subscription"))
        report = await Starter(senv).start(other)
        assert (report.started, report.reason) == (False, "model_access_unavailable")

    run(store_dsn, tmp_path, body, desired_state=state(task_entry()))


def test_a_subagent_runs_on_the_tasks_model_unless_it_names_its_own(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        assert (await Starter(senv).start(parsed(task_entry()))).started, found.log()
        main = await found.stored(session_id())
        # not listed yet: the task's model of the parent's entry, as a required model
        child = child_desired(senv.desired, main, session_id(2), None)
        assert (child.model_id_pref, child.model_required) == (SONNET, True)
        assert await model_refusal(senv, child) is None
        report = await Starter(senv).start(child)
        assert report.started, (report.reason, found.log())
        assert created_model(found, session_id(2)) == SONNET
        # a resumed subagent the hub still does not list takes it the same way
        row = await found.stored(session_id(2))
        resumed = desired_of(senv, row)
        assert (resumed.model_id_pref, resumed.model_required) == (SONNET, True)
        # one that names a model keeps it (HOT-31)
        own = child_desired(senv.desired, main, session_id(3), OPUS)
        assert (own.model_id_pref, own.model_required) == (OPUS, True)
        # a task model none of the owner's accesses serves refuses the subagent before its start
        found.set_desired(state(task_entry(model=FLASH, model_access_pref="subscription")))
        refused = child_desired(senv.desired, main, session_id(4), None)
        assert (refused.model_id_pref, refused.model_required) == (FLASH, True)
        assert await model_refusal(senv, refused) == (
            "model_not_allowed",
            f"The model {FLASH} is not served by any model access of the owner's preference subscription.",
        )
        # a task without a model of its own: the parent's model, a preference as before
        found.set_desired(state(entry(1)))
        plain = child_desired(senv.desired, main, session_id(5), None)
        assert (plain.model_id_pref, plain.model_required) == (SONNET, False)
        assert desired_of(senv, row).model_required is False

    run(store_dsn, tmp_path, body, desired_state=state(task_entry()))


def test_the_tasks_model_of_an_entry_of_the_same_task() -> None:
    def model(**over: Any) -> str | None:
        item = {"session_id": session_id(1), "task_id": TASK, "owner_id": OWNER, **over}
        return policy.task_model({"sessions": [item]}, task_id=TASK, owner_id=OWNER, parent_id=session_id(1))

    assert model(model_id_pref=SONNET, model_required=True) == SONNET
    assert model(model_id_pref=SONNET) is None  # the person's default: a preference only
    assert model(model_id_pref=SONNET, model_required="true") is None
    assert model(model_id_pref="", model_required=True) is None
    assert model(model_id_pref="x" * 129, model_required=True) is None
    assert model(model_required=True) is None
    assert policy.task_model(None, task_id=TASK, owner_id=OWNER) is None


def test_a_used_up_model_week_skips_the_subscription_and_waits_for_its_reset(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        own_week, week_a, week_b = AT + 2 * HOUR, AT + 3 * HOUR, AT + 4 * HOUR
        await week_used_up(found, OWN, own_week)
        # a session without a required model counts the whole windows only: its own subscription
        plain = await access.decide(senv, desired(5))
        assert isinstance(plain, access.Resolved)
        assert plain.label == "subscription"
        # nor does a required model of another family
        opus = await access.decide(senv, parsed(task_entry(6, OPUS, consent=True)))
        assert isinstance(opus, access.Resolved)
        assert opus.label == "subscription"
        # Sonnet's week of the own subscription is used up: an operator subscription takes the task's model
        sonnet = parsed(task_entry(consent=True))
        moved = await access.decide(senv, sonnet)
        assert isinstance(moved, access.Resolved)
        assert moved.label == "operator"
        # the operator file whose week is used up is no choice; its reason is in the log
        await week_used_up(found, limits.operator_key("a"), week_a)
        assert await operator.peek(found.context, sonnet.org_id, SONNET, SONNET) == "b"
        assert await operator.peek(found.context, sonnet.org_id, SONNET) == "a"  # without a required model
        # the other file is used up as a whole as well: the later of both releases it for Sonnet
        await week_used_up(found, limits.operator_key("b"), AT + HOUR)
        await limits.mark(found.context, Limit(limits.operator_key("b"), EXHAUSTED, week_b, True, T0))
        assert operator.used_up(found.context, sonnet.org_id, SONNET, SONNET) == [(week_a, "a"), (week_b, "b")]
        assert operator.used_up(found.context, sonnet.org_id, SONNET) == [(week_b, "b")]
        assert operator.held(found.context, "a", SONNET) is not None  # a usable file a waiting session starts on
        assert operator.held(found.context, "a") is None  # not without the required model
        assert operator.held(found.context, "a", OPUS) is None  # nor for another family
        assert await operator.pick(found.context, sonnet.org_id, SONNET, SONNET) is None
        assert any("a:model_week" in line and "b:exhausted" in line for line in found.lines), found.log()
        # nothing has Sonnet's week left: the main session waits for the earliest reset, on the own subscription
        wait = await access.decide(senv, sonnet)
        assert wait == access.Wait(until=own_week, choice=False)
        report = await Starter(senv).start(sonnet)
        assert report.started, (report.reason, found.log())
        assert credential_of(found, session_id()) == f"Bearer {TOKEN}"
        assert created_model(found, session_id()) == SONNET
        pause = await found.pause_row(session_id())
        assert pause is not None
        assert pause.until is not None
        assert pause.until.timestamp() == own_week
        # once the own week is reset, the own subscription serves the model again
        found.wall.now = own_week + 1
        again = await access.decide(senv, sonnet)
        assert isinstance(again, access.Resolved)
        assert again.label == "subscription"

    run(store_dsn, tmp_path, body, desired_state=state(task_entry(consent=True)))


async def running_on(found: FKit, n: int = 1, **over: Any) -> str:
    """A main session of a task whose model is Sonnet, started and in a turn."""
    assert (await Starter(found.kit.session_env).start(parsed(task_entry(n, **over)))).started, found.log()
    await found.state(session_id(n), "working")
    found.guest.calls.clear()
    return session_id(n)


def controls(found: FKit, sid: str) -> list[str]:
    return [value[1] for name, value in found.guest.calls if name == "control" and value[0] == sid]


@pytest.mark.parametrize("reset", [AT + HOUR, None], ids=["known-reset", "unknown-reset"])
def test_a_running_session_waits_when_its_model_week_is_used_up(
    store_dsn: str, tmp_path: Path, reset: float | None
) -> None:
    """ADR-641 section 6 for a running session: Claude Code would change the model itself, so the used-up week of the
    required model's family is a used-up access (ADR-081 section 3); a week without a known reset blocks until the
    probe time of an unknown release."""

    async def body(found: FKit) -> None:
        sid = await running_on(found)
        # a session of another task on Sonnet as the person's preference, from before the binding (ADR-791 binds a
        # session to its model, which then is a required one): no required model
        other = desired(2, task_id=session_id(7), model_id_pref=SONNET)
        assert (await Starter(found.kit.session_env).start(other)).started, found.log()
        async with found.kit.session_env.db.connection() as conn:
            await conn.execute(
                "UPDATE runner.session SET bound_family = NULL, bound_model_id = NULL WHERE id = %s", (session_id(2),)
            )
        await found.state(session_id(2), "working")
        found.guest.calls.clear()
        await week_used_up(found, OWN, reset)
        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == ["interrupt", "suspend"]
        assert controls(found, session_id(2)) == []  # the whole windows only: it goes on
        release = T0 + limits.PROBE_S if reset is None else reset
        pause = await found.pause_row(sid)
        assert pause is not None
        assert pause.until is not None
        assert (pause.kind, pause.until.timestamp()) == (pauses.WAIT, release)
        found.wall.now = release  # the week is reset (or the probe time came)
        await fallback.run_once(found.deliverer)
        assert found.guest.texts() == [fallback.AVAILABLE]
        assert await found.pause_row(sid) is None

    run(store_dsn, tmp_path, body, desired_state=state(task_entry()))


def test_a_running_session_on_an_operator_file_moves_to_one_with_its_week_left(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await running_on(found)
        assert found.pool.bindings == {sid: "a"}
        await week_used_up(found, limits.operator_key("a"), AT + HOUR)
        # another file has the week of Sonnet left: the renewal moves the session there, nothing pauses
        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == []
        assert await found.pause_row(sid) is None
        await gateways.refresh(senv, await found.stored(sid))
        assert [c["auth_value"] for _s, c in found.credentials()] == [f"Bearer {token(2)}"]
        assert found.pool.bindings == {sid: "b"}
        # its week is used up as well: no file has it left, the session waits for the earliest reset
        await week_used_up(found, limits.operator_key("b"), AT + 2 * HOUR)
        await gateways.refresh(senv, await found.stored(sid))
        assert found.pool.bindings == {sid: "b"}  # the gateway keeps what it holds
        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == ["interrupt", "suspend"]
        pause = await found.pause_row(sid)
        assert pause is not None
        assert pause.until is not None
        assert pause.until.timestamp() == AT + HOUR

    run(store_dsn, tmp_path, body, own=False, desired_state=state(task_entry()))


def test_a_waiting_subagent_on_a_used_up_model_week_fails_as_any(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        assert (await Starter(senv).start(parsed(task_entry()))).started, found.log()
        main = await found.stored(session_id())
        await week_used_up(found, OWN, AT + HOUR, "weekly:claude-sonnet-5-5")
        child = child_desired(senv.desired, main, session_id(2), None)
        # neither the setting nor the consent: the week is a wait, the subagent fails `model_quota_exhausted`
        assert await model_refusal(senv, child) is None
        report = await Starter(senv).start(child)
        assert (report.started, report.reason) == (False, "model_quota_exhausted")
        assert token(1) not in str(found.credentials())

    run(store_dsn, tmp_path, body, desired_state=state(task_entry()))
