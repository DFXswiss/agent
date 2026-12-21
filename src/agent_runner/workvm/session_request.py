"""Request amender of the work VM area (`sessions.extensions`, `<area>/session_request.py:AMENDERS`; ADR-1836).

While the hub caps ordinary work VMs (`work_max_cpus` of the device state, the switch `work_vm_one_core`), a session
learns it at every start, also a resumed one: one line of the harness context says that its work VMs - `workvm_exec`,
`workvm_browse`, `workvm.request` and the platform browser - have exactly that many cores, that a larger `cpus` or
resource declaration is refused, and that `test.run` keeps its sizes. The tool descriptions and the rules name the rule
and point to this line; without a cap nothing is added and a session works as before. An unreadable cap adds nothing:
the runner then refuses every ordinary start and job with `work_cap.MISSING`, which says why.
"""

from __future__ import annotations

from typing import Any

from agent_runner.sessions.extensions import RequestAmender
from agent_runner.sessions.records import LocalSession
from agent_runner.workvm import work_cap


def harness_line(cap: int) -> str:
    """The line of the harness context while the hub caps ordinary work VMs at `cap` cores."""
    return (
        f"Work VM size: every work VM of this session (workvm_exec, workvm_browse, workvm.request and the platform"
        f" browser) has exactly {cap} CPU core for now; a cpus or resource declaration (agent-resources) above {cap}"
        f" is refused (params_invalid of workvm_exec and workvm_browse, vm_size_invalid of workvm.request), so name no"
        f" size. Tests that need more cores run with request_operation type test.run, which keeps its sizes."
    )


async def amend(context: Any, _session: LocalSession, request: dict[str, Any]) -> None:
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
    harness = request["harness"]
    harness["context_markdown"] = str(harness["context_markdown"]).rstrip("\n") + "\n" + harness_line(cap.cpus)


AMENDERS = [RequestAmender("workvm.size", amend, on_resume=True)]
