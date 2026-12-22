"""Request amender of the work VM area (`sessions.extensions`, `<area>/session_request.py:AMENDERS`; ADR-1836).

While the hub caps ordinary work VMs (`work_max_cpus` of the device state, the switch `work_vm_one_core`), a session
learns it at every start, also a resumed one: one line of the harness context says that its work VMs - `workvm_exec`,
`workvm_browse`, `workvm.request` and the platform browser - have exactly that many cores, that a larger `cpus` or
resource declaration is refused, and that `test.run` keeps its sizes. While the hub names the scope `run` among the
capped scopes as well (ADR-2054, the switch `work_vm_one_core_all`, the owner's decision of 2026-12-22), the line says
instead that `test.run` is held to the same cap and names that rule. The tool descriptions and the rules name the rule
and point to this line; without a cap nothing is added and a session works as before. An unreadable cap adds nothing:
the runner then refuses every ordinary start and job with `work_cap.MISSING`, which says why.
"""

from __future__ import annotations

from typing import Any

from agent_runner.sessions.extensions import RequestAmender
from agent_runner.sessions.records import LocalSession
from agent_runner.workvm import work_cap


def harness_line(cap: int, *, run: bool = False) -> str:
    """The line of the harness context while the hub caps ordinary work VMs at `cap` cores; `run`: the hub caps the
    test VM of `test.run` too (ADR-2054)."""
    line = (
        f"Work VM size: every work VM of this session (workvm_exec, workvm_browse, workvm.request and the platform"
        f" browser) has exactly {cap} CPU core for now; a cpus or resource declaration (agent-resources) above {cap}"
        f" is refused (params_invalid of workvm_exec and workvm_browse, vm_size_invalid of workvm.request), so name no"
        f" size."
    )
    if not run:
        return f"{line} Tests that need more cores run with request_operation type test.run, which keeps its sizes."
    return (
        f"{line} The same cap holds for test.run (owner decision of 2026-12-22, KONZEPT E-96, ADR-2054): a cpus or"
        f" resource declaration above {cap} is refused with vm_size_invalid there as well, so name no size and lower"
        f" the declaration to cpus={cap} or remove it; a test that cannot run on {cap} core and its 2 GiB of RAM is an"
        f" open decision of the owner."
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
    line = harness_line(cap.cpus, run=cap.holds(work_cap.RUN))
    harness["context_markdown"] = str(harness["context_markdown"]).rstrip("\n") + "\n" + line


AMENDERS = [RequestAmender("workvm.size", amend, on_resume=True)]
