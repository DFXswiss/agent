"""U-RUN-sessions: guest journal -> transitions, device events, audit items and usage (05-runner.md sections 6.1 steps
6-7, 6.4, 5.3-5.5, 10.4; 03-api.md sections 6.1, 7.1, 7.2, 10; R-6.1).

The journal comes from the fake guest; transitions, events (sealed with the workgroup key and the device key at
the push and checked by the rig's hub against the contracts) and outbox items are real.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from agent_guest import journalseal
from agent_runner.guestlink import cursor
from agent_runner.guestlink.client import JournalRecord
from agent_runner.model import merge
from agent_runner.model import usage as usage_module
from agent_runner.model.journal import HANDLERS as MODEL_HANDLERS
from agent_runner.operations import records as operation_records
from agent_runner.sessions import journal as journal_module
from agent_runner.sessions import records as records_module
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.extensions import StateObserver
from agent_runner.sessions.journal import HANDLERS as SESSION_HANDLERS
from agent_runner.sessions.records import LocalSession
from agent_runner.sessions.start import Starter
from agent_runner.taskwipe import folders
from agent_runner.vm import records as vm_records

from ..reconcile.rig import Rig, standard_world
from .kit import TASK, WG, Kit, desired, kit, session_id

CLAUDE_ID = "11111111-2222-4333-8444-555555555555"
OTHER_CLAUDE_ID = "11111111-2222-4333-8444-666666666666"
OTHER_SESSION = "01a1ee56-6000-7003-8f1b-3406910000aa"
TYPED = "01a1ee56-6000-7003-8f1b-3406910000bb"
"""A prompt ID no delivery of the runner names: text typed into the pane (`journal.TYPED_TURN`, ADR-544)."""
CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"
AT = "2026-11-21T12:00:05.000Z"
TERMINAL_TEXT = "frame-of-an-old-terminal-record"
"""The output of a terminal record of an older guest: it must never leave the device (KONZEPT E-46)."""
FILE_TEXT = "secret-line-of-a-file-the-session-read"
# the journal loop of a daemon sees the handlers of every area; `usage` belongs to the model area (RUN-12)
HANDLERS = {**SESSION_HANDLERS, **MODEL_HANDLERS}


@pytest.fixture(autouse=True)
def immediate_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    """One `usage` item per record, as before the merge (KOR-35); the merge has its own suite (model/test_merge.py)."""
    monkeypatch.setattr(merge, "WINDOW_S", 0.0)


def run(rig: Rig, body: Any) -> None:
    async def main() -> None:
        async with rig.env(standard_world()) as env:
            await body(env)

    asyncio.run(main())


async def started(env: Any, **options: Any) -> tuple[Kit, VmJournal]:
    found = await kit(env, **options)
    starter = Starter(found.session_env)
    assert (await starter.start(desired())).started
    row = await vm_records.get(env.pool, "vm-00000001")
    assert row is not None
    found.guest.calls.clear()
    reader = VmJournal(found.session_env, row, handlers=HANDLERS, reached=starter.observe)
    async with env.pool.connection() as conn:
        # the prompt the conversations of this suite accept (`prompt_id` TASK) is one the runner delivered: a prompt
        # nobody delivered is text typed into the pane (`journal.TYPED_TURN`, ADR-544)
        await conn.execute(
            "INSERT INTO runner.prompt_delivery (event_id, session_id, state) VALUES (%s, %s, 'typed')"
            " ON CONFLICT DO NOTHING",
            (TASK, session_id()),
        )
    return found, reader


async def consume(found: Kit, reader: VmJournal) -> None:
    """Run the loop until the guest acknowledged its last record, then stop it."""
    stopping = asyncio.Event()
    task = asyncio.ensure_future(reader.run(stopping))
    last = found.guest.records[-1].seq if found.guest.records else 0
    for _ in range(6000):  # up to 30 s (a loaded device), returns as soon as reached
        if found.guest.acked >= last or task.done():
            break
        await asyncio.sleep(0.005)
    stopping.set()
    await task


def state(value: str, **extra: Any) -> dict[str, Any]:
    return {"state": value, "at": AT, **extra}


def emit_conversation(guest: Any, sid: str) -> None:
    guest.emit(sid, "session.state", state("sandbox_ready", harness_version="a" * 64))  # already reported
    guest.emit(sid, "session.state", state("agent_starting"))
    guest.emit(sid, "session.state", state("prompt_delivering", claude_session_id=CLAUDE_ID))
    guest.emit(sid, "session.hook", {"event": "UserPromptSubmit", "decision": "allow"})
    guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT})
    guest.emit(sid, "session.output", {"message_id": "m1", "role": "assistant", "text": "4", "turn": 1})
    guest.emit(
        sid,
        "session.hook",
        {"event": "PreToolUse", "tool": "Bash", "decision": "deny", "rule": 2, "reason": "no", "path": "/x"},
    )
    # an older guest image still journals the file it read and the patch it wrote: the runner reduces both
    guest.emit(
        sid,
        "session.tool",
        {
            "tool_use_id": "t1",
            "name": "Read",
            "input_summary": "a.txt",
            "input": '{"file_path": "a.txt"}',
            "result_summary": f"1\t{FILE_TEXT}\n2\tmore",
            "is_error": False,
            "duration_ms": 3,
        },
    )
    file = {"path": "a.txt", "op": "write", "sha256": "b" * 64, "size": 1, "patch": f"+{FILE_TEXT}\n"}
    guest.emit(sid, "session.file", file)
    # an older guest image still journals its terminal recording (E-46): no handler, the cursor only
    terminal = {"offset_ms_start": 0, "frames": [[0, "o", TERMINAL_TEXT]], "cols": 160, "rows": 48}
    guest.emit(sid, "session.terminal", terminal)
    guest.emit(
        sid,
        "usage",
        {
            "request_id": "r1",
            "model": "deepseek/deepseek-v4.1-flash-1017",
            "provider": "Weird",
            "provider_outside_allowlist": True,
            "input_tokens": 100,
            "output_tokens": 20,
            "cache_read_tokens": 30,
            "cache_write_tokens": 5,
            "thinking_tokens": 0,
            "cost_usd": 0.0012345,
            "context_window_tokens": 1048576,
            "request_bytes": 10,
            "response_bytes": 20,
            "status": 200,
        },
    )
    guest.emit(sid, "session.state", state("idle"))
    guest.emit(sid, "session.state", state("idle", claude_session_id=OTHER_CLAUDE_ID))  # ID update only
    guest.emit(None, "guest.error", {"code": "gateway_route"})
    guest.emit(None, "guest.error", {"code": "Bad Code"})
    guest.emit(sid, "operation.request", {"pending_id": "p"})  # no handler here: cursor only


def test_records_become_transitions_events_audit_and_usage_in_journal_order(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        guest = found.guest
        emit_conversation(guest, sid)
        await consume(found, reader)

        last = guest.records[-1].seq
        assert guest.acked == last
        assert await cursor.load_cursor(env.pool, "vm-00000001") == last
        assert await found.transitions(session_id()) == [
            ("vm_assigning", None),
            ("vm_ready", None),
            ("sandbox_ready", None),
            ("agent_starting", None),
            ("prompt_delivering", None),
            ("working", None),
            ("idle", None),
        ]
        local = await found.stored(sid)
        assert local.claude_session_id == OTHER_CLAUDE_ID
        assert local.ready_at is not None
        kinds = [kind for kind, _body in await found.outbox()]
        tail = kinds[4:]
        assert tail == [
            "session_transition",  # prompt_delivering
            "event",  # hook allow
            "session_transition",  # working
            "event",  # output
            "event",  # hook deny
            "audit",  # hook.denied
            "event",  # tool
            "event",  # file (the terminal record of the older guest leaves nothing)
            "usage",
            "audit",  # provider outside allow-list
            "session_transition",  # idle
            "audit",  # session.context_fact turn_finished (the ID update after it is no turn end)
            "audit",  # session.context_fact conversation_renewed: that update names another conversation
        ]
        audits = await found.of_kind("audit")
        assert audits[0] == {
            "action": "hook.denied",
            "result": "denied",
            "task_id": TASK,
            "session_id": sid,
            "target_kind": "session",
            "target_id": sid,
            "detail": {"tool": "Bash", "rule": 2},
        }
        assert "/x" not in str(audits)
        assert audits[1]["action"] == "model.provider_outside_allowlist"
        assert audits[1]["detail"] == {"provider": "Weird", "model": "deepseek/deepseek-v4.1-flash-1017"}
        (usage,) = await found.of_kind("usage")
        assert usage == {
            "session_id": sid,
            "delta": {
                "requests": 1,
                "input_tokens": 100,
                "output_tokens": 20,
                "cache_read_tokens": 30,
                "cache_write_tokens": 5,
                "thinking_tokens": 0,
                "cost_micro_usd": 1234,
            },
            "cost_basis": "provider",
            "context_used_tokens": 135,
            "context_window_tokens": 1048576,
            "last_provider": "Weird",
            # towards a hub with `subscriptions.api >= 2`: the session runs on DFX platform access, no subscription
            "subscription_id": None,
        }
        transitions = await found.of_kind("session_transition")
        assert transitions[4]["claude_session_id_present"] is True
        assert transitions[4]["at"] == "2026-11-21T12:00:00.000Z"  # device time, not the guest's `at`
        events = await found.pushed_events()
        assert [header["kind"] for header, _ in events] == [
            "session.hook",
            "session.output",
            "session.hook",
            "session.tool",
            "session.file",
        ]
        for header, _body in events:
            assert (header["scope"], header["scope_id"], header["wg"]) == ("wg", WG, WG)
            assert (header["task"], header["session"], header["epoch"]) == (TASK, sid, 1)
            assert header["ts"] == "2026-11-21T12:00:01.000Z"
        # the tool call and the file change are sealed reduced and marked (owner decision of 2026-12-12)
        assert [header["ref"] for header, _ in events] == ["", "", "", "content-free:1", "content-free:1"]
        assert events[3][1] == {
            "tool_use_id": "t1",
            "name": "Read",
            "input_summary": "a.txt",
            "input": '{"file_path":"a.txt"}',
            "result_summary": "",  # an older guest's record has no count: `result_lines` stays out
            "is_error": False,
            "duration_ms": 3,
        }
        assert events[4][1] == {"path": "a.txt", "op": "write", "sha256": "b" * 64, "size": 1}
        assert FILE_TEXT not in str(await found.outbox())
        assert events[1][1] == {"message_id": "m1", "role": "assistant", "text": "4", "turn": 1}
        assert events[2][1]["path"] == "/x"  # inside the ciphertext only
        assert any("guest_error vm_id=vm-00000001 code=gateway_route" in line for line in found.lines)
        assert any("guest_error vm_id=vm-00000001 code=unknown" in line for line in found.lines)
        assert reader.handled == len(guest.records) - 2  # operation.request and session.terminal: no handler
        assert TERMINAL_TEXT not in str(await found.outbox())

    run(rig, body)


def test_failed_state_writes_a_status_event_and_refused_prompts_an_audit(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        found.guest.emit(sid, "session.state", {"state": "prompt_refused", "prompt_id": TASK, "reason": "unregistered",
                                                "at": AT, "claude_session_id": CLAUDE_ID})  # fmt: skip
        found.guest.emit(sid, "session.state", {"state": "failed", "reason": "agent_start_failed", "at": AT})
        found.guest.emit(sid, "session.state", {"state": "working", "at": AT})  # nothing leaves failed
        await consume(found, reader)
        assert (await found.transitions(sid))[-1] == ("failed", "agent_start_failed"), found.lines
        audits = await found.of_kind("audit")
        assert [a["action"] for a in audits] == ["session.prompt_refused"]
        assert audits[0]["detail"] == {"reason": "unregistered"}
        assert (await found.stored(sid)).claude_session_id == CLAUDE_ID
        events = await found.pushed_events()
        assert events[-1][0]["kind"] == "session.status"
        assert events[-1][1] == {"state": "failed", "reason": "agent_start_failed"}

    run(rig, body)


def test_how_the_agent_ended_goes_into_the_status_event(rig: Rig) -> None:
    """The guest's account of an agent's end (task 01a29fc0, 2026-12-22: four sessions failed `agent_exited` after
    8 h without a word why) reaches the `session.status` event (the form of each value: `end_details`)."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        details = {
            "exit_status": 143,
            "run_seconds": 28800,
            "runtime_limit": True,
            "main_exit": "killed 15/TERM",
            "unit_result": "timeout",
        }
        found.guest.emit(sid, "session.state", {"state": "failed", "reason": "agent_exited", "at": AT,
                                                "details": details})  # fmt: skip
        await consume(found, reader)
        assert (await found.transitions(sid))[-1] == ("failed", "agent_exited"), found.lines
        events = await found.pushed_events()
        assert events[-1][0]["kind"] == "session.status"
        assert events[-1][1] == {"state": "failed", "reason": "agent_exited", "details": details}

    run(rig, body)


def test_a_main_session_the_guest_suspended_at_its_runtime_limit_rests(rig: Rig) -> None:
    """The guest ends a resting main session whose unit reached its runtime limit `suspended` (task 01a29fc0): the
    runner records the suspend as after its own idle suspend - no failure, no status event."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        found.guest.emit(sid, "session.state", state("agent_starting"))
        found.guest.emit(sid, "session.state", state("idle"))
        found.guest.emit(sid, "session.state", state("suspended"))
        await consume(found, reader)
        assert (await found.transitions(sid))[-2:] == [("idle", None), ("suspended", None)], found.lines
        assert (await found.stored(sid)).state == "suspended"
        assert not [header for header, _ in await found.pushed_events() if header["kind"] == "session.status"]

    run(rig, body)


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        (None, None),
        ("x", None),
        ({}, None),
        ({"exit_status": True, "run_seconds": -1, "runtime_limit": 1}, None),
        ({"exit_status": 256}, None),
        ({"exit_status": 1, "unit_result": "timeout; text", "extra": "no"}, {"exit_status": 1}),
        ({"exit_status": -1, "unit_result": "oom-kill"}, {"exit_status": -1, "unit_result": "oom-kill"}),
        ({"main_exit": "exited 143/n/a"}, {"main_exit": "exited 143/n/a"}),
        ({"main_exit": "killed 37/RTMIN+3"}, {"main_exit": "killed 37/RTMIN+3"}),
        ({"main_exit": "exited 243/CONFIGURATION_DIRECTORY"}, {"main_exit": "exited 243/CONFIGURATION_DIRECTORY"}),
        ({"main_exit": "killed 15/TERM; x"}, None),
        ({"main_exit": "exited 1/FAILURE", "runtime_limit": False}, {"main_exit": "exited 1/FAILURE",
                                                                      "runtime_limit": False}),
    ],
)  # fmt: skip
def test_end_details_keep_only_their_form(found: object, expected: dict[str, object] | None) -> None:
    assert journal_module.end_details(found) == expected


def test_prompt_refused_without_new_id_changes_nothing_else(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        record = {"state": "prompt_refused", "prompt_id": TASK, "reason": "delivery_failed", "at": AT}
        found.guest.emit(sid, "session.state", record)
        await consume(found, reader)
        assert len(await found.transitions(sid)) == 4

    run(rig, body)


UNREADABLE_STATES = [
    {"state": "bogus", "at": AT},
    {"state": "idle", "claude_session_id": "nope", "at": AT},
    {"state": "idle", "reason": "Bad", "at": AT},
    {"state": "idle", "reason": 3, "at": AT},
    {"state": "failed", "reason": "made_up", "at": AT},
    # reasons only the runner or the hub can know are refused from a guest
    {"state": "failed", "reason": "capacity_exhausted", "at": AT},
    {"state": "failed", "reason": "unassigned", "at": AT},
    {"state": "prompt_refused", "prompt_id": TASK, "reason": "other", "at": AT},
    {"state": "prompt_refused", "reason": "unregistered", "at": AT},
]


@pytest.mark.parametrize("body", UNREADABLE_STATES)
def test_an_unreadable_state_report_ends_the_session_failed(rig: Rig, body: dict[str, Any]) -> None:
    """HOT-51 (incident 2026-12-01): a guest's report on a session is never discarded - one the runner cannot read
    or apply ends the session `failed` with `guest_unreachable`, so it never stays `working` without a sign of life;
    the journal goes on."""

    async def scenario(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        found.guest.emit(sid, "session.state", body)
        found.guest.emit(sid, "session.state", state("prompt_delivering"))  # nothing leaves failed
        await consume(found, reader)
        assert reader.skipped == 0
        assert any(f"state_unreadable vm_id=vm-00000001 session_id={sid} seq=1" in line for line in found.lines)
        assert (await found.transitions(sid))[-1] == ("failed", "guest_unreachable")
        assert found.guest.acked == 2
        events = await found.pushed_events()
        assert events[-1][1] == {"state": "failed", "reason": "guest_unreachable"}

    run(rig, scenario)


@pytest.mark.parametrize(
    ("kind", "body"),
    [
        ("usage", {"model": "bad model"}),
        ("usage", {"model": "m", "provider": ""}),
        ("usage", {"model": "m", "input_tokens": -1}),
        (
            "usage",
            {
                "model": "m",
                **dict.fromkeys(usage_module.USAGE_COUNTS, 1),
                "cost_usd": "1",
                "context_window_tokens": 1,
            },
        ),
        ("session.tools_ready", {"tools": -1, "at": AT}),
        ("session.tools_ready", {"tools": True, "at": AT}),
        ("session.tools_ready", {"tools": 3}),
        ("session.tools_ready", {"tools": 3, "at": AT, "names": ["get_context"]}),
        ("session.pr_missing", {"at": AT}),
        ("session.pr_missing", {"since": 5, "at": AT}),
        ("session.pr_missing", {"since": "2026-12-02", "at": AT}),
        ("session.pr_missing", {"since": AT, "at": AT, "repo": "example-org/example-repo"}),
    ],
)
def test_invalid_records_are_skipped_and_the_next_one_is_handled(rig: Rig, kind: str, body: dict[str, Any]) -> None:
    async def scenario(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        found.guest.emit(sid, kind, body)
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        await consume(found, reader)
        assert reader.skipped == 1
        assert any(f"record_skipped vm_id=vm-00000001 kind={kind} seq=1" in line for line in found.lines)
        assert (await found.transitions(sid))[-1] == ("prompt_delivering", None)
        assert found.guest.acked == 2

    run(rig, scenario)


def test_a_sealed_record_is_handled_opened_and_one_that_does_not_open_is_skipped(rig: Rig) -> None:
    """ADR-776 section 4: a guest seals a session's records under the journal key the runner derives from the task's
    key; the loop opens them before their handler, and skips one that does not open (sealed for another kind)."""

    async def scenario(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        session = await found.stored(sid)
        task = await operation_records.task_key(session.task_id)
        assert task is not None
        key = journalseal.journal_key(folders.session_key(task, sid))
        wrong = journalseal.seal(key, sid, "session.output", json.dumps(state("agent_starting")).encode())
        right = journalseal.seal(key, sid, "session.state", json.dumps(state("prompt_delivering")).encode())
        found.guest.emit(sid, "session.state", journalseal.envelope(wrong))
        found.guest.emit(sid, "session.state", journalseal.envelope(right))
        await consume(found, reader)
        assert reader.skipped == 1
        assert any(
            "record_skipped vm_id=vm-00000001 kind=session.state seq=1 error=SealedRecordInvalid" in line
            for line in found.lines
        )
        assert (await found.transitions(sid))[-1] == ("prompt_delivering", None)
        assert found.guest.acked == 2

    run(rig, scenario)


def test_a_terminal_recording_of_an_older_guest_never_reaches_the_outbox(rig: Rig) -> None:
    """E-46: the runner has no handler for a screen or terminal recording; its records only move the cursor."""

    async def scenario(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        frames = [[7, "o", "secret on screen"], [9, "m", "recorder restarted"]]
        found.guest.emit(sid, "session.terminal", {"offset_ms_start": 7, "frames": frames, "cols": 80, "rows": 24})
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        await consume(found, reader)
        assert (reader.handled, reader.skipped) == (1, 0)
        assert found.guest.acked == 2
        assert "session.terminal" not in SESSION_HANDLERS
        assert "session.terminal" not in journal_module.EVENT_KINDS
        assert "secret on screen" not in str(await found.outbox())
        assert [header["kind"] for header, _ in await found.pushed_events()] == []

    run(rig, scenario)


def test_records_of_foreign_or_unknown_sessions_are_ignored(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, reader = await started(env)
        other = "01930005-0000-7000-8000-0000000000aa"
        async with env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, state) "
                "SELECT %s, task_id, org_id, wg_id, 'vm-0000ffff', 'working' FROM runner.session LIMIT 1",
                (other,),
            )
        found.guest.emit(other, "session.output", {"message_id": "m", "role": "assistant", "text": "x", "turn": 1})
        found.guest.emit("01930005-0000-7000-8000-0000000000bb", "usage", {})
        found.guest.emit(None, "session.state", state("idle"))
        await consume(found, reader)
        assert await found.of_kind("event") == []
        assert await found.of_kind("usage") == []
        assert sum("foreign_session" in line for line in found.lines) == 3
        assert found.guest.acked == 3

    run(rig, body)


def test_ack_only_after_the_commit_and_a_store_failure_rolls_the_page_back(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, _reader = await started(env)
        sid = session_id()

        async def broken(_journal: Any, _conn: Any, _record: JournalRecord) -> None:
            raise RuntimeError("store")

        row = await vm_records.get(env.pool, "vm-00000001")
        assert row is not None
        reader = VmJournal(found.session_env, row, handlers={**HANDLERS, "guest.error": broken})
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        found.guest.emit(None, "guest.error", {"code": "x"})
        before = len(await found.outbox())
        with pytest.raises(RuntimeError):
            await reader.run(asyncio.Event())
        assert len(await found.outbox()) == before  # the transition of record 1 rolled back with the page
        assert "ack" not in found.guest.names()
        assert await cursor.load_cursor(env.pool, "vm-00000001") == 0

    run(rig, body)


def test_resume_from_the_stored_cursor(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        found.guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT})
        found.guest.emit(sid, "session.state", state("idle"))
        await cursor.save_cursor(env.pool, "vm-00000001", 2)
        await consume(found, reader)
        assert ("journal", 2) in found.guest.calls
        assert [s for s, _ in await found.transitions(sid)][-1] == "idle"
        assert "prompt_delivering" not in [s for s, _ in await found.transitions(sid)]

    run(rig, body)


def test_a_rewound_journal_is_read_from_the_start(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        await cursor.save_cursor(env.pool, "vm-00000001", 50)
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        await consume(found, reader)
        assert any("runner.journal rewound vm_id=vm-00000001 cursor=50" in line for line in found.lines)
        assert (await found.transitions(sid))[-1] == ("prompt_delivering", None)
        assert await cursor.load_cursor(env.pool, "vm-00000001") == 1

    run(rig, body)


def test_observers_see_every_state_record(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, _reader = await started(env)
        seen: list[tuple[str, str]] = []

        async def observe(_journal: Any, _conn: Any, session: LocalSession, record: Any) -> None:
            seen.append((session.state, record["state"]))

        row = await vm_records.get(env.pool, "vm-00000001")
        assert row is not None
        reader = VmJournal(found.session_env, row, handlers=HANDLERS, observers=[StateObserver("t", observe)])
        sid = session_id()
        found.guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT})
        found.guest.emit(sid, "session.state", {"state": "prompt_refused", "prompt_id": TASK,
                                                "reason": "unregistered", "at": AT})  # fmt: skip
        await consume(found, reader)
        assert seen == [("working", "prompt_accepted"), ("working", "prompt_refused")]
        reader.reached("x", "y")  # no measurement callback given: nothing happens

    run(rig, body)


def test_record_time_falls_back_to_device_time() -> None:
    class Journal:
        class env:
            @staticmethod
            def at() -> str:
                return "2026-11-21T12:00:09.000Z"

    for bad in ("bad", "2026-99-99T99:99:99.000Z", "2026-11-21T24:00:00.000Z"):
        record = JournalRecord(seq=1, ts=bad, session_id=None, kind="session.output", body={})
        assert journal_module._ts(record, Journal()) == "2026-11-21T12:00:09.000Z"
    good = JournalRecord(seq=1, ts="2026-11-21T23:59:59.999Z", session_id=None, kind="session.output", body={})
    assert journal_module._ts(good, Journal()) == "2026-11-21T23:59:59.999Z"


def test_usage_without_provider_and_hook_variants(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        usage = {
            "request_id": "r",
            "model": "deepseek/deepseek-v4.1-flash-1017",
            **dict.fromkeys(usage_module.USAGE_COUNTS, 0),
            "context_window_tokens": 1,
            "request_bytes": 0,
            "response_bytes": 0,
            "status": 500,
            "provider_outside_allowlist": True,  # without a provider: no audit
        }
        found.guest.emit(sid, "usage", usage)
        found.guest.emit(sid, "session.hook", {"event": "PreToolUse", "decision": "deny", "tool": "Bash", "rule": 1})
        found.guest.emit(sid, "session.hook", {"event": "PreToolUse", "decision": "deny", "tool": "Bash"})
        found.guest.emit(sid, "session.hook", {"event": "PreToolUse", "decision": "deny", "tool": "B a d", "rule": 3})
        found.guest.emit(sid, "session.hook", {"event": "PostToolUse", "decision": "deny", "tool": "Bash", "rule": 3})
        found.guest.emit(sid, "session.hook", {"event": "PreToolUse", "decision": "allow", "tool": "Read"})
        found.guest.emit(sid, "session.hook", {"event": "PreToolUse", "decision": "deny", "tool": "Write", "rule": 5},
                         ts="bad")  # fmt: skip
        await consume(found, reader)
        (item,) = await found.of_kind("usage")
        assert item["last_provider"] is None
        audits = await found.of_kind("audit")
        assert [a["detail"] for a in audits] == [{"tool": "Write", "rule": 5}]
        events = await found.pushed_events()
        assert events[-1][0]["ts"] == "2026-11-21T12:00:00.000Z"  # device time for a bad record time

    run(rig, body)


def test_records_with_malformed_session_ids_are_skipped(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, reader = await started(env)
        found.guest.emit("", "session.output", {"message_id": "m", "role": "assistant", "text": "x", "turn": 1})
        found.guest.emit("x", "session.state", state("idle"))
        found.guest.emit("{" + session_id() + "}", "session.state", state("idle"))  # not canonical
        found.guest.emit(session_id(), "session.state", state("prompt_delivering"))
        await consume(found, reader)
        assert sum("foreign_session" in line for line in found.lines) == 3
        assert (await found.transitions(session_id()))[-1] == ("prompt_delivering", None)
        assert found.guest.acked == 4

    run(rig, body)


@pytest.mark.parametrize("seqs", [[2, 1], [1, 1], [1, 2**63]])
def test_pages_out_of_order_or_range_are_refused_before_handling(rig: Rig, seqs: list[int]) -> None:
    async def body(env: Any) -> None:
        found, reader = await started(env)
        for seq in seqs:
            found.guest.records.append(
                JournalRecord(seq=seq, ts=AT, session_id=session_id(), kind="session.state", body=state("idle"))
            )
        from agent_runner.guestlink.errors import GuestProtocolError  # noqa: PLC0415

        with pytest.raises(GuestProtocolError):
            await reader.run(asyncio.Event())
        assert len(await found.transitions(session_id())) == 4
        assert "ack" not in found.guest.names()

    run(rig, body)


def test_a_sessions_guest_error_becomes_a_session_error_event(rig: Rig) -> None:
    """ADR-064 section 5: a code of the closed list for a session on this VM is synchronised as `session.error`;
    VM-level records and unknown codes stay in the log."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        found.guest.emit(sid, "guest.error", {"code": "turn_unconfirmed"})
        found.guest.emit(sid, "guest.error", {"code": "not_a_code"})
        found.guest.emit(None, "guest.error", {"code": "hook_handler_failed"})
        found.guest.emit(OTHER_SESSION, "guest.error", {"code": "hook_handler_failed"})  # not this VM's session
        await consume(found, reader)
        events = await found.pushed_events()
        errors = [(header["kind"], payload) for header, payload in events if header["kind"] == "session.error"]
        assert errors == [("session.error", {"code": "turn_unconfirmed"})]
        assert sum("guest_error vm_id=vm-00000001" in line for line in found.lines) == 4

    run(rig, body)


def test_the_guest_error_codes_are_those_of_the_contract() -> None:
    record = json.loads((CONTRACTS / "guest" / "journal" / "record.json").read_text(encoding="utf-8"))
    assert set(record["$defs"]["body_guest_error"]["properties"]["code"]["enum"]) == journal_module.GUEST_ERROR_CODES


def test_a_hook_outage_is_a_failure_a_guest_may_report() -> None:
    assert "hook_unavailable" in journal_module.GUEST_FAILURES


def test_the_runner_knows_every_failure_reason_of_the_contract() -> None:
    """HOT-51: `hook_unavailable` was missing here, so `advance` refused the guest's report (`ValueError`), the record
    was skipped and six sessions stayed `working` (incident of 2026-12-01, 20:53 UTC)."""
    enum = json.loads((CONTRACTS / "enums" / "session-failure-reasons.json").read_text(encoding="utf-8"))
    assert set(enum["reasons"]) == records_module.FAILURE_REASONS
    assert journal_module.GUEST_FAILURES <= records_module.FAILURE_REASONS


def test_a_hook_outage_during_a_turn_ends_the_session_failed(rig: Rig) -> None:
    """The sequence of 20:53 UTC: the guest ends a working session because a decision hook failed (unit stopped,
    status 143) and journals `failed` / `hook_unavailable`; the runner stores it (no `record_skipped`)."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        found.guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT})
        found.guest.emit(None, "guest.error", {"code": "hook_handler_failed"})
        found.guest.emit(sid, "session.state", {"state": "failed", "reason": "hook_unavailable", "at": AT})
        await consume(found, reader)
        assert reader.skipped == 0, found.lines
        assert not any("record_skipped" in line or "state_unreadable" in line for line in found.lines)
        assert (await found.transitions(sid))[-2:] == [("working", None), ("failed", "hook_unavailable")]
        assert (await found.stored(sid)).state == "failed"

    run(rig, body)


def test_a_task_without_a_pull_request_becomes_the_audit_the_hub_flags(rig: Rig) -> None:
    """DRAFT-PR: `session.pr_missing {since, at}` is the outbox audit `session.pr_missing {since}` of the session -
    a time only, never a repository - and a record of another VM's session sends nothing."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        since = "2026-12-02T09:00:00.000Z"
        found.guest.emit(OTHER_SESSION, "session.pr_missing", {"since": since, "at": AT})  # not this VM's session
        found.guest.emit(sid, "session.pr_missing", {"since": since, "at": AT})
        await consume(found, reader)
        assert reader.skipped == 0
        assert await found.of_kind("audit") == [
            {
                "action": "session.pr_missing",
                "result": "ok",
                "task_id": TASK,
                "session_id": sid,
                "target_kind": "session",
                "target_id": sid,
                "detail": {"since": since},
            }
        ]

    run(rig, body)


async def marks_renewals(env: Any) -> None:
    """The VM's guest marks the record of a conversation a person began (`journal.RENEWALS`)."""
    async with env.pool.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_changes = %s", ([journal_module.RENEWALS.name],))


async def context_facts(found: Kit) -> list[str]:
    audits = await found.of_kind("audit")
    return [item["detail"]["fact"] for item in audits if item["action"] == "session.context_fact"]


def test_the_facts_of_the_second_programs_conversation_reach_the_hub_as_the_firsts(rig: Rig) -> None:
    """Its refused turn names the same error class, and the facts depend on the record alone, not on the program."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        await marks_renewals(env)
        sid = session_id()
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET agent_program = 'codex-app-server' WHERE id = %s", (sid,))
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        found.guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT})
        found.guest.emit(sid, "guest.error", {"code": "context_overflow"})
        found.guest.emit(sid, "session.hook", {"event": "StopFailure", "decision": "none"})
        found.guest.emit(sid, "session.state", state("idle", stop_error="invalid_request"))
        found.guest.emit(sid, "session.hook", {"event": "PreCompact", "decision": "none"})
        found.guest.emit(sid, "session.hook", {"event": "PostCompact", "decision": "none"})
        await consume(found, reader)
        assert reader.skipped == 0, found.lines
        facts = [item for item in await found.of_kind("audit") if item["action"] == "session.context_fact"]
        named = [fact["detail"]["fact"] for fact in facts]
        assert named == ["overflow", "renewal_watched", "turn_failed", "compaction_started", "compaction_finished"]

    run(rig, body)


def test_the_facts_of_a_conversation_that_no_longer_fits_reach_the_hub(rig: Rig) -> None:
    """ADR-064 section 1a, KONZEPT E-71: the runner only carries the guest's facts - an overflow, a failed turn, a
    compaction started and finished - as the outbox audit `session.context_fact {fact}`; it ends nothing itself (the
    hub decides, `agent_hub.sessions.overflow`). A normal turn end, another hook or another VM's session sends none."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        await marks_renewals(env)
        sid = session_id()
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        found.guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT})
        found.guest.emit(sid, "guest.error", {"code": "context_overflow"})
        found.guest.emit(sid, "session.state", state("idle", stop_error="invalid_request"))
        found.guest.emit(sid, "session.hook", {"event": "PreCompact", "decision": "none"})
        found.guest.emit(sid, "session.hook", {"event": "Notification", "decision": "none"})
        found.guest.emit(sid, "session.hook", {"event": "PostCompact", "decision": "none"})
        found.guest.emit(OTHER_SESSION, "session.hook", {"event": "PreCompact", "decision": "none"})
        found.guest.emit(OTHER_SESSION, "guest.error", {"code": "context_overflow"})
        await consume(found, reader)
        assert reader.skipped == 0, found.lines
        audits = await found.of_kind("audit")
        facts = [item["detail"] for item in audits if item["action"] == "session.context_fact"]
        assert [found["fact"] for found in facts] == [
            "overflow",
            "renewal_watched",
            "turn_failed",
            "compaction_started",
            "compaction_finished",
        ]
        assert facts[0]["at"] == facts[1]["at"]  # by it the hub knows which overflow the second one vouches for
        times = {record.ts for record in found.guest.records}
        assert {found["at"] for found in facts} <= times  # the guest's record time: the hub orders the facts by it
        assert {(item["session_id"], item["target_id"], item["result"]) for item in audits} == {(sid, sid, "ok")}
        assert (await found.stored(sid)).state == "idle"  # the runner ends nothing
        assert (await found.transitions(sid))[-1] == ("idle", None)

    run(rig, body)


@pytest.mark.parametrize("program", ["claude-code", "codex-app-server"])
@pytest.mark.parametrize("repeated", ["idle", "prompt_delivering"])
def test_a_new_conversation_an_older_guest_does_not_mark_is_a_fact_while_the_session_runs(
    rig: Rig, program: str, repeated: str
) -> None:
    """A person begins a new conversation in the terminal of either program: the guest repeats the session's state (one
    that was resumed without a prompt still waits for one) with the new ID, and the hub learns that the overflow
    concerns the former conversation. The first ID of a session, the same one again, the one an accepted prompt or a
    turn's end names and the one a resume brings are no new conversation. One that is read only after a pause stays
    unknown, so the overflow of such a guest says nothing of it (`renewal_watched`)."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        third = "0190aaaa-0000-4000-8000-0000000000c3"
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET agent_program = %s WHERE id = %s", (program, sid))

        async def facts() -> list[str]:
            await consume(found, reader)
            assert reader.skipped == 0, found.lines
            return await context_facts(found)

        accepted = {"state": "prompt_accepted", "prompt_id": TASK, "at": AT}
        found.guest.emit(sid, "session.state", state("prompt_delivering", claude_session_id=CLAUDE_ID))
        found.guest.emit(sid, "session.state", {**accepted, "claude_session_id": CLAUDE_ID})
        found.guest.emit(sid, "guest.error", {"code": "context_overflow"})
        found.guest.emit(sid, "session.state", state("idle", stop_error="invalid_request", claude_session_id=CLAUDE_ID))
        found.guest.emit(sid, "session.state", state(repeated, claude_session_id=CLAUDE_ID))
        before = ["overflow", "turn_failed"]
        assert await facts() == before
        found.guest.emit(sid, "session.state", state(repeated, claude_session_id=OTHER_CLAUDE_ID))
        assert await facts() == [*before, "conversation_renewed"]
        local = await found.stored(sid)
        assert (local.state, local.claude_session_id) == ("idle", OTHER_CLAUDE_ID)
        found.guest.emit(sid, "session.state", {**accepted, "claude_session_id": third})
        found.guest.emit(sid, "session.state", state("idle", claude_session_id=CLAUDE_ID))
        ended = [*before, "conversation_renewed", "turn_finished"]
        assert await facts() == ended
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'resuming' WHERE id = %s", (sid,))
        found.guest.emit(sid, "session.state", state("prompt_delivering", claude_session_id=third))
        assert await facts() == ended

    run(rig, body)


@pytest.mark.parametrize("program", ["claude-code", "codex-app-server"])
@pytest.mark.parametrize("repeated", ["idle", "prompt_delivering"])
@pytest.mark.parametrize("ahead", ["idle", "working", "suspended", "resuming"])
@pytest.mark.parametrize("split", [False, True])
def test_a_marked_new_conversation_is_a_fact_whatever_the_runner_committed_meanwhile(
    rig: Rig, program: str, repeated: str, ahead: str, split: bool
) -> None:
    """The runner commits `suspended` (an idle pause, a golden switch, a credit or quota pause) or the next
    `resuming` before it reads the record of the new conversation: it still reports it, once, with the new ID and
    without a transition or a turn's end, also in one read with the overflow and by a reader of a restarted daemon. An
    overflow a resume has overtaken carries no `renewal_watched`: the session may be on another VM before the rest is
    read."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        await marks_renewals(env)
        sid = session_id()
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET agent_program = %s WHERE id = %s", (program, sid))
        named = {"claude_session_id": CLAUDE_ID}
        found.guest.emit(sid, "session.state", state("prompt_delivering", **named))
        found.guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT, **named})
        found.guest.emit(sid, "session.state", state("idle", stop_error="invalid_request", **named))
        await consume(found, reader)
        async with env.pool.connection() as conn:
            await records_module.update(conn, sid, state=ahead)
        before = await found.transitions(sid)
        found.guest.emit(sid, "guest.error", {"code": "context_overflow"})
        if split:
            await consume(found, reader)
            row = await vm_records.get(env.pool, "vm-00000001")
            assert row is not None
            reader = VmJournal(found.session_env, row, handlers=HANDLERS)
        marked = state(repeated, claude_session_id=OTHER_CLAUDE_ID, conversation_renewed=True)
        found.guest.emit(sid, "session.state", marked)
        await consume(found, reader)
        assert reader.skipped == 0, found.lines
        mark = [] if ahead == "resuming" else ["renewal_watched"]
        assert await context_facts(found) == ["turn_failed", "overflow", *mark, "conversation_renewed"]
        local = await found.stored(sid)
        assert (local.state, local.claude_session_id) == (ahead, OTHER_CLAUDE_ID)
        assert await found.transitions(sid) == before

    run(rig, body)


@pytest.mark.parametrize("program", ["claude-code", "codex-app-server"])
@pytest.mark.parametrize("ahead", ["idle", "working", "suspended", "resuming"])
@pytest.mark.parametrize("marks", [True, False])
def test_the_guests_own_suspension_proves_that_its_journal_was_read(
    rig: Rig, program: str, ahead: str, marks: bool
) -> None:
    """`suspension_read` follows every fact before the guest's `suspended` record and the transition to it, whether that
    record or the runner's pause made it. A session that is `resuming` gets none, because the record may be of the
    suspension before the resume, and neither does one of a guest that marks no new conversation. Without the record -
    a VM that stopped or was lost - there is none either."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        if marks:
            await marks_renewals(env)
        sid = session_id()
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET agent_program = %s WHERE id = %s", (program, sid))
            await records_module.update(conn, sid, state=ahead, claude_session_id=CLAUDE_ID)
        if marks:
            renewed = state("idle", claude_session_id=OTHER_CLAUDE_ID, conversation_renewed=True)
            found.guest.emit(sid, "session.state", renewed)
            await consume(found, reader)
            assert await context_facts(found) == ["conversation_renewed"]
        before = len(await found.outbox())
        found.guest.emit(sid, "session.state", state("suspended"))
        await consume(found, reader)
        assert reader.skipped == 0, found.lines
        assert (await found.stored(sid)).state == "suspended"
        proven = marks and ahead != "resuming"
        told = [(kind, sent.get("state") or sent["detail"]) for kind, sent in (await found.outbox())[before:]]
        expected: list[tuple[str, Any]] = [] if ahead == "suspended" else [("session_transition", "suspended")]
        if proven:
            expected.append(("audit", {"fact": "suspension_read", "at": found.guest.records[-1].ts}))
        assert told == expected

    run(rig, body)


@pytest.mark.parametrize("program", ["claude-code", "codex-app-server"])
@pytest.mark.parametrize(
    ("ahead", "reported"),
    [
        ("resuming", ["sandbox_ready", "agent_starting", "prompt_delivering"]),  # a resume, and a restore elsewhere
        ("idle", ["idle"]),  # a reload that replaced a conversation without a turn
        ("idle", ["prompt_delivering"]),  # the same of a session that waits for its first prompt
        ("working", ["working"]),  # a first turn that ran again on a new conversation
        ("suspended", ["prompt_delivering"]),
    ],
)
def test_another_id_the_guest_does_not_mark_is_no_new_conversation(
    rig: Rig, program: str, ahead: str, reported: list[str]
) -> None:
    """Only the guest knows why a session has another conversation: without its mark the ID is stored, nothing else."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        await marks_renewals(env)
        sid = session_id()
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET agent_program = %s WHERE id = %s", (program, sid))
            await records_module.update(conn, sid, state=ahead, claude_session_id=CLAUDE_ID)
        for value in reported:
            found.guest.emit(sid, "session.state", state(value, claude_session_id=OTHER_CLAUDE_ID))
        await consume(found, reader)
        assert reader.skipped == 0, found.lines
        assert await context_facts(found) == []
        assert (await found.stored(sid)).claude_session_id == OTHER_CLAUDE_ID

    run(rig, body)


def test_an_answer_after_an_overflow_is_the_fact_answered(rig: Rig) -> None:
    """Review finding: a `usage` with `context_answered` (the gateway's first accepted request of the agent's loop after
    an overflow) becomes the fact `answered` with the record's time; a `usage` without it sends no fact."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        usage = {
            "request_id": "r",
            "model": "deepseek/deepseek-v4.1-flash-1017",
            **dict.fromkeys(usage_module.USAGE_COUNTS, 0),
            "context_window_tokens": 1,
            "request_bytes": 0,
            "response_bytes": 0,
            "status": 200,
        }
        found.guest.emit(sid, "usage", usage)
        found.guest.emit(sid, "usage", {**usage, "request_id": "s", "context_answered": True})
        await consume(found, reader)
        assert reader.skipped == 0, found.lines
        facts = [item for item in await found.of_kind("audit") if item["action"] == "session.context_fact"]
        assert [fact["detail"]["fact"] for fact in facts] == ["answered"]
        assert facts[0]["detail"]["at"] == found.guest.records[-1].ts
        assert (facts[0]["session_id"], facts[0]["result"]) == (sid, "ok")

    run(rig, body)


def test_a_normal_turn_end_is_the_fact_turn_finished(rig: Rig) -> None:
    """A turn that ends without an error tells the hub that the session got past an earlier overflow."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        found.guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT})
        found.guest.emit(sid, "session.state", state("idle"))
        await consume(found, reader)
        facts = [item["detail"] for item in await found.of_kind("audit") if item["action"] == "session.context_fact"]
        assert [fact["fact"] for fact in facts] == ["turn_finished"]
        assert facts[0]["at"] in {record.ts for record in found.guest.records}

    run(rig, body)


def test_a_turn_the_model_provider_refused_ends_with_the_class_as_its_reason(rig: Rig) -> None:
    """ADR-4581: the runner only carries the guest's error class - a rate limit, an overload, a server error, a refused
    sign-in or a billing refusal - as the reason of the turn end's `idle` transition, so the hub names the stop on the
    session and on its task. A finished turn and a class that is no refusal of the provider carry none."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        classes = ("rate_limit", "overloaded", "server_error", "authentication_failed", "billing_error")
        for ended in (*(state("idle", stop_error=name) for name in classes), state("idle", stop_error="unknown")):
            found.guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT})
            found.guest.emit(sid, "session.state", ended)
        found.guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT})
        found.guest.emit(sid, "session.state", state("idle"))
        await consume(found, reader)
        idle = [item for item in await found.of_kind("session_transition") if item["state"] == "idle"]
        assert [item.get("reason") for item in idle] == [*(f"model_{name}" for name in classes), None, None]

    run(rig, body)


def test_a_turn_end_the_guest_matched_against_the_hubs_rule_reaches_the_hub_as_its_version(rig: Rig) -> None:
    """ADR-1316 P9b: the guest names only the version of the hub's moved-target rule the final text matched; the runner
    carries it as the outbox audit `session.target_moved {rule, at}` and decides nothing. A failed turn, a repeated
    idle (an ID update) and a value that is no version carry nothing."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        for ended in (
            state("idle", moved_target=3),
            state("idle", stop_error="rate_limit", moved_target=5),
            state("idle", moved_target=True),
            state("idle", moved_target=0),
            state("idle", moved_target=4),
        ):
            found.guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT})
            found.guest.emit(sid, "session.state", ended)
        found.guest.emit(sid, "session.state", state("idle", moved_target=6))  # no turn end: the session is idle
        await consume(found, reader)
        audits = [item for item in await found.of_kind("audit") if item["action"] == "session.target_moved"]
        assert [item["detail"]["rule"] for item in audits] == [3, 4]
        assert audits[0]["detail"]["at"] in {record.ts for record in found.guest.records}
        assert (audits[0]["session_id"], audits[0]["result"]) == (sid, "ok")

    run(rig, body)


def test_an_early_stop_the_guest_found_reaches_the_hub_as_its_rule_and_kind(rig: Rig) -> None:
    """#2194: the guest names only the version of the hub's early-stop rule and the kind of the early stop; the runner
    carries it as the outbox audit `session.stopped_early {rule, cause, at}` and decides nothing, `at` the time of the
    turn end's own `idle` transition. A failed turn, a repeated idle (an ID update) and a value out of the guest's
    contract carry nothing."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        for ended in (
            state("idle", early_stop={"rule": 1, "cause": "question"}),
            state("idle", stop_error="rate_limit", early_stop={"rule": 1, "cause": "open"}),
            state("idle", early_stop={"rule": 0, "cause": "open"}),
            state("idle", early_stop={"rule": 1, "cause": "tired"}),
            state("idle", early_stop=1),
            state("idle", early_stop={"rule": 2, "cause": "announced"}),
        ):
            found.guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT})
            found.guest.emit(sid, "session.state", ended)
        found.guest.emit(sid, "session.state", state("idle", early_stop={"rule": 3, "cause": "open"}))  # no turn end
        await consume(found, reader)
        audits = [item for item in await found.of_kind("audit") if item["action"] == "session.stopped_early"]
        assert [(item["detail"]["rule"], item["detail"]["cause"]) for item in audits] == [
            (1, "question"),
            (2, "announced"),
        ]
        # the report names the device time of its own turn end's `idle` transition: the hub binds the case to it
        idle = [item for item in await found.of_kind("session_transition") if item["state"] == "idle"]
        assert audits[0]["detail"]["at"] == idle[0]["at"]
        assert (audits[0]["session_id"], audits[0]["result"]) == (sid, "ok")
        # #2310: and the number of its turn - every accepted prompt counts one, the failed and refused turns as well
        assert [item["detail"]["turn"] for item in audits] == [1, 6]

    run(rig, body)


def test_a_turn_end_the_guest_checked_reaches_the_hub_after_its_transition(rig: Rig) -> None:
    """ADR-4681 section 7: the runner carries the version of the rule the guest applied without a finding as
    `session.turn_checked {rule, scope}`, the scope only where the guest named one. A failed turn, a turn with an early
    stop, a repeated idle, an older guest and a value out of the guest's contract prove nothing."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        for ended in (
            state("idle", early_stop_checked=5),
            state("idle", stop_error="rate_limit", early_stop_checked=5),
            state("idle", early_stop={"rule": 5, "cause": "open"}, early_stop_checked=5),
            state("idle", early_stop_checked=0),
            state("idle", early_stop_checked=True),
            state("idle"),
            state("idle", early_stop_checked=6, early_stop_scope="work"),
            state("idle", early_stop_checked=6, early_stop_scope="only"),
            state("idle", early_stop_checked=6, early_stop_scope="other"),  # out of the contract: none is named
        ):
            found.guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT})
            found.guest.emit(sid, "session.state", ended)
        found.guest.emit(sid, "session.state", state("idle", early_stop_checked=7))  # no turn end
        await consume(found, reader)
        audits = [item for item in await found.of_kind("audit") if item["action"] == "session.turn_checked"]
        scoped = [{"rule": 6, "scope": "work"}, {"rule": 6, "scope": "only"}]
        assert [item["detail"] for item in audits] == [{"rule": 5}, *scoped, {"rule": 6}]
        assert (audits[0]["session_id"], audits[0]["result"]) == (sid, "ok")

    run(rig, body)


def test_every_accepted_prompt_of_a_main_session_counts_a_turn(rig: Rig) -> None:
    """#2310, Review 2 of #2194 finding 1: the runner counts the turns of a main session in its store
    (`records.turn_began`, `runner.session_turn`) from the guest's `prompt_accepted` alone - a prompt of the queue,
    text typed into the pane and a prompt of the platform alike - so the count names a typed turn that no queue row
    knows. A state record that begins no turn counts none, and an early stop on such a record is reported for no turn
    end."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        found.guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT})
        found.guest.emit(sid, "session.state", state("idle"))
        typed = {"state": "prompt_accepted", "prompt_id": TYPED, "at": AT}  # a prompt nobody delivered: typed text
        found.guest.emit(sid, "session.state", typed)
        found.guest.emit(sid, "session.state", state("idle"))
        found.guest.emit(sid, "session.state", state("idle"))  # an ID update: no turn
        await consume(found, reader)
        async with env.pool.connection() as conn:
            assert await records_module.turn_of(conn, sid) == 2
            assert await records_module.turn_of(conn, OTHER_SESSION) == 0
        found.guest.emit(sid, "session.state", state("idle", early_stop={"rule": 1, "cause": "open"}))  # no turn end
        await consume(found, reader)
        audits = [item for item in await found.of_kind("audit") if item["action"] == "session.stopped_early"]
        assert audits == []

    run(rig, body)


def test_an_early_stop_at_a_turn_end_the_store_counted_no_turn_of_is_not_reported(rig: Rig) -> None:
    """#2310, Review 1: a main session's turn end that names an early stop while the runner's store counts no turn of
    the session (`runner.session_turn` wiped since its prompt was accepted) is reported for no turn
    (`journal.stopped_early`): nothing names the turn the hub's continuation would answer. The turn end itself is
    carried, and the next counted turn is reported again."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        early = state("idle", early_stop={"rule": 1, "cause": "question"})
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        found.guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT})
        await consume(found, reader)
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.session_turn WHERE session_id = %s", (sid,))
            assert await records_module.turn_of(conn, sid) == 0
        found.guest.emit(sid, "session.state", early)
        await consume(found, reader)
        audits = [item for item in await found.of_kind("audit") if item["action"] == "session.stopped_early"]
        assert audits == []
        idle = [item for item in await found.of_kind("session_transition") if item["state"] == "idle"]
        assert len(idle) == 1  # the turn ended: only its early stop is left out
        found.guest.emit(sid, "session.state", {"state": "prompt_accepted", "prompt_id": TASK, "at": AT})
        found.guest.emit(sid, "session.state", early)
        await consume(found, reader)
        audits = [item for item in await found.of_kind("audit") if item["action"] == "session.stopped_early"]
        assert [(item["detail"]["cause"], item["detail"]["turn"]) for item in audits] == [("question", 1)]

    run(rig, body)


def test_the_tools_at_the_agent_are_a_measured_start_step(rig: Rig) -> None:
    """HOT-09: `session.tools_ready` changes no state and sends nothing; the start logs its own step `tools_ready`
    between `agent_starting` and `prompt_delivering`."""

    async def body(env: Any) -> None:
        found, reader = await started(env)
        sid = session_id()
        found.guest.emit(sid, "session.tools_ready", {"tools": 17, "at": AT})
        found.guest.emit(OTHER_SESSION, "session.tools_ready", {"tools": 17, "at": AT})  # not this VM's session
        found.guest.emit(sid, "session.state", state("prompt_delivering"))
        await consume(found, reader)
        assert reader.skipped == 0
        steps = [line.split(" step=")[1].split(" ")[0] for line in found.lines if "start_step" in line]
        assert steps[-2:] == ["tools_ready", "prompt_delivering"]
        assert (await found.transitions(sid))[-1] == ("prompt_delivering", None)
        assert [header["kind"] for header, _ in await found.pushed_events()] == []

    run(rig, body)
