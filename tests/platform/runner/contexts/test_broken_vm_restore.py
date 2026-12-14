"""U-RUN-contexts HOT-34: a paused session whose VM was set aside after a failed restart continues on another VM of
the workgroup from its checkpoint (`prompts.resume`, `contexts.restore`; 05-runner.md section 3.3).

The VM manager never takes a VM set aside (`tests/platform/runner/vm/test_broken.py`); `FakeVms` follows the same rule,
so the resume that prefers the session's own VM gets another one and the session is restored there.
"""

from __future__ import annotations

from typing import Any

from agent_runner.contexts.restore import RESTORED
from agent_runner.prompts.resume import Resumer
from agent_runner.vm import records as vm_records

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import session_id
from .test_checkpoint import observe
from .test_restore import TS, checkpointed


def test_a_session_on_a_vm_set_aside_is_restored_on_a_new_vm(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, object_id = await checkpointed(env)
        sid = session_id(1)
        await ck.pk.set_state(sid, "suspended")
        old = (await ck.pk.session(sid)).vm_id
        assert old is not None
        # the VM was stopped while the session was paused; its restart timed out twice and it was set aside
        await vm_records.update(env.pool, old, state="stopped")
        assert await vm_records.mark_broken(env.pool, old, "lima_timeout", ck.contexts.now())

        assert await Resumer(ck.pk.kit.session_env).resume(await ck.pk.session(sid)) == "resumed"
        assert ck.pk.kit.vms.calls[-1]["prefer"][0] == old  # the resume asked for its own VM first
        moved = (await ck.pk.session(sid)).vm_id
        assert moved is not None
        assert moved != old
        [create] = [value for name, value in ck.guest.calls if name == "create_session"]
        assert create["restore"]["object_id"] == object_id
        assert "resume_claude_session_id" not in create
        note = create["restore"]["note"]
        assert "on another VM of this device" in note
        assert "your workspace starts empty, because the platform stores no copies of code" in note
        await observe(ck, sid, state="agent_starting", at=TS)
        [audit] = await ck.audits(RESTORED)
        assert audit["detail"] == {"object_id": object_id, "workspace": "full", "stale": False}

    run(rig, body)
