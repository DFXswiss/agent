"""MCP tool ``workvm_exec`` (13-work-vm.md §3; ADR-059; KOR-29).

Forwarded to the runner as journal record ``workvm.call`` (pending kind ``workvm``, ``_forward.workvm_tool``): the
runner obtains a task VM when the session has none, of exactly 1 core, 2 GiB RAM and 15 GiB disk (owner decision of
2026-12-22, KONZEPT E-97, ADR-2054: no larger work VM is offered; ``cpus`` stays an input with the one value 1, ADR-390
declarations above 1 core are refused by the hub's cap), mirrors the workspace into ``/workspace`` of the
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
    "(apt, pip, npm, ...), edit, build and start services and containers. Tests, lint and formatting checks do not "
    "run here: run them with request_operation type test.run, a fresh test VM with a copy of your workspace, for "
    "public and private repositories alike; the platform may refuse a command that runs a test program such as "
    "pytest, npm test, go test or make test with params_invalid. The command's program name, its exit code, the "
    "size of its output and, for a long output, where it stays (the work VM, while it lives) are kept and visible "
    "to the user; the output itself reaches only you. Obtains a "
    "work VM automatically if you have none (it is temporary: torn down when released, after 30 minutes idle or "
    "when the session ends); while it is still starting, which can take minutes, the answer is state starting and "
    "nothing ran: call again in a minute or follow the start with workvm_status. The workspace is mirrored to "
    "/workspace before the command (sync to_vm; the default cwd), so your latest edits are always there. Returns "
    "the job with the tail of its output (stdout and stderr together); if it is still running after wait_seconds "
    "(default and at most 30), continue with workvm_output. Use wait_seconds 0 for long or background work; files "
    "the command creates come back with workvm_sync direction from_vm. A work VM has exactly 1 CPU core, 2 GiB RAM "
    "and 15 GiB disk (owner decision of 2026-12-22, ADR-2054); no larger work VM is offered, also not for test.run. "
    "Name no size: cpus, when named, is 1, and any other value or a size name (standard, large, xlarge are gone) is "
    "refused at once with vm_size_invalid. A resource declaration (agent-resources) of a script above 1 core is "
    "refused naming the rule; your session context names the rule in a line 'Work VM size'. The result's resources "
    "says which size and why. A larger work VM from before the rule starts no new job (collect, then "
    "workvm.release). vault names "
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
