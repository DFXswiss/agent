"""U-RUN-vm (HOT-51): the read of the active agent units of a VM goes past the guest's control process
(`VmManager.active_agents`, `limactl shell ... systemctl list-units`): the sessions whose unit is active, None when
the VM cannot be asked now. Lima is the fake of `guests.py`, the store a real PostgreSQL database."""

from __future__ import annotations

from typing import Any

from agent_runner.vm import lifecycle, lima
from agent_runner.vm.lifecycle import VmManager

from .guests import ORG, WG_A, Harness

FIRST = "0193002d-0000-7000-8000-000000000001"
SECOND = "0193002d-0000-7000-8000-000000000002"
LISTED = (
    f"agent-session-{FIRST}.service loaded active running /usr/bin/agent-launch\n"
    f"agent-session-{SECOND}.service loaded active running /usr/bin/agent-launch\n"
    "agent-session-not-a-uuid.service loaded active running x\n"
)


def test_the_active_agents_of_a_vm(harness: Harness) -> None:
    harness.add_golden()
    answers = [(0, LISTED, ""), (0, "", ""), (1, "", "Failed to connect to bus"), (2, "", "lima: timeout")]

    def answer(argv: list[str]) -> None:
        if argv[0] == "shell" and "list-units" in argv:
            harness.fake.shell_answers["other"] = answers.pop(0)

    harness.fake.hook = answer

    async def body(manager: VmManager) -> Any:
        await manager.refill()
        row = await manager.ensure_vm(ORG, WG_A)
        return [await manager.active_agents(row) for _ in range(4)]

    found = harness.run(body)
    assert found == [{FIRST, SECOND}, set(), None, None]
    probes = [argv for argv, _timeout in harness.fake.calls if argv[0] == "shell" and "list-units" in argv]
    assert probes[0][-len(lifecycle.AGENT_PROBE_ARGV) :] == list(lifecycle.AGENT_PROBE_ARGV)
    assert {timeout for argv, timeout in harness.fake.calls if argv in probes} == {lifecycle.AGENT_PROBE_TIMEOUT_S}


def test_a_lima_failure_concludes_nothing(harness: Harness) -> None:
    """`limactl shell` itself timed out (the VM does not answer): `LimaTimeout`, nothing concluded."""
    harness.add_golden()

    async def body(manager: VmManager) -> Any:
        await manager.refill()
        row = await manager.ensure_vm(ORG, WG_A)
        harness.fake.shell_answers["other"] = (lima.EXIT_TIMEOUT, "", lima._TIMED_OUT)
        return await manager.active_agents(row)

    assert harness.run(body) is None
