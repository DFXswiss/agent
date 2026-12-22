"""Request amender of the work VM area (`sessions.extensions`, `<area>/session_request.py:AMENDERS`; ADR-1836).

While the hub caps ordinary work VMs (`work_max_cpus` of the device state, the switch `work_vm_one_core`), a session
learns it at every start, also a resumed one: one line of the harness context says that its work VMs - `workvm_exec`,
`workvm_browse`, `workvm.request` and the platform browser - have exactly that many cores and that a larger `cpus` or
resource declaration is refused. The line names `test.run` as held to the same cap only while the hub names the scope
`run` among the capped scopes (`work_cap_scopes`; ADR-2054, the switch `work_vm_one_core_all`); the runner names only
what the hub named (rule E-76). Neither line offers a larger work VM, since none is offered (the owner's decision of
2026-12-22, ADR-2054: "grössere arbeits vm dürfen gar nicht angeboten werden"). The tool descriptions and the rules
name the rule and point to this line; without a cap nothing is added and a session works as before. An unreadable cap
adds nothing: the runner then refuses every ordinary start and job with `work_cap.MISSING`, which says why.
"""

from __future__ import annotations

from typing import Any

from agent_runner.sessions.extensions import RequestAmender
from agent_runner.sessions.records import LocalSession
from agent_runner.workvm import work_cap
from agent_runner.workvm.manager import RUN_SCOPE


def harness_line(cap: int, *, run: bool = False) -> str:
    """The line of the harness context while the hub caps the work VMs at `cap` cores; `run`: the hub names the scope
    `run` among the capped scopes, so `test.run` is held to the cap as well (ADR-2054)."""
    if not run:
        return (
            f"Work VM size: every work VM of this session (workvm_exec, workvm_browse, workvm.request and the platform"
            f" browser) has exactly {cap} CPU core. A cpus other than {cap} is refused with vm_size_invalid, and a"
            f" resource declaration (agent-resources) above {cap} is refused as well (params_invalid of workvm_exec and"
            f" workvm_browse, vm_size_invalid of workvm.request), so name no size."
        )
    return (
        f"Work VM size: every work VM of this session (workvm_exec, workvm_browse, workvm.request, test.run and the"
        f" platform browser) has exactly {cap} CPU core, 2 GiB RAM and 15 GiB disk (owner decision of 2026-12-22,"
        f" KONZEPT E-96, ADR-2054); no larger work VM is offered. A cpus other than {cap} is refused with"
        f" vm_size_invalid, and a resource declaration (agent-resources) above {cap} is refused as well (params_invalid"
        f" of workvm_exec and workvm_browse, vm_size_invalid of workvm.request and test.run), so name no size and lower"
        f" a declaration to cpus={cap} or remove it; a test that cannot run on {cap} core and its 2 GiB of RAM is an"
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
    line = harness_line(cap.cpus, run=cap.holds(RUN_SCOPE))
    harness["context_markdown"] = str(harness["context_markdown"]).rstrip("\n") + "\n" + line


AMENDERS = [RequestAmender("workvm.size", amend, on_resume=True)]
