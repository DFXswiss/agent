"""Request amender of the work VM area (`sessions.extensions`, `<area>/session_request.py:AMENDERS`; ADR-1836).

While the hub caps ordinary work VMs (`work_max_cpus` of the device state, the switch `work_vm_one_core`), a session
learns it at every start, also a resumed one: one line of the harness context says that its work VMs - `workvm_exec`,
`workvm_browse`, `workvm.request` and the platform browser - have exactly that many cores and that a larger `cpus` or
resource declaration is refused. It does not name `test.run`, whose test VM is no work VM of the rule (ADR-2054 as
corrected on 2026-12-24), and offers no larger work VM, since none is offered (the owner's decision of 2026-12-22:
"grössere arbeits vm dürfen gar nicht angeboten werden"). The tool descriptions and the rules
name the rule and point to this line; a guest with the change HARNESS-CORE gets no line, since its topic `work-vm` names
the size of a work VM. Without a cap nothing is added and a session works as before. An unreadable cap
adds nothing: the runner then refuses every ordinary start and job with `work_cap.MISSING`, which says why.
"""

from __future__ import annotations

from typing import Any

from agent_runner.sessions.extensions import RequestAmender
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents.guest_features import HARNESS_CORE, current_guest
from agent_runner.workvm import work_cap


def harness_line(cap: int) -> str:
    """The line of the harness context while the hub caps the work VMs at `cap` cores."""
    return (
        f"Work VM size: every work VM of this session (workvm_exec, workvm_browse, workvm.request and the platform"
        f" browser) has exactly {cap} CPU core. A cpus other than {cap} is refused with vm_size_invalid, and a"
        f" resource declaration (agent-resources) above {cap} is refused as well (params_invalid of workvm_exec and"
        f" workvm_browse, vm_size_invalid of workvm.request), so name no size."
    )


async def amend(context: Any, session: LocalSession, request: dict[str, Any]) -> None:
    from agent_runner.workvm.service import existing  # noqa: PLC0415 - the service imports the session area

    workvms = existing(context)
    if workvms is None:
        return
    try:
        cap = workvms.deps.work_max_cpus()
    except work_cap.CapMissing:
        return  # every ordinary start and job is refused with `work_cap.MISSING`, which says so itself
    if cap is None or not cap.holds("task"):
        return
    if await current_guest(context.pool, session.vm_id, HARNESS_CORE):
        return
    harness = request["harness"]
    line = harness_line(cap.cpus)
    harness["context_markdown"] = str(harness["context_markdown"]).rstrip("\n") + "\n" + line


AMENDERS = [RequestAmender("workvm.size", amend, on_resume=True)]
