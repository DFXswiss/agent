"""U-RUN-contexts: a checkpoint whose restored start fails is not repeated (the platform's restart after a failed
start, ADR-371, must not run into the same failure again and again).

The incident: a task's start restored a checkpoint, the VM refused the session request with `400 request_invalid`,
the runner took that for an older guest without the sender line (`speaker_unsupported`), sent the request once more,
failed `sandbox_failed` - and every automatic restart restored the same checkpoint and failed the same way, because a
refusal before the guest made a session writes no journal record and so never marked the checkpoint."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from agent_guest.schema import SchemaSet, pointers
from agent_runner.contexts import archive as archive_format
from agent_runner.contexts import gitpart, store
from agent_runner.contexts import restore as restore_module
from agent_runner.contexts.checkpoint import Checkpointer
from agent_runner.contexts.restore import NOTE_MAX, RESTORE_FAILED_LINE, Restored, fit_note, refused_object
from agent_runner.guestlink.errors import GuestError, GuestRefused, checked_pointers
from agent_runner.model import access
from agent_runner.sessions import events, failure
from agent_runner.sessions import start as starting
from agent_runner.sessions.extensions import InitialPrompt
from agent_runner.sessions.service import SessionService
from agent_runner.sessions.start import Starter, without_speaker
from agent_runner.startguard import reconcile
from tests.platform.runner import decided

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import OWN_ORDERS, TASK, deciding, desired, order_wire, session_id, wire
from .kit import CKit, archive, ckit, context_json
from .test_checkpoint import due_now, objects, observe
from .test_restore import TS, checkpointed, fallback_reasons, forge, name_context, start

FLASH = "deepseek/deepseek-v4.1-flash-1017"
"""A model the packaged catalog allows only for DFX access."""
SCHEMAS = SchemaSet(Path(__file__).resolve().parents[4] / "contracts")
LINE = "agent.dfx.swiss instruction from: an unnamed member (member x)."
WITHOUT_RULE = {name: value for name, value in decided.PLATFORM.items() if name != "model_guest_changes"}
"""The test device's decisions without the hub's rule of the models' guest changes (an older hub)."""


def refuse_restores_of(ck: CKit, object_id: str) -> None:
    """The VM refuses every session request that restores `object_id`, like a guest whose schema the request fails at
    `/restore/note` (`agent_guest.routing`: `400 request_invalid` with `detail.pointers`)."""
    original = ck.guest.create_session

    async def create(request: Any) -> Any:
        restore = request.get("restore")
        if isinstance(restore, dict) and restore.get("object_id") == object_id:
            ck.guest._call("create_session", dict(request))
            raise GuestRefused("sessions", 400, "request_invalid", ["/restore/note"])
        return await original(request)

    ck.guest.create_session = create  # type: ignore[method-assign]


def creates(ck: CKit, n: int) -> list[dict[str, Any]]:
    return [
        value for name, value in ck.guest.calls if name == "create_session" and value["session_id"] == session_id(n)
    ]


async def failed_start(ck: CKit, n: int) -> None:
    report = await Starter(ck.pk.kit.session_env).start(desired(n))
    assert (report.started, report.reason) == (False, "sandbox_failed")


async def status_events(ck: CKit, n: int) -> list[dict[str, Any]]:
    return [
        body
        for header, body in await ck.pk.kit.pushed_events()
        if header["kind"] == "session.status" and header["session"] == session_id(n)
    ]


def with_sender_line(ck: CKit) -> None:
    """Every start carries a first prompt with its sender line, as the platform's restart of the incident did."""

    async def first_prompt(_context: Any, session: Any) -> InitialPrompt:
        return InitialPrompt(prompt_id=session_id(80), text="Go on.", speaker=LINE)

    ck.pk.kit.session_env.first_prompt = first_prompt


def name_reporting(ck: CKit, n: int, object_id: str, **entry: Any) -> None:
    """`name_context` from a hub that reads `restored_object` (`restore_reports`)."""
    name_context(ck, n, object_id, **entry)
    ck.pk.kit.session_env.desired = {**(ck.pk.kit.session_env.desired or {}), "restore_reports": True}


def checking_guest(ck: CKit) -> None:
    """The VM checks every session request against the guest's own contract, as `agent_guest.routing` does: a request
    that fails it is refused `400 request_invalid` with the pointers of the failing fields."""
    original = ck.guest.create_session

    async def create(request: Any) -> Any:
        violations = SCHEMAS.errors("guest/sessions-create.request.json", dict(request))
        if violations:
            ck.guest._call("create_session", dict(request))
            raise GuestRefused("sessions", 400, "request_invalid", pointers(violations))
        return await original(request)

    ck.guest.create_session = create  # type: ignore[method-assign]


def unbounded_notes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The note as release 45 wrote it for a workspace with many left-out directories: longer than the guest takes."""
    monkeypatch.setattr(restore_module, "fit_note", lambda line, _restored: line + " node_modules," * 400)


def test_a_failed_restored_start_is_left_out_next_time_and_the_task_works_on(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        with_sender_line(ck)
        checking_guest(ck)
        object_id = forge(ck)
        # 1. the start restores the checkpoint with a note too long for the guest's contract and carries a sender
        # line; the VM refuses it at the note. The runner does not take that for an older guest, so there is no
        # second request without the line
        unbounded_notes(monkeypatch)
        name_reporting(ck, 2, object_id)
        await failed_start(ck, 2)
        monkeypatch.undo()
        [refused] = creates(ck, 2)
        assert refused["restore"]["object_id"] == object_id
        assert len(refused["restore"]["note"]) > NOTE_MAX
        assert refused["initial_prompt"]["speaker"] == LINE
        assert not any("speaker_unsupported" in line for line in ck.lines)
        # the hub learns which checkpoint this failed start had restored
        [failed] = [item for item in await ck.pk.kit.of_kind("session_transition") if item["state"] == "failed"]
        assert failed["restored_object"] == object_id
        assert SCHEMAS.errors("outbox/objects.json#/$defs/body_session_transition", failed) == []
        # the cause is in the log line and in the chat of the task, not only `sandbox_failed`
        expected = (
            f"start_failed session_id={session_id(2)} reason=sandbox_failed step=create_session"
            f" guest_error=request_invalid guest_status=400 fields=/restore/note restored_from={object_id}"
        )
        assert any(expected in line for line in ck.lines), ck.lines
        [status] = await status_events(ck, 2)
        assert SCHEMAS.errors("events/session.status.json", status) == []
        assert status["reason"] == "sandbox_failed"
        assert status["details"]["fields"] == "/restore/note"
        assert status["details"]["cause"] == (
            "The VM refused the session request (HTTP 400 request_invalid) at /restore/note; the start restored the"
            f" saved state {object_id}."
        )
        async with env.pool.connection() as conn:
            assert await store.restore_failures(conn, TASK, object_id) == 1
        # 2. the platform's next attempt goes without that checkpoint, says so, and the task works on
        name_context(ck, 3, object_id)
        request = await start(ck, 3)
        assert "restore" not in request
        assert request["initial_prompt"]["speaker"] == LINE
        assert request["harness"]["context_markdown"].endswith(RESTORE_FAILED_LINE)
        assert await fallback_reasons(ck) == ["restore_failed"]
        assert any(f"restore_skipped session_id={session_id(3)} object_id={object_id}" in line for line in ck.lines)
        await observe(ck, session_id(3), state="agent_starting", at=TS)
        await observe(ck, session_id(3), state="working", at=TS)
        assert (await ck.pk.session(session_id(3))).state == "working"

    run(rig, body)


def test_a_checkpoint_the_hub_refuses_is_left_out_on_another_device_at_once(rig: Rig) -> None:
    """The failed start ran on another device: this device knows nothing of it, but the hub names the checkpoint in
    `context_refused` instead of `context`. The start waits for no checkpoint and goes without it."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        object_id = forge(ck)
        refused = {"object_id": object_id}
        ck.pk.kit.session_env.desired = deciding(
            {"sessions": [{**wire(desired(2)), "resume_from": session_id(1), "context_refused": refused}]}
        )
        sleeps = len(env.clock.sleeps)
        request = await start(ck)
        assert "restore" not in request
        assert request["harness"]["context_markdown"].endswith(RESTORE_FAILED_LINE)
        assert len(env.clock.sleeps) == sleeps  # no wait for a final checkpoint
        assert await fallback_reasons(ck) == ["restore_failed"]
        assert any(f"object_id={object_id} reason=start_failed_at_hub" in line for line in ck.lines)
        # a malformed entry is ignored (an older hub never sends one)
        assert refused_object({"context_refused": {"object_id": "x"}}) is None
        assert refused_object({"context_refused": "x"}) is None
        assert refused_object(None) is None

    run(rig, body)


def test_a_refused_checkpoint_is_not_replaced_by_an_older_one(rig: Rig) -> None:
    """`context_refused`: only the task's branch and messages, never an older checkpoint of the cache."""

    async def body(env: Any) -> None:
        ck, older = await checkpointed(env)
        refused = forge(ck)
        name_context(ck, 2, refused)
        ck.pk.kit.session_env.desired = deciding(
            {"sessions": [{**wire(desired(2)), "context_refused": {"object_id": refused}}]}
        )
        request = await start(ck)
        assert "restore" not in request
        assert older != refused
        assert await fallback_reasons(ck) == ["restore_failed"]

    run(rig, body)


async def sealed(env: Any, ck: CKit, sid: str) -> str:
    """A checkpoint of the session the device took and has not uploaded (`sealed`): the hub does not hold it."""
    async with env.pool.connection() as conn:
        await conn.execute("UPDATE runner.context_session SET checkpoint_state = NULL")  # due (again)
    before = {obj.object_id for obj in await objects(ck)}
    ck.guest.archives[sid] = archive(work={"notes.txt": f"state {len(before)}".encode()})  # not identical
    assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "taken"
    [new] = [obj for obj in await objects(ck) if obj.object_id not in before]
    assert new.state == "sealed"
    return new.object_id


def refuse(ck: CKit, n: int, object_id: str) -> None:
    """The hub refuses `object_id` to main session `n`, which continues session 1."""
    entry = {"resume_from": session_id(1), "context_refused": {"object_id": object_id}}
    ck.pk.kit.session_env.desired = deciding({"sessions": [{**wire(desired(n)), **entry}]})


def test_a_refused_checkpoint_leaves_a_pending_one_of_the_source_in_place(rig: Rig) -> None:
    """`context_refused` while the cache holds a checkpoint of the session's source that the hub does not hold (its
    upload is pending): that one is restored, without a wait; when it is the refused one itself, the start goes
    without a checkpoint."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        assert sid == session_id(1)
        own = await sealed(env, ck, sid)
        refused = forge(ck)
        refuse(ck, 2, refused)
        sleeps = len(env.clock.sleeps)
        request = await start(ck)
        assert request["restore"]["object_id"] == own
        assert len(env.clock.sleeps) == sleeps  # no wait for a final checkpoint
        assert await fallback_reasons(ck) == []
        assert any(f"object_id={refused} reason=start_failed_at_hub" in line for line in ck.lines)
        refuse(ck, 3, own)
        request = await start(ck, 3)
        assert "restore" not in request
        assert await fallback_reasons(ck) == ["restore_failed"]

    run(rig, body)


def test_a_checkpoint_of_a_session_served_across_families_is_never_restored(rig: Rig) -> None:
    """ADR-791: the hub refuses its newest checkpoint with the reason `model_family` (its conversation crossed
    families). As after a failed start, a pending cached checkpoint of a healthy source is restored; one of a source
    that crossed families (marked on this device) is not: a new conversation at once, with its own sentence and
    reason."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        own = await sealed(env, ck, sid)  # a pending checkpoint of the source the hub does not hold
        refused = forge(ck)
        entry = {"resume_from": sid, "context_refused": {"object_id": refused, "reason": restore_module.MODEL_FAMILY}}
        ck.pk.kit.session_env.desired = deciding({"sessions": [{**wire(desired(2)), **entry}]})
        assert (await start(ck))["restore"]["object_id"] == own  # a healthy source
        assert any(f"object_id={refused} reason=model_family" in line for line in ck.lines)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET model_crossed = true WHERE id = %s", (sid,))
        ck.pk.kit.session_env.desired = deciding({"sessions": [{**wire(desired(3)), **entry}]})
        sleeps = len(env.clock.sleeps)
        request = await start(ck, 3)
        assert "restore" not in request
        assert request["harness"]["context_markdown"].endswith(restore_module.MODEL_FAMILY_LINE)
        assert len(env.clock.sleeps) == sleeps
        assert await fallback_reasons(ck) == [restore_module.MODEL_FAMILY_CHANGED]
        # a refusal without a cached checkpoint to fall back on
        ck.pk.kit.session_env.desired = deciding(
            {"sessions": [{**wire(desired(4)), "context_refused": entry["context_refused"]}]}
        )
        assert "restore" not in await start(ck, 4)
        assert await fallback_reasons(ck) == [restore_module.MODEL_FAMILY_CHANGED] * 2
        # another reason, or none, is a failed start's refusal
        assert restore_module.refused_reason({"context_refused": {"object_id": refused, "reason": "x"}}) is None
        assert restore_module.refused_reason({"context_refused": "x"}) is None
        assert restore_module.refused_reason(None) is None

    run(rig, body)


def test_a_conversation_the_hub_refuses_as_too_long_is_never_restored(rig: Rig) -> None:
    """ADR-064 section 1a (2026-12-10: every new session of the task restored the same too-long conversation and
    failed on its first turn): the hub refuses the newest checkpoint with the reason `context_overflow` and names in
    `overflowed_sessions` the sessions none of whose checkpoints may be restored. The runner only executes that: a
    pending cached checkpoint of such a session is not restored either - a new conversation at once, without a wait,
    with its own sentence and reason. Without the list it keeps the rule of any refusal (a pending cached one of the
    source)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        own = await sealed(env, ck, sid)  # a pending checkpoint of the source the hub does not hold
        refused = forge(ck)
        reason = {"object_id": refused, "reason": restore_module.CONTEXT_OVERFLOW}
        unnamed = {"resume_from": sid, "context_refused": reason}
        ck.pk.kit.session_env.desired = deciding({"sessions": [{**wire(desired(2)), **unnamed}]})
        assert (await start(ck))["restore"]["object_id"] == own  # the hub named no session: the runner decides none
        named = {**unnamed, "overflowed_sessions": [sid]}
        ck.pk.kit.session_env.desired = deciding({"sessions": [{**wire(desired(3)), **named}]})
        sleeps = len(env.clock.sleeps)
        request = await start(ck, 3)
        assert "restore" not in request
        assert request["harness"]["context_markdown"].endswith(restore_module.CONTEXT_OVERFLOW_LINE)
        assert len(env.clock.sleeps) == sleeps
        assert await fallback_reasons(ck) == [restore_module.CONTEXT_OVERFLOW]
        assert any(f"object_id={refused} reason=context_overflow" in line for line in ck.lines)
        assert restore_module.refused_reason(named) == restore_module.CONTEXT_OVERFLOW
        assert restore_module.overflowed_sessions(named) == frozenset({sid})
        assert restore_module.overflowed_sessions(None) == frozenset()
        # a malformed list is a malformed desired state: the reported emergency path `context_invalid`
        bad = {"resume_from": sid, "overflowed_sessions": "all"}
        ck.pk.kit.session_env.desired = deciding({"sessions": [{**wire(desired(4)), **bad}]})
        assert "restore" not in await start(ck, 4)
        assert (await fallback_reasons(ck))[-1] == "context_invalid"

    run(rig, body)


def test_a_cached_checkpoint_of_an_overflowed_session_is_never_restored_without_a_refusal(rig: Rig) -> None:
    """Review finding: the hub holds no checkpoint of the overflowed source (or offers an older one of another
    session), so it names neither `context` of it nor `context_refused` - but it names the source in
    `overflowed_sessions`. The source's pending cached checkpoint (the too-long conversation) is still not restored, and
    its final checkpoint is not waited for: a new conversation with the reason `context_overflow`."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="working")  # not settled: without the list the runner would wait for it
        own = await sealed(env, ck, sid)
        entry = {"resume_from": sid, "overflowed_sessions": [sid]}
        ck.pk.kit.session_env.desired = deciding({"sessions": [{**wire(desired(2)), **entry}]})
        sleeps = len(env.clock.sleeps)
        request = await start(ck)
        assert "restore" not in request
        assert request["harness"]["context_markdown"].endswith(restore_module.CONTEXT_OVERFLOW_LINE)
        assert len(env.clock.sleeps) == sleeps
        assert await fallback_reasons(ck) == [restore_module.CONTEXT_OVERFLOW]
        assert not any(f"object_id={own}" in line and "restored" in line for line in ck.lines)

    run(rig, body)


def test_a_cached_checkpoint_of_a_crossed_session_is_never_restored_without_a_refusal(rig: Rig) -> None:
    """ADR-791: this device ended the source for serving across families (`runner.session.model_crossed`) before the
    hub held any checkpoint of it, so the hub names neither `context` nor `context_refused`. The source's pending
    cached checkpoint is still not restored: a new conversation with the reason `model_family_changed`."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        own = await sealed(env, ck, sid)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET model_crossed = true WHERE id = %s", (sid,))
        ck.pk.kit.session_env.desired = deciding({"sessions": [{**wire(desired(2)), "resume_from": sid}]})
        request = await start(ck)
        assert "restore" not in request
        assert request["harness"]["context_markdown"].endswith(restore_module.MODEL_FAMILY_LINE)
        assert await fallback_reasons(ck) == [restore_module.MODEL_FAMILY_CHANGED]
        assert any(f"object_id={own} reason=model_family" in line for line in ck.lines)
        async with env.pool.connection() as conn:
            assert not await store.crossed(conn, None)
            assert not await store.crossed(conn, session_id(9))  # no such session

    run(rig, body)


def test_a_cached_checkpoint_of_a_session_crossed_before_the_binding_is_never_restored(rig: Rig) -> None:
    """ADR-791 section 5: a source from before the binding that reported the access `subscription` and ran a model of
    DFX access (the incident) is neither bound nor marked on this device; its cached checkpoint still counts as crossed,
    with the hub's refusal and without any context from the hub."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        own = await sealed(env, ck, sid)
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.session SET model_access = 'subscription', model_id = %s, bound_family = NULL,"
                " bound_model_id = NULL WHERE id = %s",
                (FLASH, sid),
            )
        refused = {"object_id": forge(ck), "reason": restore_module.MODEL_FAMILY}
        ck.pk.kit.session_env.desired = deciding(
            {"sessions": [{**wire(desired(2)), "resume_from": sid, "context_refused": refused}]}
        )
        assert "restore" not in await start(ck)
        ck.pk.kit.session_env.desired = deciding({"sessions": [{**wire(desired(3)), "resume_from": sid}]})
        assert "restore" not in await start(ck, 3)
        assert await fallback_reasons(ck) == [restore_module.MODEL_FAMILY_CHANGED] * 2
        assert sum(f"object_id={own} reason=model_family" in line for line in ck.lines) == 2

    run(rig, body)


def test_a_conversation_of_the_other_family_starts_a_new_one(rig: Rig) -> None:
    """ADR-791: the new session is bound to DFX access (the kit's access) and the hub names the checkpoint's
    conversation as one of the Claude family (`context.family`): not restored, a new conversation. The same for a
    cached checkpoint of a session of the other family on this device without a family from the hub; the same family
    restores as before, and a malformed family is an invalid entry."""

    async def body(env: Any) -> None:
        ck, object_id = await checkpointed(env)
        # this device keeps no access of session 1 (its row knows it ran on DFX access otherwise, which wins)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET model_access = NULL WHERE id = %s", (session_id(1),))
        name_context(ck, 2, object_id, context=_context(object_id, "claude"))
        request = await start(ck)
        assert "restore" not in request
        assert request["harness"]["context_markdown"].endswith(restore_module.MODEL_FAMILY_LINE)
        assert await fallback_reasons(ck) == [restore_module.MODEL_FAMILY_CHANGED]
        # the cached checkpoint of session 1, which ran on the other family here, without a family from the hub
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET bound_family = 'claude' WHERE id = %s", (session_id(1),))
        name_context(ck, 3, object_id)
        assert "restore" not in await start(ck, 3)
        assert await fallback_reasons(ck) == [restore_module.MODEL_FAMILY_CHANGED] * 2
        # the same family: restored
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET bound_family = NULL WHERE id = %s", (session_id(1),))
        name_context(ck, 4, object_id, context=_context(object_id, "openrouter"))
        assert (await start(ck, 4))["restore"]["object_id"] == object_id
        name_context(ck, 5, object_id, context=_context(object_id, "other"))
        await start(ck, 5)
        assert (await fallback_reasons(ck))[-1] == "context_invalid"

    run(rig, body)


def _context(object_id: str, family: str) -> dict[str, Any]:
    return {"object_id": object_id, "session_id": session_id(1), "created_at": TS, "size": 1, "family": family}


def test_a_refused_checkpoint_is_replaced_by_no_checkpoint_the_hub_holds_and_no_older_one(rig: Rig) -> None:
    """`context_refused`: a cached checkpoint of the source that the hub holds is older than the refused one (the hub
    offered its newest), and so is a pending one older than the refused one in the cache - neither is restored."""

    async def body(env: Any) -> None:
        ck, committed = await checkpointed(env)
        refuse(ck, 2, forge(ck))
        request = await start(ck)
        assert "restore" not in request
        assert await fallback_reasons(ck) == ["restore_failed"]
        older = await sealed(env, ck, session_id(1))
        newer = await sealed(env, ck, session_id(1))
        refuse(ck, 3, newer)
        request = await start(ck, 3)
        assert "restore" not in request
        assert await fallback_reasons(ck) == ["restore_failed", "restore_failed"]
        refuse(ck, 4, older)
        request = await start(ck, 4)
        assert request["restore"]["object_id"] == newer
        assert committed not in (older, newer)

    run(rig, body)


def test_every_restore_failed_sends_to_the_branch(rig: Rig) -> None:
    """A refused stage leaves the workspace empty as well: the same line and the same sentence at the task."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        object_id = forge(ck)
        name_context(ck, 2, object_id)
        ck.guest.fail["stage_context"] = GuestRefused("context_stage", 413, "size_exceeded")
        request = await start(ck)
        assert await fallback_reasons(ck) == ["restore_failed"]
        assert request["harness"]["context_markdown"].endswith(RESTORE_FAILED_LINE)

    run(rig, body)


def test_the_hub_hears_only_of_a_checkpoint_that_was_restored(rig: Rig) -> None:
    """`restored_object` only to a hub that reads it, and only when the failed start had restored the checkpoint: a
    start that took the emergency path, or a failure the checkpoint cannot have caused, names none."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        object_id = forge(ck)
        refuse_restores_of(ck, object_id)
        name_context(ck, 2, object_id)  # an older hub: no `restore_reports`
        await failed_start(ck, 2)
        name_reporting(ck, 3, object_id)  # the next start goes without it and fails as well
        ck.guest.fail["put_credential"] = GuestRefused("credential", 500, "sandbox_failed")
        await failed_start(ck, 3)
        assert "restore" not in creates(ck, 3)[0]
        failed = [item for item in await ck.pk.kit.of_kind("session_transition") if item["state"] == "failed"]
        assert [item.get("restored_object") for item in failed] == [None, None]
        async with env.pool.connection() as conn:
            assert await store.unstarted_restore(conn, session_id(3)) is None

    run(rig, body)


def test_a_start_refused_for_capacity_in_between_does_not_end_the_wait(rig: Rig) -> None:
    """A start that never got a VM (refused for lack of capacity) never got to its restore: the start after it still
    goes without the failed checkpoint."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        object_id = forge(ck)
        refuse_restores_of(ck, object_id)
        name_context(ck, 2, object_id)
        await failed_start(ck, 2)
        await ck.pk.add_session(3, state="failed")
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.session SET vm_id = NULL, created_at = (SELECT max(created_at) FROM runner.session)"
                " + interval '1 second' WHERE id = %s",
                (session_id(3),),
            )
            assert await store.restore_refused(conn, TASK, object_id, session_id(4))
            # with a VM it would have been a start that got to its restore: then the checkpoint may be tried again
            await conn.execute("UPDATE runner.session SET vm_id = 'vm-0000ffff' WHERE id = %s", (session_id(3),))
            assert not await store.restore_refused(conn, TASK, object_id, session_id(4))
            await conn.execute("UPDATE runner.session SET vm_id = NULL WHERE id = %s", (session_id(3),))
        name_context(ck, 4, object_id)
        assert "restore" not in await start(ck, 4)

    run(rig, body)


def test_a_checkpoint_that_failed_twice_is_never_used_again(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        object_id = forge(ck)
        refuse_restores_of(ck, object_id)
        name_context(ck, 2, object_id)
        await failed_start(ck, 2)
        name_context(ck, 3, object_id)
        assert "restore" not in await start(ck, 3)  # the next start goes without it
        # the start without it worked, so the checkpoint may have been innocent: one more try - which fails again
        name_context(ck, 4, object_id)
        await failed_start(ck, 4)
        assert creates(ck, 4)[0]["restore"]["object_id"] == object_id
        async with env.pool.connection() as conn:
            assert await store.restore_failures(conn, TASK, object_id) == 2
        # from now on never again, whatever ran in between
        for n in (5, 6):
            name_context(ck, n, object_id)
            assert "restore" not in await start(ck, n)
        assert await fallback_reasons(ck) == ["restore_failed", "restore_failed", "restore_failed"]

    run(rig, body)


def test_a_restored_start_whose_credential_is_refused_marks_the_checkpoint_as_well(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        object_id = forge(ck)
        ck.guest.fail["put_credential"] = GuestRefused("credential", 500, "sandbox_failed")
        name_context(ck, 2, object_id)
        await failed_start(ck, 2)
        assert any("step=credential guest_error=sandbox_failed guest_status=500" in line for line in ck.lines)
        del ck.guest.fail["put_credential"]
        name_context(ck, 3, object_id)
        assert "restore" not in await start(ck, 3)

    run(rig, body)


def test_a_restored_start_set_up_again_on_a_golden_without_its_model_leaves_the_checkpoint_alone(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """decisions/CLI-355.md decision 9, amendment of 2026-12-23: a start that restored a checkpoint is set up
    again on a VM whose golden lacks the guest change of the session's required model. It ends visibly
    (`agent_start_failed` with the details `step: model`, `model_guest_change`), but the checkpoint did not cause
    it: it is neither marked on the device nor named to the hub, and the next start restores it. A genuine start
    failure of a session that restored a checkpoint still marks it and names it."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        object_id = forge(ck)
        name_reporting(ck, 2, object_id)
        assert (await start(ck))["restore"]["object_id"] == object_id  # its agent has not run: `agent_starting`

        async def unknown(_env: Any, _desired: Any, _choice: Any, _vm_id: str | None) -> Any:
            raise starting._unknown_model("claude-opus-5-6", "CLI-355-default-models")

        monkeypatch.setattr(starting, "known_model", unknown)
        service = SessionService(ck.pk.kit.session_env)
        await reconcile._start_again(env.context, service, await ck.pk.kit.stored(session_id(2)))
        await asyncio.gather(*getattr(env.context, reconcile.STOPS, set()))
        monkeypatch.undo()
        assert (await ck.pk.kit.transitions(session_id(2)))[-1] == ("failed", "agent_start_failed")
        [failed] = [item for item in await ck.pk.kit.of_kind("session_transition") if item["state"] == "failed"]
        assert "restored_object" not in failed
        expected = f"start_restart_failed session_id={session_id(2)} code=agent_start_failed"
        assert any(expected in line for line in ck.lines), ck.lines
        details = (await status_events(ck, 2))[-1]["details"]
        assert (details["step"], details["model_guest_change"]) == ("model", "CLI-355-default-models")
        async with env.pool.connection() as conn:
            assert await store.restore_failures(conn, TASK, object_id) == 0
            assert await store.unstarted_restore(conn, session_id(2)) == object_id
        # the next start restores the same checkpoint
        name_reporting(ck, 3, object_id)
        assert (await start(ck, 3))["restore"]["object_id"] == object_id
        # a genuine start failure of that session marks the checkpoint and names it to the hub
        session_env = ck.pk.kit.session_env
        async with session_env.transaction() as tx:
            await events.fail(
                tx, session_env.outbox, session_id(3), "agent_start_failed", at=session_env.at(), report_restore=True
            )
        third = [
            item.get("restored_object")
            for item in await ck.pk.kit.of_kind("session_transition")
            if item["state"] == "failed" and item["session_id"] == session_id(3)
        ]
        assert third == [object_id]
        async with env.pool.connection() as conn:
            assert await store.restore_failures(conn, TASK, object_id) == 1

    run(rig, body)


def test_a_restored_start_set_up_again_without_the_hubs_rule_of_the_models_ends_with_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second review of #2229, L2: a start of the first program on its owner's API key restored a checkpoint, and
    when the runner sets it up again the device holds the hub's decisions without `model_guest_changes` - a real
    missing decision, read by the real `known_model`. The start set up again ends with that failure and its details
    (`agent_start_failed`, `step: model`, `decision_missing`), never as `capacity_exhausted`, and the checkpoint is
    neither marked nor named to the hub: the next start restores it."""

    async def opened(_env: Any, _owner: str, _kind: str, _record: str | None) -> access.Opened:
        return access.Opened("test-own-key-not-real", 1)

    monkeypatch.setattr(access, "owner_opened", opened)
    on_key = {"model_access_pref": "api_key", "access": order_wire(OWN_ORDERS["api_key"])}

    async def body(env: Any) -> None:
        ck = await ckit(env)
        object_id = forge(ck)
        name_reporting(ck, 2, object_id, **on_key)
        report = await Starter(ck.pk.kit.session_env).start(desired(2, model_access_pref="api_key"))
        assert report.started, ck.lines
        assert creates(ck, 2)[0]["restore"]["object_id"] == object_id  # its agent has not run: `agent_starting`
        decided.install(base=WITHOUT_RULE)
        service = SessionService(ck.pk.kit.session_env)
        await reconcile._start_again(env.context, service, await ck.pk.kit.stored(session_id(2)))
        await asyncio.gather(*getattr(env.context, reconcile.STOPS, set()))
        assert (await ck.pk.kit.transitions(session_id(2)))[-1] == ("failed", "agent_start_failed")
        [failed] = [item for item in await ck.pk.kit.of_kind("session_transition") if item["state"] == "failed"]
        assert "restored_object" not in failed
        expected = f"start_restart_failed session_id={session_id(2)} code=agent_start_failed"
        assert any(expected in line for line in ck.lines), ck.lines
        details = (await status_events(ck, 2))[-1]["details"]
        assert (details["step"], details["decision_missing"]) == ("model", "model_guest_changes")
        async with env.pool.connection() as conn:
            assert await store.restore_failures(conn, TASK, object_id) == 0
            assert await store.unstarted_restore(conn, session_id(2)) == object_id
        # with the hub's rule held again the next start restores the same checkpoint
        decided.install()
        name_reporting(ck, 3, object_id)
        assert (await start(ck, 3))["restore"]["object_id"] == object_id

    run(rig, body)


def test_only_a_failure_at_the_model_step_is_decided_before_the_guest() -> None:
    """`failure.model_step`: the golden's missing guest change and the hub's missing decision of a model; no other
    failure, and no failure without details."""
    assert failure.model_step(failure.model_details("claude-opus-5-6", "CLI-355-default-models"))
    assert failure.model_step({"step": "model", "decision_missing": "model_guest_changes"})
    assert not failure.model_step(failure.vm_details("capacity_exhausted", "disk"))
    refused = GuestRefused("credential", 500, "sandbox_failed")
    assert not failure.model_step(failure.guest_details("credential", refused))
    assert not failure.model_step(None)


def test_a_refusal_at_another_field_is_no_older_guest() -> None:
    prompt = {"prompt_id": "p", "text": "t", "speaker": LINE}
    request = {"session_id": "s", "initial_prompt": prompt}
    elsewhere = GuestRefused("sessions", 400, "request_invalid", ["/restore/note"])
    assert without_speaker(request, elsewhere) is None
    for named in (None, [], ["/initial_prompt"], ["/initial_prompt/speaker", "/restore/note"]):
        older = GuestRefused("sessions", 400, "request_invalid", named)
        assert without_speaker(request, older) == {"session_id": "s", "initial_prompt": {"prompt_id": "p", "text": "t"}}
    assert InitialPrompt("p", "t", speaker=LINE).body()["speaker"] == LINE


def test_only_field_pointers_of_a_refusal_are_kept() -> None:
    assert checked_pointers(["/restore/note", "/restore/note", "/model/env/ANTHROPIC_MODEL", "/a b", 5, "x"]) == (
        "/restore/note",
        "/model/env/ANTHROPIC_MODEL",
    )
    assert checked_pointers({"pointers": ["/x"]}) == ()
    assert checked_pointers([f"/f{i}" for i in range(20)]) == tuple(f"/f{i}" for i in range(8))
    assert checked_pointers([""]) == ("",)  # the request itself (a missing required field)


def test_the_details_of_a_failure_fit_the_contract() -> None:
    long = GuestRefused("sessions", 400, "request_invalid", [f"/{'x' * 60}/{'y' * 60}" for _ in range(8)])
    details = failure.guest_details("create_session", long, restore=session_id(9))
    body = {"state": "failed", "reason": "sandbox_failed", "details": details}
    assert SCHEMAS.errors("events/session.status.json", body) == []
    assert all(len(str(value)) <= failure.TEXT_MAX for value in details.values())
    without = failure.guest_details("create_session", GuestError("guest_protocol", "sessions"))
    assert without == {
        "step": "create_session",
        "guest_error": "guest_protocol",
        "guest_status": None,
        "cause": "The VM refused the session request (guest_protocol).",
    }
    root = failure.guest_details("create_session", GuestRefused("sessions", 400, "request_invalid", [""]))
    assert "fields" not in root
    assert root["cause"] == "The VM refused the session request (HTTP 400 request_invalid)."
    assert failure.log_text(None) == ""
    assert failure.log_text({"cause": "only a sentence"}) == ""
    assert failure.log_text({"step": "x", "fields": "/a /b"}) == " step=x fields=/a,/b"
    assert failure.restored_object({"restore": {"object_id": "o"}}) == "o"
    assert failure.restored_object({"restore": None}) is None


def test_the_note_of_a_large_workspace_stays_within_the_contract() -> None:
    """A checkpoint with many rebuildable directories or repositories that are not on the device made a note longer
    than the guest accepts; every start from it failed. The note is bounded now."""
    context = archive_format.parse_context(json.dumps(context_json()).encode())
    manifest = {"ts": TS, "author": "a", "session": session_id(1)}
    line = "This is your own earlier conversation of this task."
    dropped = tuple(f"repos/example/app/packages/package-{i:03d}/node_modules" for i in range(300))
    restored = Restored("o", context, manifest, dropped=dropped)
    note = fit_note(line, restored)
    assert len(note) <= NOTE_MAX
    assert note == line + " 300 dependency and cache directories were not kept and must be installed or built again."
    pending = tuple(gitpart.Pending(f"repos/example/r{i}", f"example/r{i}", "a" * 40, "main") for i in range(100))
    note = fit_note(line, Restored("o", context, manifest, pending=pending, dropped=dropped))
    assert len(note) <= NOTE_MAX
    assert note.endswith(f"(cut; see {gitpart.PENDING}/ for every repository that was not restored).")
    note = fit_note(line, Restored("o", context, manifest, pending=pending))
    assert len(note) <= NOTE_MAX
    assert "dependency and cache directories" not in note
    small = Restored("o", context, manifest, dropped=dropped[:2])
    assert fit_note(line, small).endswith(dropped[1] + ".")  # a short note stays as it was
