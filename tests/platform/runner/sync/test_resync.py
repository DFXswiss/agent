"""HOT-44: a rejected outbox item is logged with kind and code (a session transition also with the hub's and the
reported state), raises an alert and is counted; a refused session transition is followed by the session's full current
state (`session_transition` with `resync`), so the hub's state is never left wrong for good."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_runner.sync import push, resync
from tests.platform.contracts.harness import Contracts

from .conftest import Env, Harness, run, uuid
from .test_push import METRICS, adopt

VM = "vm-0a1b2c3d"
AT = "2026-12-01T12:00:00.000Z"


async def add_session(env: Env, state: str, **columns: Any) -> str:
    session_id = uuid()
    fields = {"id": session_id, "task_id": uuid(), "org_id": uuid(), "wg_id": uuid(), "state": state, **columns}
    names = sorted(fields)
    async with env.pool.connection() as conn:
        await conn.execute(
            f"INSERT INTO runner.session ({', '.join(names)}) VALUES ({', '.join(['%s'] * len(names))})",
            [fields[name] for name in names],
        )
    return session_id


def transition(session_id: str, state: str, reason: str | None = None, **extra: Any) -> dict[str, Any]:
    return {"session_id": session_id, "state": state, "reason": reason, "at": AT, **extra}


def refuse_transitions(env: Env, *, also_resync: bool = False, hub_state: str | None = "working") -> None:
    """The hub refuses every session transition (a full-state report only with `also_resync`) as `request_invalid`."""

    def reject(item: dict[str, Any]) -> str | None:
        if item["item_kind"] != "session_transition":
            return None
        return "request_invalid" if also_resync or not item["body"].get("resync") else None

    env.hub.reject = reject
    env.hub.hub_state = lambda item: hub_state


def test_a_refused_transition_is_logged_alerted_counted_and_followed_by_the_full_state(harness: Harness) -> None:
    """The case of release 40: `working` -> `suspended` (a credit pause of a running turn) refused by the hub. The
    refused body still names the current state, so it goes again as it was (reason kept), with `resync`."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            session_id = await add_session(env, "suspended", vm_id=VM)
            refuse_transitions(env)
            refused = transition(session_id, "suspended", "credit_exhausted")
            await env.enqueue("session_transition", refused)
            await env.sync.pusher.drain()
            log = env.log()
            assert (
                "runner.sync item_rejected origin_seq=1 item_kind=session_transition error=request_invalid"
                " from=working to=suspended\n"
            ) in log
            assert "runner.alert session_transition_rejected origin_seq=1 from=working to=suspended" in log
            assert f"runner.sync resync session_id={session_id} state=suspended\n" in log
            assert [item["body"] for item in env.hub.items()] == [refused, {**refused, "vm_id": VM, "resync": True}]
            assert env.sync.pusher.rejected == 1
            assert session_id not in log.split("runner.alert", 1)[1].split("\n", 1)[0]  # the alert names no IDs

    run(body)


def test_a_refused_turn_of_a_platform_prompt_still_names_it_as_the_contract_allows(harness: Harness) -> None:
    """The hub learns from it whose turn runs (`agent_hub.orchestration.delivery`)."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            env.hub.device_state = {**env.hub.active_state(), "platform_prompt_reports": True}
            session_id = await add_session(env, "working", vm_id=VM)
            refuse_transitions(env, hub_state="suspended")
            refused = transition(session_id, "working", "platform_prompt", platform_prompt_id=uuid())
            await env.enqueue("session_transition", refused)
            await env.sync.pusher.drain()
            sent = env.hub.items()[-1]["body"]
            assert sent == {**refused, "vm_id": VM, "resync": True}
            assert Contracts.load().validator("outbox/session_transition.json").is_valid(sent)

    run(body)


@pytest.mark.parametrize("answers", [True, False], ids=["older hub", "no answer"])
def test_a_hub_rolled_back_to_an_older_release_takes_the_full_state_without_the_prompt(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, answers: bool
) -> None:
    """The older hub refuses every body with the field it does not know, so the full state goes without it; also when
    the hub does not say what it reads."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            session_id = await add_session(env, "working", vm_id=VM)
            env.hub.reject = lambda item: "request_invalid" if "platform_prompt_id" in item["body"] else None
            refused = transition(session_id, "working", "platform_prompt", platform_prompt_id=uuid())
            await env.enqueue("session_transition", refused)
            if not answers:
                route = env.hub.route

                def unavailable(method: str, target: str, sent: Any) -> tuple[int, dict[str, Any]]:
                    return (503, {"error": "unavailable"}) if method == "GET" else route(method, target, sent)

                monkeypatch.setattr(env.hub, "route", unavailable)
            await env.sync.pusher.drain()
            del refused["platform_prompt_id"]
            assert env.hub.items()[-1]["body"] == {**refused, "vm_id": VM, "resync": True}
            assert env.sync.pusher.rejected == 1

    run(body)


def test_a_session_that_moved_on_reports_its_current_state_once(harness: Harness) -> None:
    """Two refused transitions of one session in one push give one report: the state the session has now, with the
    device time and its model, VM and conversation fields; the hub that names no state is logged `unknown`."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            session_id = await add_session(
                env, "idle", vm_id=VM, model_access="platform", model_id="m-1", claude_session_id="c-1"
            )
            refuse_transitions(env, hub_state=None)
            await env.enqueue("session_transition", transition(session_id, "working"))
            await env.enqueue("session_transition", transition(session_id, "suspended", agent_version="2.1.0"))
            await env.sync.pusher.drain()
            log = env.log()
            assert "item_kind=session_transition error=request_invalid from=unknown to=working\n" in log
            assert "item_kind=session_transition error=request_invalid from=unknown to=suspended\n" in log
            assert log.count("runner.sync resync ") == 1
            assert env.hub.items()[2]["body"] == {
                "session_id": session_id,
                "state": "idle",
                "reason": None,
                "at": resync.time_text(env.wall()),
                "model_access": "platform",
                "model_id": "m-1",
                "claude_session_id_present": True,
                "agent_version": "2.1.0",
                "vm_id": VM,
                "resync": True,
            }
            assert env.sync.pusher.rejected == 2

    run(body)


def test_no_report_for_a_refused_report_an_ended_or_an_unknown_session(harness: Harness) -> None:
    """A refused full-state report is not answered by another one (no loop: the hub ends the session), a session that
    ended here has its final transition in the outbox already, an unknown session has nothing to report."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            live = await add_session(env, "working")
            ended = await add_session(env, "failed")
            unknown = uuid()
            refuse_transitions(env, also_resync=True, hub_state="stopping")
            for session_id in (live, ended, unknown):
                await env.enqueue("session_transition", transition(session_id, "idle"))
            await env.sync.pusher.drain()
            log = env.log()
            assert f"runner.sync resync session_id={live} state=working\n" in log
            assert "from=stopping to=working" in log  # the report itself was refused
            for session_id in (live, ended, unknown):
                assert f"runner.sync resync_skipped session_id={session_id}\n" in log
            assert log.count("runner.sync resync ") == 1
            assert len(env.hub.items()) == 4
            assert env.sync.pusher.rejected == 4

    run(body)


def test_a_store_failure_of_the_report_is_logged_and_the_push_goes_on(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def failing(*_args: Any) -> None:
        raise psycopg.OperationalError("store gone")

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            session_id = await add_session(env, "idle")
            refuse_transitions(env)
            await env.enqueue("session_transition", transition(session_id, "suspended"))
            await env.sync.pusher.drain()
            assert f"runner.sync resync_failed session_id={session_id} error=OperationalError\n" in env.log()
            assert len(env.hub.items()) == 1

    monkeypatch.setattr(resync, "body", failing)
    run(body)


def test_other_rejected_items_raise_their_own_alert(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            env.hub.reject = lambda item: "kind_not_allowed" if item["item_kind"] == "metrics" else None
            await env.enqueue("metrics", METRICS)
            await env.sync.pusher.drain()
            log = env.log()
            assert "runner.sync item_rejected origin_seq=1 item_kind=metrics error=kind_not_allowed\n" in log
            assert "runner.alert outbox_item_rejected origin_seq=1 item_kind=metrics error=kind_not_allowed\n" in log
            assert "resync" not in log
            assert env.sync.pusher.rejected == 1

    run(body)


def test_states_in_log_lines_come_from_the_closed_list() -> None:
    assert push._state("resuming") == "resuming"
    assert push._state("dancing") == "unknown"
    assert push._state(None) == "unknown"


def test_a_refused_body_without_a_session_id_has_nothing_to_report() -> None:
    async def body() -> None:
        assert await resync.body(None, {"state": "idle"}, 0.0) is None  # type: ignore[arg-type]

    run(body)
