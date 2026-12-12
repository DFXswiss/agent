"""U-RUN-contexts HOT-48: a paused main session whose VM runs full continues on another VM of the workgroup from its
checkpoint (`prompts.resume`, `contexts.restore`; 05-runner.md section 3.3.1 "Preferred VMs").

The VM manager leaves a full preferred VM when nothing live ties the session there
(`tests/platform/runner/vm/test_preferred_room.py`); `FakeVms.full` stands for such a VM, so the resume that prefers
the session's own VM gets another one and the session is restored there - the path a VM set aside takes (HOT-34).
"""

from __future__ import annotations

from typing import Any

from agent_runner.contexts.restore import RESTORED
from agent_runner.prompts.resume import Resumer
from agent_runner.vm.lifecycle import Bond

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import session_id
from .test_checkpoint import observe
from .test_restore import TS, checkpointed


def test_a_session_on_a_full_vm_is_restored_on_another_vm(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, object_id = await checkpointed(env)
        sid = session_id(1)
        await ck.pk.set_state(sid, "suspended")
        paused = await ck.pk.session(sid)
        old = paused.vm_id
        assert old is not None
        vms = ck.pk.kit.vms
        vms.full.add(old)

        assert await Resumer(ck.pk.kit.session_env).resume(paused) == "resumed"
        assert vms.bonds[-1] == Bond(sid, paused.task_id, 0, old)  # the resume names its own VM and its task
        moved = (await ck.pk.session(sid)).vm_id
        assert moved is not None
        assert moved != old
        [create] = [value for name, value in ck.guest.calls if name == "create_session"]
        assert create["restore"]["object_id"] == object_id
        assert "resume_claude_session_id" not in create
        assert "your workspace starts empty, because the platform stores no copies of code" in create["restore"]["note"]
        await observe(ck, sid, state="agent_starting", at=TS)
        [audit] = await ck.audits(RESTORED)
        assert audit["detail"] == {"object_id": object_id, "workspace": "full", "stale": False}

    run(rig, body)
