"""The most cores of an ordinary work VM, as the hub names it (ADR-1836; 13-work-vm.md section 2.3).

The hub names the cap in the device state (`work_max_cpus`, `agent_hub.sessions.work_cap`: 1 while the switch
`work_vm_one_core` is on); the runner applies it and has none of its own (rule E-76, ADR-820). Without the field (an
older hub, which has no such decision) or with null (the switch off) the sizes of the class table apply; a value in
another form is a visible failure (`CapMissing`, `decision_missing work_max_cpus`): no new ordinary work VM and no new
job starts then, never a silent default in either direction.

**Ordinary** is every work VM a session works in: the task and session VMs (scopes `task`, `session`) of
`workvm.request`, `workvm_exec` and `workvm_browse`, of main sessions and subagents alike, and the platform browser
(scope `browser`). **Exempt** are only the VMs the runner's own executors start for one dedicated run: the test VM of
one `test.run` (scope `run`, `agent_runner.workvm.testrun`) and the VM of one CI check (scope `ci`,
`agent_runner.ci.area`). A scope is set by the runner's code, never by a caller: `workvm.request` takes only `task` and
`session` (`ops/workvm.request.params.json`), so no label, command, kind or declaration of a session makes a VM exempt.
The login VMs of the providers (scope `login`) are no work VMs of a session and keep their size.

`refusal` is the sentence of the refusal of a larger size, `drain` the one of a larger ordinary VM that exists from
before the switch: it takes no new job, but every tool that collects results or files (`workvm_output`, `workvm_kill`,
`workvm_sync`, `workvm_status`) and `workvm.release` stay.
"""

from __future__ import annotations

from collections.abc import Mapping

from agent_runner.workvm import resources

FIELD = "work_max_cpus"
ORDINARY_SCOPES = frozenset({"task", "session", "browser"})
"""The scopes of ordinary work VMs (module docstring)."""
EXEMPT_SCOPES = frozenset({"run", "ci"})
"""The scopes of the dedicated test VMs (module docstring): one `test.run`, one CI check."""


class CapMissing(Exception):
    """The device state names `work_max_cpus` in a form the runner cannot apply (rule E-76, ADR-820 §4 and §5)."""


MISSING = (
    "decision_missing work_max_cpus: the platform's size rule of work VMs is unreadable on this device, so no new work"
    " VM and no new job starts now. Try again in a minute; when it stays, tell the person."
)
"""The sentence of the refusal while the cap is unreadable (printable ASCII)."""
TESTS = (
    " Tests that need more cores run in a test VM of test.run, which keeps its sizes (cpus 1, 2, 4, 8 or 12):"
    " request test.run with the command instead."
)


def of(desired: Mapping[str, object] | None) -> int | None:
    """The cap the device state names: None when the hub names none (null: the switch off; absent: an older hub).
    `CapMissing` for any value other than a whole number of at least 1, and while the runner holds no device state at
    all (`desired` None, after a restart before the hub answered): a start then never escapes a cap it has not read."""
    if desired is None:
        raise CapMissing("no device state yet")
    found = desired.get(FIELD)
    if found is None:
        return None
    if type(found) is not int or found < 1:
        raise CapMissing(f"{FIELD} is {type(found).__name__}")
    return found


def reports_purpose(desired: Mapping[str, object] | None) -> bool:
    """The hub takes the purpose of a work VM in its metric samples (`report_vm_purpose` of the device state, ADR-1836
    section 4): only then does a sample name it, so an older hub never gets a field it refuses."""
    return (desired or {}).get("report_vm_purpose") is True


PURPOSES = {"run": "test_run", "ci": "ci"}
"""The purpose a work VM's metric sample names by its scope (ADR-1836 section 4); every other scope is `work`."""
WORK = "work"


def purpose(scope: str) -> str:
    """The purpose of a work VM of `scope`: `test_run` (the test VM of one `test.run`), `ci` (the VM of one CI check),
    else `work`. Only the scope counts, which the runner's own executors set - never a size, a name or a label."""
    return PURPOSES.get(scope, WORK)


def ordinary(scope: str) -> bool:
    """A VM of `scope` is an ordinary work VM (module docstring)."""
    return scope in ORDINARY_SCOPES


def refusal(cap: int, cpus: int, asked: str) -> str:
    """The sentence of a refused size: `asked` names what asked for `cpus` cores (the call's cpus, a resource
    declaration with its file and line)."""
    return resources.printable(
        f"Work VMs have exactly {cap} CPU core for now (the platform's one-core rule for ordinary work VMs);"
        f" {asked} asks for {cpus}. Call again without cpus, or with cpus {cap}, and lower the resource declaration"
        f" (agent-resources) to cpus={cap} or remove it.{TESTS}"
    )


def drain(cap: int, workvm_id: str, cpus: int) -> str:
    """The sentence for a larger ordinary VM from before the rule: no new job; collect, then release."""
    return resources.printable(
        f"Work VMs have exactly {cap} CPU core for now (the platform's one-core rule for ordinary work VMs), and your"
        f" work VM {workvm_id} has {cpus}: it starts no new job. Its running jobs go on and its files stay: follow"
        f" them with workvm_output, bring files back with workvm_sync direction from_vm, then release it with"
        f" request_operation type workvm.release; the next call gets a {cap}-core work VM.{TESTS}"
    )
