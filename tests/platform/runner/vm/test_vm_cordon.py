"""U-RUN-vm cordon (05-runner.md section 3.3, ADR-075 addendum 10): an operator marks one workgroup VM as closed
(`agent-runner vm cordon`) and takes the mark back (`vm uncordon`); a requested `vm replace` marks it the same way until
it is carried out. The mark is shown (metrics, `status`, `doctor`) and decides nothing: a session the hub names the VM
for starts there (rule E-110). It survives a restart of the runner and ends with the VM.

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database; every
`harness.run` builds a new `VmManager` over the same instances and store, as the daemon does after a restart. The
command runs end to end through `run_cli` like `test_vm_replace.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner.cli import run_cli
from agent_runner.store.cluster import ClusterTools
from agent_runner.vm import records
from agent_runner.vm.lifecycle import VmManager

from .conftest import STATE_ENV, FakeLimactl, install_binary
from .guests import NOW, ORG, WG_A, Harness, hub_start
from .test_capacity_report import add_row, rows_only
from .test_golden_switch import Checkpoints
from .test_lifecycle import ensure
from .test_placement import placements, set_state, settings
from .test_vm_replace import replace, request, running_vm

TASK = "01930003-0000-7000-8000-000000000001"


def cordon(harness: Harness, vm_id: str) -> None:
    harness.sql("INSERT INTO runner.vm_cordon (vm_id, cordoned_at) VALUES (%s, %s)", (vm_id, NOW))


def test_a_requested_replacement_marks_the_vm_until_it_is_carried_out(harness: Harness) -> None:
    """`vm replace` waits while a session works; the mark says so. The replacement ends it, one by hand as well."""
    old = running_vm(harness)
    working = harness.session(old.id, WG_A, "working")
    request(harness, old.id)
    assert harness.run(lambda manager: records.cordoned(manager.env.db)) == {old.id: "replace"}
    cordon(harness, old.id)  # closed by hand as well
    assert harness.run(lambda manager: records.cordoned(manager.env.db)) == {old.id: "cordon,replace"}
    set_state(harness, working, "suspended")
    assert replace(harness, Checkpoints(harness)) == [old.id]
    assert harness.sql("SELECT * FROM runner.vm_cordon") == []
    assert harness.sql("SELECT * FROM runner.vm_replace_request") == []
    assert ("vm.cordon_ended", {"vm_id": old.id}) in harness.logs
    assert harness.run(lambda manager: records.cordoned(manager.env.db)) == {}


def test_the_mark_survives_a_restart_of_the_runner_decides_nothing_and_ends_with_the_vm(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    closed = harness.run(ensure())
    cordon(harness, closed.id)

    async def place(manager: VmManager) -> Any:
        row = await hub_start(manager, WG_A, vm=closed.id)
        return row.id, await records.cordoned(manager.env.db)

    for _ in range(2):  # each run is a new VmManager over the same store: the daemon after a restart
        assert harness.run(place) == (closed.id, {closed.id: "cordon"})
        assert placements(harness)[-1]["reason"] == "running"

    harness.sql("UPDATE runner.vm SET state = 'deleted' WHERE id = %s", (closed.id,))

    async def gone(manager: VmManager) -> Any:
        return await records.cordoned(manager.env.db), await manager.replace_pass()

    assert harness.run(gone) == ({}, [])
    assert harness.sql("SELECT * FROM runner.vm_cordon") == []
    assert ("vm.cordon_ended", {"vm_id": closed.id}) in harness.logs


def test_only_live_shared_workgroup_vms_count_as_closed(harness: Harness) -> None:
    """`records.cordoned` and `prune_cordons`: a row of a deleted VM, of a VM made for one task, of a pool VM or of no
    VM at all counts no more and goes at the next pass; a live workgroup VM keeps its cordon."""

    async def body(manager: VmManager) -> Any:
        for vm_id, state in (("vm-00000001", "running"), ("vm-00000002", "deleted"), ("vm-00000003", "stopped")):
            await add_row(manager, vm_id, state=state)
        await records.update(manager.env.db, "vm-00000003", dedicated_task_id=TASK)
        await add_row(manager, "vm-00000004", state="pool")
        await records.update(manager.env.db, "vm-00000004", wg_id=None, org_id=None)
        for vm_id in ("vm-00000001", "vm-00000002", "vm-00000003", "vm-00000004", "vm-0000ffff"):
            cordon(harness, vm_id)
        before = await records.cordoned(manager.env.db)
        return before, await records.prune_cordons(manager.env.db), await records.cordoned(manager.env.db)

    before, pruned, after = harness.run(rows_only(body), reconcile=False)
    assert before == after == {"vm-00000001": "cordon"}
    assert pruned == ["vm-00000002", "vm-00000003", "vm-00000004", "vm-0000ffff"]
    assert harness.sql("SELECT vm_id FROM runner.vm_cordon") == [{"vm_id": "vm-00000001"}]


# -- the command ----------------------------------------------------------------------------------------------------


@pytest.fixture
def command(
    make_host: Callable[..., Any], store_dsn: str, runner_home: Path, tmp_path: Path
) -> Callable[..., tuple[int, str, str]]:
    fake = FakeLimactl(lima_dir=tmp_path / "lima")
    state = tmp_path / "limactl.json"
    install_binary(tmp_path / "bin")

    def call(*argv: str, exists: bool = True) -> tuple[int, str, str]:
        fake.save(state)
        tools = ClusterTools(
            ensure=lambda path: "postgresql://unused",
            stop=lambda path: None,
            create_database=lambda admin, name: store_dsn,
            exists=lambda path: exists,
        )
        values = {
            "AGENT_RUNNER_HOME": str(runner_home),
            "AGENT_RUNNER_VM_PREFIX": "wp-cli-",
            "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin",
            STATE_ENV: str(state),
        }
        captured = make_host(values, cluster=tools)
        code = run_cli(["vm", *argv], captured.host)
        return code, captured.stdout.getvalue(), captured.stderr.getvalue()

    return call


def test_the_commands_close_and_open_a_vm_and_say_what_lives_there(command: Any, store_dsn: str) -> None:
    def sql(query: str, *params: object) -> list[tuple[Any, ...]]:
        with psycopg.connect(store_dsn, autocommit=True) as conn:
            cursor = conn.execute(query, params or None)
            return list(cursor.fetchall()) if cursor.description else []

    sql(
        "INSERT INTO runner.vm (id, lima_name, golden_version, wg_id, org_id, state, control_token_hash, cpus,"
        " memory_mib, created_at, dedicated_task_id) VALUES"
        " ('vm-0000000a', 'wp-cli-arp-0000000a', 'g1', %s, %s, 'running', 'x', 4, 8192, now(), NULL),"
        " ('vm-0000000b', 'wp-cli-arp-0000000b', 'g1', NULL, NULL, 'pool', 'x', 4, 8192, now(), NULL),"
        " ('vm-0000000c', 'wp-cli-arp-0000000c', 'g1', %s, %s, 'running', 'x', 4, 8192, now(), %s),"
        " ('vm-0000000d', 'wp-cli-arp-0000000d', 'g1', %s, %s, 'deleted', 'x', 4, 8192, now(), NULL)",
        WG_A, ORG, WG_A, ORG, TASK, WG_A, ORG,
    )  # fmt: skip
    for state, depth in (("working", 0), ("idle", 0), ("suspended", 1), ("working", 1), ("stopped", 1)):
        sql(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, depth, state, created_at)"
            " VALUES (gen_random_uuid(), gen_random_uuid(), %s, %s, 'vm-0000000a', %s, %s, now())",
            ORG, WG_A, depth, state,
        )  # fmt: skip
    counts = "working=2 resting=2 children=2"
    assert command("cordon", "vm-0000000a") == (
        0, f"runner.vm.cordon vm_id=vm-0000000a state=cordoned {counts}\n", ""
    )  # fmt: skip
    [(first,)] = sql("SELECT cordoned_at FROM runner.vm_cordon WHERE vm_id = 'vm-0000000a'")
    assert command("cordon", "vm-0000000a")[0] == 0  # asked again: still closed since the first time
    assert sql("SELECT cordoned_at FROM runner.vm_cordon") == [(first,)]
    assert command("uncordon", "vm-0000000a") == (
        0, f"runner.vm.uncordon vm_id=vm-0000000a state=open {counts}\n", ""
    )  # fmt: skip
    assert sql("SELECT * FROM runner.vm_cordon") == []
    assert command("uncordon", "vm-0000000a")[1].startswith("runner.vm.uncordon vm_id=vm-0000000a state=open ")
    # a requested replacement keeps the VM closed after `uncordon`
    sql("INSERT INTO runner.vm_replace_request (vm_id, requested_at) VALUES ('vm-0000000a', %s)", datetime.now(UTC))
    assert command("uncordon", "vm-0000000a")[1] == f"runner.vm.uncordon vm_id=vm-0000000a state=replace {counts}\n"
    # refused like `vm replace`: a pool VM, a VM made for one task, a deleted VM, an unknown VM
    for action in ("cordon", "uncordon"):
        for vm_id in ("vm-0000000b", "vm-0000000c", "vm-0000000d", "vm-0000ffff"):
            assert command(action, vm_id) == (1, "", f"runner.error code=vm_not_replaceable name={vm_id}\n")
        assert command(action, "nope")[2] == "runner.error code=vm_id_invalid\n"
        assert command(action, "vm-0000000a", exists=False)[2] == "runner.error code=store_unavailable\n"
    assert sql("SELECT * FROM runner.vm_cordon") == []
