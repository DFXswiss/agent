"""U-RUN-operations: a turn typed into a session's pane uses the platform's operations like a prompt of the task
(KONZEPT E-71, ADR-636).

The typed turn goes through the real journal: the guest's `session.state prompt_accepted` with a fresh prompt ID (no
delivery, no continuation) while bob's terminal connection is paired with `write` (`terminal.attached.writing`), then
the `operation.request` records of the turn, the pipeline's checks (the real pre-check of `test.run`), the hub's
registration and the executors. Bob is named as `triggered_by`, nothing is refused for want of a person; with nobody
attached the same steps run without a name. Here the executors only record what reached them; the same journal runs
the real executors end to end in `github/test_checkout.py` (`github.checkout` against the GitHub double),
`mail/test_typed_turn_mail.py` (`mail.find` against the mail double) and `workvm/test_typed_turn_testrun.py`
(`test.run` on the fake work VMs).
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.credentials import session_state as acting_state
from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.client import JournalRecord
from agent_runner.operations import records
from agent_runner.operations.journal import HANDLERS as OPERATION_HANDLERS
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.journal import HANDLERS as SESSION_HANDLERS
from agent_runner.terminal import attached
from agent_runner.workvm.op_prechecks import PRECHECKS as WORKVM_PRECHECKS

from ..credentials.kit import BOB
from ..reconcile.rig import Rig
from .kit import REQUESTED_AT, OKit, run, setup

MAIL = {"mailbox": "signup", "limit": 1}
TEST_RUN = {"kind": "unit", "command": "pytest -q"}


class Typed:
    """A main session whose guest journal runs through the session and operation handlers and the acting-user
    observer, as in the daemon."""

    def __init__(self, kit: OKit, sid: str) -> None:
        self.kit = kit
        self.sid = sid

    async def journal(self, kind: str, body: dict[str, Any]) -> None:
        kit = self.kit
        kit.seq += 1
        reader = VmJournal(
            kit.kit.session_env,
            await kit.vm(),
            handlers={**SESSION_HANDLERS, **OPERATION_HANDLERS},
            observers=acting_state.OBSERVERS,
        )
        await reader.handle([JournalRecord(seq=kit.seq, ts=REQUESTED_AT, session_id=self.sid, kind=kind, body=body)])

    async def typed(self) -> None:
        """Text typed into the pane and taken by Claude Code: the guest accepts it under a fresh prompt ID."""
        await self.journal("session.state", {"state": "idle", "at": REQUESTED_AT})
        await self.journal("session.state", {"state": "prompt_accepted", "prompt_id": uuid7(), "at": REQUESTED_AT})

    async def run(self, op_type: str, params: dict[str, Any]) -> records.Operation:
        op_id = uuid7()
        body = {
            "pending_id": uuid7(),
            "operation_id": op_id,
            "type": op_type,
            "params": params,
            "requested_at": REQUESTED_AT,
            "local_check": "passed",
        }
        await self.journal("operation.request", body)
        await self.kit.pipeline.process(op_id)
        return await self.kit.op(op_id)


def test_a_typed_turn_runs_mail_and_test_runs_like_a_prompt_and_names_the_writer(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Any) -> None:
        executed: list[tuple[str, str | None]] = []

        async def executor(ctx: Any) -> dict[str, Any]:
            executed.append((ctx.operation.type, ctx.operation.actor_id))
            return {}

        kit = await setup(env, executors={"mail.find": executor, "test.run": executor}, prechecks=WORKVM_PRECHECKS)
        typed = Typed(kit, await kit.session(actor=None))
        with attached.writing(typed.sid, BOB):  # bob's window, paired with `write` by the hub
            await typed.typed()
            mail = await typed.run("mail.find", MAIL)
            test_run = await typed.run("test.run", TEST_RUN)
        assert [(op.state, op.actor_id) for op in (mail, test_run)] == [("succeeded", BOB)] * 2
        assert [request["triggered_by"] for request in kit.hub.requests] == [BOB, BOB]
        # bob left long ago, nobody is attached: the same steps, nobody named
        later = attached.CLOCK() + attached.GRACE_SECONDS + 1
        monkeypatch.setattr(attached, "CLOCK", lambda: later)
        await typed.typed()
        anonymous = await typed.run("test.run", TEST_RUN)
        assert (anonymous.state, anonymous.actor_id) == ("succeeded", None)
        assert "triggered_by" not in kit.hub.requests[-1]
        assert executed == [("mail.find", BOB), ("test.run", BOB), ("test.run", None)]

    run(rig, body)


def test_a_typed_turn_registers_its_subagent_request_without_the_writer(rig: Rig) -> None:
    """ADR-636 point 5, ADR-631 section 7: the hub hands the `triggered_by` of a `subagent.request` or
    `subagent.instruct` to a child on another device, so a typed turn's guess is not reported for them
    (`register.CHILD_TYPES`); its other operations still name the writer for the audit."""

    async def body(env: Any) -> None:
        async def executor(_ctx: Any) -> dict[str, Any]:
            return {}

        kit = await setup(env, executors={"mail.find": executor, "subagent.request": executor})
        typed = Typed(kit, await kit.session(actor=None))
        kit.hub.decisions.append({"state": "accepted", "child_session_id": uuid7()})
        with attached.writing(typed.sid, BOB):
            await typed.typed()
            child = await typed.run("subagent.request", {"purpose": "Review", "prompt": "Review PR 7."})
            assert (child.state, child.actor_id, child.actor_typed) == ("succeeded", BOB, True), child.answer
            assert "triggered_by" not in kit.hub.requests[-1]
            await typed.run("mail.find", MAIL)
            assert kit.hub.requests[-1]["triggered_by"] == BOB

    run(rig, body)
