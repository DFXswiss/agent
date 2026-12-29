"""HOT-44: a rejected outbox item is logged with kind and code (a session transition also with the hub's and the
reported state), raises an alert and is counted; a refused session transition is followed by the session's full current
state (`session_transition` with `resync`), so the hub's state is never left wrong for good."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_runner.subscription_kinds import SUBSCRIPTIONS
from agent_runner.sync import push, resync
from tests.platform.kind_cases import each_kind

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


def test_the_full_state_names_null_only_to_a_hub_that_takes_it(harness: Harness) -> None:
    """A session on its program's default model, refused for another reason than a null: a hub that sends
    `transition_resets` gets null for the model, an older hub gets the report without the field."""

    async def body() -> None:
        async with harness.env() as env:
            session_id = await add_session(env, "idle", model_access="api_key", model_id=None)
            refused = transition(session_id, "working", model_access="api_key")
            async with env.pool.connection() as conn:
                taken = await resync.body(conn, refused, env.wall(), True)
                older = await resync.body(conn, refused, env.wall())
            assert older is not None
            assert taken == {**older, "model_id": None}  # the refused transition did not know the version
            assert not set(resync.RESET_FIELDS) & set(older)
            assert (older["state"], older["model_access"], older["resync"]) == ("idle", "api_key", True)

    run(body)


def fields_of(subscription_kind: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """What a session on its program's default model reports, and what of it a hub that takes no null gets: the first
    program always has a version, a further one none while the golden image names none for it."""
    further = subscription_kind != SUBSCRIPTIONS[0].kind
    known = {"model_access": "subscription", **({} if further else {"agent_version": "2.1.330"})}
    return {**known, "model_id": None, **({"agent_version": None} if further else {})}, known


async def rolled_back(env: Env, *, refuse_steps: bool = False) -> None:
    """The hub said that it takes null and was rolled back since: it refuses every transition with a null, and the
    device has not read its device state yet. `refuse_steps`: also every transition that is no full-state report."""
    await adopt(env)
    env.sync.take({resync.RESETS: True})

    def reject(item: dict[str, Any]) -> str | None:
        sent = item["body"]
        null = any(name in sent and sent[name] is None for name in resync.RESET_FIELDS)
        return "request_invalid" if null or (refuse_steps and not sent.get("resync")) else None

    env.hub.reject = reject


def set_nulls_aside(env: Env) -> None:
    """These tests send the null on purpose: the contract of a hub that does not take it names it, and nothing else."""
    env.hub.violations = [
        found for found in env.hub.violations if not any(f"/{name}'" in found for name in resync.RESET_FIELDS)
    ]


@each_kind()
@pytest.mark.parametrize("state", ["stopped", "failed", "idle"])
def test_a_refused_null_goes_again_without_it_before_the_next_device_state(
    harness: Harness, subscription_kind: str, state: str
) -> None:
    """A hub rolled back to one that takes no null refuses the whole transition. A final one is never reported by
    anything else, so without its repetition the hub would keep the session open for good; a live session's report
    would repeat the null, since the device still believes that the hub takes it."""
    sent, known = fields_of(subscription_kind)

    async def body() -> None:
        async with harness.env() as env:
            await rolled_back(env)
            session_id = await add_session(env, state, vm_id=VM, model_access="subscription")
            reason = "agent_exited" if state == "failed" else None
            await env.enqueue("session_transition", transition(session_id, state, reason, vm_id=VM, **sent))
            await env.sync.pusher.drain()
            set_nulls_aside(env)
            assert env.sync.transition_resets is True
            assert [item["body"] for item in env.hub.items()] == [
                transition(session_id, state, reason, vm_id=VM, **sent),
                transition(session_id, state, reason, vm_id=VM, **known),
            ]
            assert env.sync.pusher.rejected == 1

    run(body)


@each_kind()
def test_a_refused_null_of_a_session_that_moved_on_is_followed_by_its_current_state(
    harness: Harness, subscription_kind: str
) -> None:
    """The old state is not repeated behind a newer one: the current state goes, without a null; a session that ended
    meanwhile reports nothing for it, since its final transition is in the outbox already."""
    sent, known = fields_of(subscription_kind)

    async def body() -> None:
        async with harness.env() as env:
            await rolled_back(env)
            live = await add_session(env, "idle", model_access="subscription")
            ended = await add_session(env, "stopped", model_access="subscription")
            for session_id in (live, ended):
                await env.enqueue("session_transition", transition(session_id, "working", **sent))
            await env.sync.pusher.drain()
            set_nulls_aside(env)
            now = {"at": resync.time_text(env.wall()), "resync": True}
            (_first, _second, report) = [item["body"] for item in env.hub.items()]
            assert report == {**transition(live, "idle"), **known, **now}
            assert f"runner.sync resync_skipped session_id={ended}\n" in env.log()

    run(body)


@each_kind()
def test_the_final_state_goes_again_when_an_earlier_one_was_refused_in_the_same_push(
    harness: Harness, subscription_kind: str
) -> None:
    """`working` and `stopped` of one session wait together and are both refused for a null: the one answer a session
    gets in a push is for the later body, so the hub learns that it ended and hears nothing of the older state."""
    sent, known = fields_of(subscription_kind)

    async def body() -> None:
        async with harness.env() as env:
            await rolled_back(env)
            session_id = await add_session(env, "stopped", model_access="subscription")
            for state in ("working", "stopped"):
                await env.enqueue("session_transition", transition(session_id, state, **sent))
            outcome = await env.sync.pusher.push_once()
            assert (outcome.sent, env.sync.pusher.rejected) == (2, 2)  # one push held both
            await env.sync.pusher.drain()
            set_nulls_aside(env)
            assert [item["body"] for item in env.hub.items()] == [
                transition(session_id, "working", **sent),
                transition(session_id, "stopped", **sent),
                transition(session_id, "stopped", **known),
            ]
            assert env.sync.pusher.rejected == 2

    run(body)


def test_a_refused_report_that_named_null_goes_once_more_without_it(harness: Harness) -> None:
    """The refused step named no null, but the full state that follows does: it is refused in turn and goes again
    without the null, still as a full-state report. That one is not repeated when the hub refuses it too."""

    async def body() -> None:
        async with harness.env() as env:
            await rolled_back(env, refuse_steps=True)
            session_id = await add_session(env, "idle", model_access="subscription", model_id=None)
            await env.enqueue("session_transition", transition(session_id, "working"))
            await env.sync.pusher.drain()
            set_nulls_aside(env)
            (_step, report, again) = [item["body"] for item in env.hub.items()]
            assert (report["model_id"], report["resync"]) == (None, True)
            assert again == {name: value for name, value in report.items() if name != "model_id"}
            async with env.pool.connection() as conn:
                assert await resync.body(conn, again, env.wall(), True) is None

    run(body)


def test_a_refused_body_without_a_session_id_has_nothing_to_report() -> None:
    async def body() -> None:
        assert await resync.body(None, {"state": "idle"}, 0.0) is None  # type: ignore[arg-type]

    run(body)
