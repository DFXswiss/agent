"""MCP tool ``workvm_exec`` (13-work-vm.md §3; ADR-059; KOR-29).

Forwarded to the runner as journal record ``workvm.call`` (pending kind ``workvm``, ``_forward.workvm_tool``): the
runner obtains a task VM when the session has none, of the cores the command's script declares or the call's ``cpus``
names, the larger of both (11 §7, ADR-390; packages of 1 core, 2 GiB RAM, 15 GiB disk, sizes 1, 2, 4, 8, 12; neither:
1 core, the default the hub names, KONZEPT E-84 point 2), mirrors the workspace into ``/workspace`` of the
session's work VM (``sync`` ``to_vm``, the default), starts ``/bin/bash -lc <command>`` as root and answers with
the job after ``wait_seconds`` (default 30) or its end; the guest waits that long plus 5 s (at most 33 s). While
the implicit start of the VM goes on (a cold start can take minutes) the runner answers in time with ``state``
``starting`` instead (nothing ran; 13-work-vm.md §3). The result is checked against
``mcp/tools/workvm_exec.output.json``.
"""

from __future__ import annotations

from agent_guest.mcp_tools import _forward

TOOL = _forward.workvm_tool(
    "workvm_exec",
    "Run a shell command as root in your own Ubuntu work VM: full internet through the platform, install anything "
    "(apt, pip, npm, ...), edit, build, lint, format and start services and containers. Tests do not run here: "
    "run them with request_operation type test.run, a fresh test VM with a copy of your workspace (a public "
    "repository's tests run on GitHub Actions); the platform may refuse a command that runs a test program such as "
    "pytest, npm test, go test or make test with params_invalid. The command's program name, its exit code, the "
    "size of its output and, for a long output, where it stays (the work VM, while it lives) are kept and visible "
    "to the user; the output itself reaches only you. Obtains a "
    "work VM automatically if you have none (it is temporary: torn down when released, after 30 minutes idle or "
    "when the session ends); while it is still starting, which can take minutes, the answer is state starting and "
    "nothing ran: call again in a minute or follow the start with workvm_status. The workspace is mirrored to "
    "/workspace before the command (sync to_vm; the default cwd), so your latest edits are always there. Returns "
    "the job with the tail of its output (stdout and stderr together); if it is still running after wait_seconds "
    "(default and at most 30), continue with workvm_output. Use wait_seconds 0 for long or background work; files "
    "the command creates come back with workvm_sync direction from_vm. A VM is N packages of 1 CPU core, 2 GiB RAM "
    "and 15 GiB disk, N one of 1, 2, 4, 8 or 12 (a VM of 12 cores has 24 GiB RAM): its size is "
    "the number of cores; a call that must start a VM without a size gets 1 core, enough for editing and building, "
    "so name more only when the work needs it: in the script the command runs (a comment line "
    "'agent-resources: cpus=N' in its first 20 lines, optionally memory and disk, exactly what the cores give; in a "
    'package.json the key "agent-resources" next to "scripts", in a Makefile the comment above the target) or with '
    "cpus; with both the larger number of cores is taken. Any other number of "
    "cores (3, for example), a RAM or disk other than the cores give and a size name (standard, large, xlarge are "
    "gone) are refused at once with vm_size_invalid. A smaller VM is replaced when no job runs in it (its "
    "background processes, services and files only in the VM end, so run the declaring script first); the "
    "result's resources says which size and why. While the platform's one-core rule for work VMs is on (your "
    "session context names it in a line 'Work VM size'), every work VM has exactly 1 core and only that size is "
    "offered: a larger cpus or declaration is refused with params_invalid, so name no size; test.run keeps its "
    "sizes unless that line names test.run as well (owner decision of 2026-12-22, ADR-2054: then a larger size is "
    "refused there with vm_size_invalid too), and a larger work VM from before the rule starts no new job (collect, "
    "then workvm.release). vault names "
    "items of the "
    "agent vault the owner released for this task (agent-platform vault vm): each as env, a variable masked in "
    "every output, or as file, a file removed at the job's end whose path is in the variable. ssh_keys names SSH "
    "keys of the agent vault released likewise: the command gets an SSH agent connection (SSH_AUTH_SOCK) that signs "
    "with them while it runs; the keys never enter the VM. For an own VM of a subagent use request_operation type "
    "workvm.request. "
    'With target "mac" the command runs on your dedicated Mac instead (a whole Mac mini with Xcode, ordered with '
    "request_operation type mac.request; the workvm_* tools take the same target). Where your workgroup books "
    "Macs, mac.request takes the workgroup's Mac for you (booked for at least 24 hours, charged for at least 24 "
    "hours; another agent of the workgroup loses it and its running jobs, the files stay) and mac.release gives it "
    "back to the workgroup without ending the booking.",
)
