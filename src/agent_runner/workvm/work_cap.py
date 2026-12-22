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

While the hub names the scope `run` among the capped scopes (ADR-2054, the switch `work_vm_one_core_all`, the owner's
decision of 2026-12-22), the test VM of one `test.run` is held to the cap on the same paths - `size_for` of
`agent_runner.workvm.testrun` and `obtain` - and the sentences name that rule instead of pointing to `test.run`
(`tests`). A runner of an older release caps the scope `run` already by the hub's list; only its sentences still point
to `test.run`.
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
TESTS = " Tests that need more cores run in a test VM of test.run, which keeps its sizes: request test.run instead."
RUN = "run"
"""The scope of the test VM of one `test.run`: the hub names it among the capped scopes while every work VM has one core
(ADR-2054, the switch `work_vm_one_core_all`)."""


def all_tests(cap: int) -> str:
    """The sentence that replaces `TESTS` while the hub caps the test VM of `test.run` too (ADR-2054)."""
    return (
        f" The same cap holds for the test VM of test.run (owner decision of 2026-12-22, KONZEPT E-96, ADR-2054): a"
        f" test that cannot run on {cap} core and its 2 GiB of RAM is an open decision of the owner."
    )


def tests(cap: int, run: bool) -> str:
    """`all_tests` while the hub caps the scope `run` as well (`run`), else `TESTS`: the runner only names what the hub
    named (`Cap.holds`), it decides nothing (rule E-76)."""
    return all_tests(cap) if run else TESTS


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


PURPOSES = {"run": "test_run", "ci": "ci"}
"""The purpose a work VM's metric sample names by its scope (ADR-1836 section 4); every other scope is `work`."""
WORK = "work"


def purpose(scope: str) -> str:
    """The purpose of a work VM of `scope`: `test_run` (the test VM of one `test.run`), `ci` (the VM of one CI check),
    else `work`. Only the scope counts, which the runner's own executors set - never a size, a name or a label."""
    return PURPOSES.get(scope, WORK)


def refusal(cap: int, asked: str, *, run: bool = False) -> str:
    """The sentence of a refused size: `asked` names what asked for more cores and how many (the call's cpus, a
    resource declaration with its file and line); `run`: the hub caps the test VM of `test.run` too (`tests`)."""
    return resources.printable(
        f"Work VMs have exactly {cap} CPU core for now (the platform's one-core rule for ordinary work VMs); {asked}."
        f" Call again without cpus, or with cpus {cap}, and lower the resource declaration (agent-resources) to"
        f" cpus={cap} or remove it.{tests(cap, run)}"
    )


def drain(cap: int, workvm_id: str, cpus: int, *, run: bool = False) -> str:
    """The sentence for a larger capped VM from before the rule: no new job; collect, then release; `run` as for
    `refusal`."""
    return resources.printable(
        f"Work VMs have exactly {cap} CPU core for now (the platform's one-core rule for ordinary work VMs), and your"
        f" work VM {workvm_id} has {cpus}: it starts no new job. Its running jobs go on and its files stay: follow"
        f" them with workvm_output, bring files back with workvm_sync direction from_vm, then release it with"
        f" request_operation type workvm.release; the next call gets a {cap}-core work VM.{tests(cap, run)}"
    )
