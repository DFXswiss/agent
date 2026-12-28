"""Vault items in work and test VMs (ADR-904 decision 3, stage S1c; 13-work-vm.md sections 3, 5 and 12, 05-runner.md
section 12.3c).

A session names items when it starts a work VM job (`workvm_exec`, argument `vault`) or a test run (`test.run`,
parameter `vault`): `[{item, name, as}]`. `as` `env` (the default) puts the item's value into the environment variable
`name`; `file` writes it into a file (0600, in a tmpfs of the VM, removed at the job's end) whose path is in `name` -
for a tool that reads only a credential file. The job's helper masks every value in the job's output before it is
written (`workvm-job`, helper version `jobs.VAULT_HELPER`), so the answers, the run records and the test-run log never
hold it.

For each item the device that starts the job asks the hub for the item for the session and the tool - `work_env` (a
job's environment), `test_env` (a test run's environment) or `vm_file` (a file in either) - and the hub decides
(rule E-76): the item's policy, and the owner's release of the item for exactly this task, at most 8 hours, in a
workgroup where the owner is the only writer (reason `vm`, `agent_hub.vault.store.set_vm`), and the kinds a VM tool may
place (reason `kind`, `store.VM_KINDS`). The device only carries the hub's answer out: the value placed is the field of
the kind (`VALUE`): an `api_key`'s key, a `login`'s password, a `secure_note`'s text. A refusal stops the job before it
starts - nothing is placed - with the reason and the owner's remedy (`WORDS`).

- `check(entries, env)`: the formal checks before any VM is used (format) - the names distinct and none also given in
  `env` (`params_invalid`).
- `precheck(context, session_id, entries, env_tool)`: each item asked, nothing opened - a test run's refusal before any
  VM is used.
- `place(context, session_id, entries, env_tool)`: each item asked, opened (`item.use`) and turned into a `Placed` for
  the job spec (`jobs.start_input`), right before the job starts, so the hub's answer is the one at the start.

**Where the value travels (rule E-62, ADR-538 sections 4 and 4a).** The work and test VMs get a boot key only with
package P7 of ADR-538, so nothing can be sealed to them yet. The hub answers the item only to the device rule E-62
names: for a session on a platform device the central executor, never the runner device that runs the VM - so there
the use is refused (`CENTRAL`) until the central executor seals items to the VM's boot key; for a session on a device of
an organization (the recorded exception of ADR-538 section 6, until D-538-1) that device, which runs the VM itself or
calls a work VM on another own device of the same organization, and for a `test.run` the hub placed on another own
device of the organization that target, while its attempt runs and for the items the run named (ADR-1776 section 5). A
VM on any other device gets no item: the device that opens it checks that first
(`agent_runner.workvm.manager.WorkVms.credentials_allowed`).
Residual, stated plainly: that device's runner process holds the plain value in memory while it opens the item and
hands it to the VM over its SSH channel, in the job spec on the standard input of `workvm-job start` - never an
argument, a file of the runner, an event or a log line -, as it holds every other credential of that device today;
inside the VM the value lives in a tmpfs and in the job's environment, readable by the VM's root, which is the session:
ADR-904 decision 3 accepts that for the items the owner names, only in a workgroup without another writer.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from agent_runner.crypto import vault as vault_format
from agent_runner.operations.extensions import CheckFailed
from agent_runner.vaultuse import item

WORK_ENV = "work_env"
TEST_ENV = "test_env"
FILE_TOOL = "vm_file"
"""The tools of the item's policy (`agent_hub.vault.store.VM_TOOLS`)."""
VALUE: Mapping[str, str] = {"api_key": "key", "login": "password", "secure_note": "text"}
"""The field of each kind the hub lets a VM tool use (`store.VM_KINDS`) whose value is placed."""
ANY_KIND = frozenset(vault_format.KINDS)
"""The runner decides no kind (rule E-76): the hub refuses another kind for a VM tool (reason `kind`), and a record
of a kind without a field to place is never placed (`not_found`): it does not open (`item.FIELDS`), or - an SSH key,
which opens for SSH forwarding (stage S1d) - it has no field in `VALUE`."""
REMEDY = " The owner releases it with agent-platform vault vm --id <item> --task <task>."
WORDS = item.Words(
    reasons={
        "revoked": "The vault item is revoked; nothing was placed. The owner adds a new item.",
        "expired": "The vault item has expired; nothing was placed. The owner renews it (agent-platform vault rotate).",
        "workgroup": (
            "The vault item's policy does not name this workgroup; nothing was placed. The owner releases it with"
            " agent-platform vault policy --wg."
        ),
        "task": (
            "The vault item's policy does not name this task; nothing was placed. The owner releases it with"
            " agent-platform vault policy --task (or --any-task)."
        ),
        "tool": (
            "The vault item's policy does not allow this use in a VM (work_env, test_env or vm_file); nothing was"
            " placed. The owner allows it with agent-platform vault policy --tool (or --any-tool)."
        ),
        "owner": (
            "This personal vault item serves only its owner's tasks in a workgroup of the owner's private organization"
            " in which the owner alone writes (ADR-904 decision 13); nothing was placed."
        ),
        "vm": (
            "The owner has not released this vault item into the VMs of this task, the release ended (at most 8"
            " hours), or the task's workgroup has a writer other than the task's owner or a write release to support"
            " now (ADR-904 decision 3); nothing was placed." + REMEDY
        ),
        "kind": (
            "A vault item of this kind cannot be placed in a VM; nothing was placed. Use an item of kind api_key, login"
            " or secure_note (an SSH key is forwarded, never placed)."
        ),
    },
    central=(
        "This device may not place vault items for this session; nothing was placed. For a session on a platform"
        " device only the central executor of the platform opens them and seals them to the VM's boot key (rule E-62,"
        " ADR-538 step P7), which is not built yet; a session on a device of its organization can use them now."
    ),
    kind=(
        "A vault item of kind {kind} cannot be placed in a VM; use an item of kind api_key, login or secure_note"
        " (an SSH key is forwarded, never placed)."
    ),
)
TWICE = "The vault items of a job must have distinct names; nothing was placed."
CLASH = "The name {name} is given both in env and in vault; nothing was placed."
NUL = "The value of the vault item for {name} holds a NUL character and cannot be an environment variable; use as file."


@dataclass(frozen=True)
class Placed:
    """One item for the job spec: the variable's name, the form and the value (never printed)."""

    name: str
    form: str
    value: str = field(repr=False)

    def spec(self) -> dict[str, str]:
        return {"name": self.name, "value": self.value, "as": self.form}


def check(entries: Sequence[Mapping[str, Any]], env: Sequence[Mapping[str, Any]]) -> None:
    """The formal checks of the items of a job (module docstring)."""
    names = [str(entry["name"]) for entry in entries]
    if len(set(names)) != len(names):
        raise CheckFailed("params_invalid", message=TWICE)
    taken = sorted(set(names) & {str(entry["name"]) for entry in env})
    if taken:
        raise CheckFailed("params_invalid", message=CLASH.format(name=taken[0]))


async def precheck(context: Any, session_id: str, entries: Sequence[Mapping[str, Any]], env_tool: str) -> None:
    """Ask the hub for each item of a job with the tool of its form, without opening any (a test run before its VM is
    obtained): a refusal of the hub is `CheckFailed` with the reason. The hub decides again when the items are opened
    right before the job starts (`place`)."""
    for entry in entries:
        tool = FILE_TOOL if str(entry.get("as", "env")) == "file" else env_tool
        answer = await item.ask(context, session_id, str(entry["item"]), tool, WORDS)
        answer.clear()


async def place(context: Any, session_id: str, entries: Sequence[Mapping[str, Any]], env_tool: str) -> list[Placed]:
    """The opened items of a job of the session (module docstring); `CheckFailed` with the reason otherwise."""
    placed: list[Placed] = []
    for entry in entries:
        form = str(entry.get("as", "env"))
        tool = FILE_TOOL if form == "file" else env_tool
        found = await item.use(context, session_id, str(entry["item"]), tool, ANY_KIND, words=WORDS)
        if found.kind not in VALUE:  # an SSH key opens (stage S1d), but has no value to place: never placed
            raise CheckFailed("not_found", message=item.UNUSABLE)
        value = found.fields[VALUE[found.kind]]
        if form == "env" and "\x00" in value:
            raise CheckFailed("params_invalid", message=NUL.format(name=entry["name"]))
        placed.append(Placed(str(entry["name"]), form, value))
    return placed
