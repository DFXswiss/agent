"""A test or CI job that ended on a full disk (ADR-1085 addendum of 2026-12-22, contracts/changes/ADR-1085-run-disk.md).

The disk of a test or CI VM is a real cap (`vm_size.run_disk_gib`, `manager.clone_gib`): a job that writes more than it
holds fails. Such an end is never silent: once a job of a test run or a CI check ended other than passed, its runner
asks the VM - before the VM goes - whether a file system the job writes to has no block left for it (`ARGV`: `df` of
the root file system and of `/workspace`, the task volume the job's files and temporary trees lie on); if one has none,
the end gets the reason `disk_full` (`REASON`) on the check's status, its `ci.check` event, the `ci.job` audit row and
the `test.run` result. The VM measures and the runner only reads the answer (rule E-76): no bound of its own - full is
exactly no available block, as `df` reports it to the job's user. A VM that does not answer, or an answer that is no
list of numbers, gives no reason: the end keeps its own state and reason.
"""

from __future__ import annotations

import contextlib

from agent_runner.workvm.jobs import Shell, WorkVmError

REASON = "disk_full"
"""The reason of a test run or CI check that ended on its VM's full disk."""
ENDS = frozenset({"failed", "timed_out"})
"""The ends of a job its VM's full disk may have caused: a command that failed, or one that hung on a write until its
limit. A passed job, a cancelled one and an end the platform already named (a reason) are left as they are."""
PATHS = ("/", "/workspace")
"""The file systems a job writes to: the VM's root and the task volume below `/workspace` (`workvm-job crypt`)."""
ARGV = ("df", "--output=avail", "-B1", *PATHS)
"""The bytes each of `PATHS` still has available for the job's user, one number per line below a header."""


def full(stdout: bytes) -> bool:
    """Whether the answer of `ARGV` names a file system without an available byte; False for an answer that is not
    one header and one number per line (nothing is inferred from it)."""
    lines = stdout.decode("utf-8", "replace").split()
    if len(lines) != len(PATHS) + 1 or not all(line.isdigit() for line in lines[1:]):
        return False
    return any(int(line) == 0 for line in lines[1:])


async def disk_full(shell: Shell) -> bool:
    """Whether the VM behind `shell` has a full file system now (`full` of its `ARGV` answer); False when it does not
    answer."""
    result = None
    with contextlib.suppress(WorkVmError):
        result = await shell(list(ARGV), stdin=None, timeout=10.0, limit=4096)
    return result is not None and result.returncode == 0 and full(result.stdout)
