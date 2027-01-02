"""U-RUN-contexts HOT-48, rule E-110: a paused main session for which the hub names another VM than its own continues
there from its checkpoint (`prompts.resume`, `contexts.restore`; 05-runner.md section 3.3). Whether its own VM has room
is the hub's judgement; the device only carries the order out.
"""

from __future__ import annotations

from typing import Any

from agent_runner.contexts.restore import RESTORED
from agent_runner.prompts.resume import Resumer

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import OTHER_VM, session_id
from .test_checkpoint import observe
from .test_restore import TS, checkpointed


def test_a_session_is_restored_on_the_other_vm_the_hub_names(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, object_id = await checkpointed(env)
        sid = session_id(1)
        await ck.pk.set_state(sid, "suspended")
        paused = await ck.pk.session(sid)
        old = paused.vm_id
        assert old is not None
        ck.pk.name_vm(sid, OTHER_VM)

        assert await Resumer(ck.pk.kit.session_env).resume(paused) == "resumed"
        moved = (await ck.pk.session(sid)).vm_id
        assert (moved, moved != old) == (OTHER_VM.id, True)
        [create] = [value for name, value in ck.guest.calls if name == "create_session"]
        assert create["restore"]["object_id"] == object_id
        assert "resume_claude_session_id" not in create
        assert "your workspace starts empty, because the platform stores no copies of code" in create["restore"]["note"]
        await observe(ck, sid, state="agent_starting", at=TS)
        [audit] = await ck.audits(RESTORED)
        assert audit["detail"] == {"object_id": object_id, "workspace": "full", "stale": False}

    run(rig, body)
