"""The most cores of an ordinary work VM, as the hub names it (ADR-1836; 13-work-vm.md section 12.0a).

The hub names the cap in the device state: `work_max_cpus` (1 while the switch `work_vm_one_core` is on) and the
scopes it holds for, `work_cap_scopes` (`agent_hub.sessions.work_cap`); the runner applies both and has neither of its
own (rule E-76, ADR-820). Without `work_max_cpus` (an older hub, which has no such decision) or with null (the switch
off) the sizes of the class table apply. A value in another form, a cap without its scopes, and no device state at all
(after a restart before the hub answered) are a visible failure (`CapMissing`, `decision_missing work_max_cpus`): no
new work VM of a capped scope and no new job on one starts then, never a silent default in either direction.

The scope of a VM is set by the runner's code, never by a caller: `workvm.request` takes only `task` and `session`
(`ops/workvm.request.params.json`), the test VM of one `test.run` has `run` (`agent_runner.workvm.testrun`) and the VM
of one CI check `ci` (`agent_runner.ci.area`). So no label, command, kind or declaration of a session moves a VM out
of the scopes the hub caps.

`refusal` is the sentence of the refusal of a larger size, `drain` the one of a larger capped VM that exists from
before the switch: it takes no new job, but every tool that collects results or files (`workvm_output`, `workvm_kill`,
`workvm_sync`, `workvm_status`) and `workvm.release` stay.

The hub names no scope `run`: the test VM of one `test.run` is no work VM of the rule (counted in by a wrong reading of
the owner's words, corrected on 2026-12-24, ADR-2054). An older hub with the switch `work_vm_one_core_all` on still
names it, and the runner applies what the hub names.

A work start names its scope to the hub while the device state carries `work_start_scope` (`start_scope`), and the
hub names it in the order of a placement: the target holds a placed VM by that scope (`placed_scope`) to the cap and
the bound of its kind, and samples it with the purpose of that scope (contracts/changes/ML-18-PLACED-VM-SCOPE.md).

No sentence offers a larger work VM (the owner's decision of 2026-12-22, in the owner's words: "es sollen nur 1 core
arbeits vm erlaubt sein, grössere arbeits vm dürfen gar nicht angeboten werden"); each names the rule (`CLOSING`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from agent_runner.workvm import resources

FIELD = "work_max_cpus"
SCOPES_FIELD = "work_cap_scopes"


@dataclass(frozen=True)
class Cap:
    """The hub's cap: the most cores of a work VM of one of `scopes`."""

    cpus: int
    scopes: frozenset[str]

    def holds(self, scope: str) -> bool:
        return scope in self.scopes


class CapMissing(Exception):
    """The device state names the cap in a form the runner cannot apply (rule E-76, ADR-820 §4 and §5)."""


MISSING = (
    "decision_missing work_max_cpus: the platform's size rule of work VMs is unreadable on this device, so no new work"
    " VM and no new job starts now. Try again in a minute; when it stays, tell the person."
)
"""The sentence of the refusal while the cap is unreadable (printable ASCII)."""


CLOSING = (
    " No larger work VM is offered (owner decision of 2026-12-22, KONZEPT E-97, ADR-2054); tests run in a test VM of"
    " test.run."
)
"""The closing sentence of every refusal: the rule, and where tests run (ADR-1594)."""


def of(desired: Mapping[str, object] | None) -> Cap | None:
    """The cap the device state names: None when the hub names none (null: the switch off; absent: an older hub).
    `CapMissing` for a cap that is no whole number of at least 1, for one without a list of scope names, and while the
    runner holds no device state at all (`desired` None): a start never escapes a cap it has not read."""
    if desired is None:
        raise CapMissing("no device state yet")
    found = desired.get(FIELD)
    if found is None:
        return None
    if type(found) is not int or found < 1:
        raise CapMissing(f"{FIELD} is {type(found).__name__}")
    scopes = desired.get(SCOPES_FIELD)
    if not isinstance(scopes, list) or not scopes or not all(isinstance(item, str) and item for item in scopes):
        raise CapMissing(f"{SCOPES_FIELD} is no list of scopes")
    return Cap(found, frozenset(scopes))


def reports_purpose(desired: Mapping[str, object] | None) -> bool:
    """The hub takes the purpose of a work VM in its metric samples (`report_vm_purpose` of the device state, ADR-1836
    section 4): only then does a sample name it, so an older hub never gets a field it refuses."""
    return (desired or {}).get("report_vm_purpose") is True


def reports_assignment(desired: Mapping[str, object] | None) -> bool:
    """The hub takes the assignment of a work VM in its metric samples (`report_vm_assignment` of the device state,
    contracts/changes/FLEET-ASSIGNMENT.md): only then does a sample name it, so an older hub never gets a field it
    refuses."""
    return (desired or {}).get("report_vm_assignment") is True


def reports_host_cpu(desired: Mapping[str, object] | None) -> bool:
    """The hub takes the split of the device's CPU in its metric sample (`report_host_cpu` of the device state,
    contracts/changes/HOST-CPU-SPLIT.md): only then does the sample name it, so an older hub never gets a field it
    refuses."""
    return (desired or {}).get("report_host_cpu") is True


def reports_job_disk(desired: Mapping[str, object] | None) -> bool:
    """The hub takes the disk record of a job in the item `job_memory` (`report_job_disk` of the device state,
    contracts/changes/JOB-DISK.md): only then does the runner ask the work VM for it and name it, so an older hub never
    gets a field it refuses."""
    return (desired or {}).get("report_job_disk") is True


def names_scope(desired: Mapping[str, object] | None) -> bool:
    """The hub takes the scope of a work start and names it in the orders of a placement (`work_start_scope` of the
    device state, contracts/changes/ML-18-PLACED-VM-SCOPE.md): only then does a work start name it, so an older hub
    never gets a field it refuses, and only then is an order without it an ordinary work VM (`placed_scope`)."""
    return (desired or {}).get("work_start_scope") is True


SCOPES = frozenset({"task", "session", "browser", "run"})
"""The scopes a work start names (`contracts/api/device-work-start.request.json`): those of the work VMs a session's
device asks the hub for. A login VM and the VM of a CI check never ask as kind `work`."""
ORDINARY = "task"
"""The scope a placed VM is held as when the hub that takes scopes names none: an ordinary work VM (closed by
default)."""


def start_scope(scope: str, named: bool) -> dict[str, str]:
    """The field `scope` of a work start of a VM of `scope`, while the hub takes it (`named`, `names_scope`); nothing
    otherwise and for a scope outside `SCOPES`."""
    return {"scope": scope} if named and scope in SCOPES else {}


def placed_scope(order: Mapping[str, object], named: bool) -> str | None:
    """What a VM the hub placed on this device is for, by its order: the scope the order names, else `ORDINARY` while
    the hub takes scopes (`named`); None from a hub before them, whose placed VMs keep the bound of the test VMs and no
    cap here (as since #4329). A scope outside `SCOPES` is `ORDINARY`, never a test VM."""
    found = order.get("scope")
    if found is None:
        return ORDINARY if named else None
    return found if isinstance(found, str) and found in SCOPES else ORDINARY


PURPOSES = {"run": "test_run", "ci": "ci"}
"""The purpose a work VM's metric sample names by its scope (ADR-1836 section 4); every other scope is `work`."""
WORK = "work"


def purpose(scope: str) -> str:
    """The purpose of a work VM of `scope`: `test_run` (the test VM of one `test.run`), `ci` (the VM of one CI check),
    else `work`. Only the scope counts, which the runner's own executors set - never a size, a name or a label."""
    return PURPOSES.get(scope, WORK)


def refusal(cap: int, asked: str) -> str:
    """The sentence of a refused size: `asked` names what asked for more cores and how many (the call's cpus, a
    resource declaration with its file and line)."""
    return resources.printable(
        f"Work VMs have exactly {cap} CPU core (the platform's one-core rule for work VMs); {asked}."
        f" Call again without cpus, or with cpus {cap}, and lower the resource declaration (agent-resources) to"
        f" cpus={cap} or remove it.{CLOSING}"
    )


def drain(cap: int, workvm_id: str, cpus: int) -> str:
    """The sentence for a larger capped VM from before the rule: no new job; collect, then release."""
    return resources.printable(
        f"Work VMs have exactly {cap} CPU core (the platform's one-core rule for work VMs), and your"
        f" work VM {workvm_id} has {cpus}: it starts no new job. Its running jobs go on and its files stay: follow"
        f" them with workvm_output, bring files back with workvm_sync direction from_vm, then release it with"
        f" request_operation type workvm.release; the next call gets a {cap}-core work VM.{CLOSING}"
    )
