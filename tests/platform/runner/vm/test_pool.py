"""U-RUN-vm: clone provisioning of the workgroup VMs (`vm.pool`, 05-runner.md sections 3.2, 3.3; ADR-009).

Lima is the recorded-output fake extended with real guest control processes (`guests.py`): a started instance
answers `GET /v1/health` and `POST /v1/assign` through a real Unix socket with the token the runner handed over as
Lima parameter. The store is a real PostgreSQL database.
"""

from __future__ import annotations

import dataclasses
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.guestlink.client import GuestClient, Health
from agent_runner.guestlink.errors import GuestUnauthorized
from agent_runner.spawner import SpawnRefused
from agent_runner.vm import diskfit, records
from agent_runner.vm import pool as pool_module
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.pool import (
    DecidedVmSettings,
    VmSettings,
    format_time,
    has_size,
    scrub_param,
)
from agent_runner.vm.records import GoldenRef

from .conftest import recorded
from .guests import GOLDEN, ORG, PREFIX, SETTINGS, WG_A, Harness

GOLDEN_REF = GoldenRef(version=GOLDEN, lima_name=f"{PREFIX}golden-{GOLDEN}")


async def ensure(manager: VmManager) -> Any:
    return await manager.ensure_vm(ORG, WG_A)


def test_format_time_and_settings_from_config() -> None:
    assert format_time(datetime(2026, 11, 21, 12, 0, 1, 234567, tzinfo=UTC)) == "2026-11-21T12:00:01.234Z"

    class Config:
        # the hub's size of a VM without a placement of 2 packages: 4 GiB RAM, 30 GiB disk (ADR-1085)
        vm_cpus, vm_memory_mib, vm_disk_gib, memory_reserve_mib, vm_idle_seconds = 2, 4096, 30, 1024, 60
        guest_operator_root = True  # ADR-465 addendum
        vm_class = "M6"  # the device's class (`vm.device_class`)

    settings = VmSettings.from_config(Config())  # type: ignore[arg-type]
    assert isinstance(settings, DecidedVmSettings)  # read at each use (ADR-820)
    assert dataclasses.astuple(settings) == dataclasses.astuple(VmSettings(
        cpus=2, memory_mib=4096, disk_gib=30, memory_reserve_mib=1024, vm_idle_seconds=60, operator_root=True,
    ))  # fmt: skip
    # without the device saying on, the guests get the restricted rule
    assert SETTINGS.operator_root is False

    # a VM has a size of the packages only with RAM twice its cores in GiB (`has_size`, a placement's `vm_cpus`)
    assert has_size(SimpleNamespace(cpus=8, memory_mib=16384), 8)  # type: ignore[arg-type]
    assert not has_size(SimpleNamespace(cpus=4, memory_mib=16384), 4)  # type: ignore[arg-type]


def test_scrub_param(tmp_path: Path) -> None:
    path = tmp_path / "lima.yaml"
    path.write_text('param:\n  AGENT_GUEST_CONTROL_TOKEN: "secret-value"\nother: 1\n', encoding="utf-8")
    path.chmod(0o644)
    assert scrub_param(str(tmp_path)) is True
    assert path.read_text(encoding="utf-8") == 'param:\n  AGENT_GUEST_CONTROL_TOKEN: ""\nother: 1\n'
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    # Already blank (and the comment line of the template) stays as it is.
    path.write_text(
        '#   AGENT_GUEST_CONTROL_TOKEN="<token>"\nparam:\n  AGENT_GUEST_CONTROL_TOKEN: ""\n', encoding="utf-8"
    )
    before = path.read_text(encoding="utf-8")
    assert scrub_param(str(tmp_path)) is False
    assert path.read_text(encoding="utf-8") == before


# -- provisioning -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("golden_gib", "booked"), [(15, 60), (60, 60), (100, 100)])
def test_a_vm_books_the_disk_of_its_golden_when_that_is_larger(
    harness: Harness, golden_gib: int, booked: int
) -> None:
    """A VM of 4 cores: 60 GiB from a 15 GiB golden, and the golden's own disk from a larger one of an older
    build - in the clone and in the row; while it is cloned it is charged what a start takes, 16 GiB, whatever its disk
    could grow to (`Slots.disk_in_flight`, ADR-2928)."""
    name = harness.add_golden()
    harness.fake.instances[name]["disk"] = golden_gib * 1024**3
    seen: list[int] = []

    async def body(manager: VmManager) -> Any:
        original = manager.provisioner.create

        async def create(*args: Any, **kwargs: Any) -> str:
            seen.append(manager.slots.disk_in_flight())
            return await original(*args, **kwargs)

        manager.provisioner.create = create  # type: ignore[method-assign]
        row = await manager.ensure_vm(ORG, WG_A)
        return await records.disk_of(manager.env.db, row.id), manager.slots.disk_in_flight()

    disk, after = harness.run(body)
    clone = next(argv for argv, _ in harness.fake.calls if argv[0] == "clone")
    assert f'.disk = "{booked}GiB"' in clone
    assert disk == booked
    assert seen == [diskfit.START_GIB]
    assert after == 0  # the row holds it now


def test_a_session_clones_its_vm(harness: Harness) -> None:
    harness.add_golden()

    row = harness.run(ensure)
    assert (row.state, row.wg_id, row.org_id) == ("running", WG_A, ORG)
    assert row.id.startswith("vm-")
    assert row.lima_name.startswith(f"{PREFIX}arp-")
    # The Lima name and the VM ID are independent random values.
    assert row.lima_name.removeprefix(f"{PREFIX}arp-") != row.id.removeprefix("vm-")
    [clone] = [argv for argv, _ in harness.fake.calls if argv[0] == "clone"]
    # cores, RAM and disk of the VM's size (ADR-1085 D3: 15 GiB per core, grown from the golden's) and nothing else
    sets = [".cpus = 4", '.memory = "8GiB"', '.disk = "60GiB"']
    assert clone[:2] == ["clone", "--tty=false"]
    assert clone[2:-2] == [part for value in sets for part in ("--set", value)]
    assert clone[-2:] == [GOLDEN_REF.lima_name, row.lima_name]
    start = next(argv for argv, _ in harness.fake.calls if argv[0] == "start")
    token = harness.tokens_dir.joinpath(f"{row.id}.token").read_text(encoding="ascii")
    assert start == ["start", "-y", "--set", f'.param.AGENT_GUEST_CONTROL_TOKEN="{token}"', row.lima_name]
    assert len(token) == 43
    assert stat.S_IMODE(harness.tokens_dir.joinpath(f"{row.id}.token").stat().st_mode) == 0o600
    assert stat.S_IMODE(harness.tokens_dir.stat().st_mode) == 0o700
    assert row.control_token_hash == records.token_hash(token)
    # The parameter is gone from the instance configuration after the first start.
    lima_yaml = (harness.fake.directory(row.lima_name) / "lima.yaml").read_text(encoding="utf-8")
    assert token not in lima_yaml
    assert 'AGENT_GUEST_CONTROL_TOKEN: ""' in lima_yaml
    assert [event["state"] for event in harness.events] == ["assigning", "running"]
    assert harness.events[-1] == {
        "vm_id": row.id,
        "wg_id": WG_A,
        "state": "running",
        "golden_version": GOLDEN,
        "cpus": 4,
        "memory_mib": 8192,
        "disk_gib": 60,  # the row's own disk, 15 GiB per core (#1858), as the hub reserves it (#1855)
        "at": "2026-11-21T12:00:00.000Z",
    }


def test_clone_failure_retries_with_a_new_name(harness: Harness) -> None:
    harness.add_golden()
    harness.fake.fail["start"] = (1, "", "FATA[0001] boom\n")

    async def body(manager: VmManager) -> Any:
        row = await manager.ensure_vm(ORG, WG_A)
        return row, manager.env.start_failures

    row, failures = harness.run(body)
    clones = [argv[-1] for argv, _ in harness.fake.calls if argv[0] == "clone"]
    deletes = [argv[-1] for argv, _ in harness.fake.calls if argv[0] == "delete"]
    assert len(clones) == 2
    assert clones[0] != clones[1]
    assert deletes == [clones[0]]
    assert row.lima_name == clones[1]
    assert failures == 1
    failed = [fields for name, fields in harness.logs if name == "vm.start_failed"]
    assert failed == [{"vm_id": row.id, "lima_name": clones[0], "attempt": 1, "code": "lima_failed"}]
    assert ("vm.lima_detail", {"lima_name": clones[0], "operation": "start"}) in harness.logs


def test_second_failure_is_vm_start_failed(harness: Harness) -> None:
    harness.add_golden()
    harness.fake.dead.update({"x"})

    def fail_clone(argv: list[str]) -> None:
        if argv[0] == "clone":
            harness.fake.fail["clone"] = recorded("clone-missing.txt")

    harness.fake.hook = fail_clone

    async def body(manager: VmManager) -> Any:
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A)
        return caught.value.code, manager.env.start_failures, manager.reserved

    assert harness.run(body) == ("vm_start_failed", 2, 0)
    assert harness.live() == []
    assert list(harness.tokens_dir.glob("*.token")) == []
    assert [name for name, _ in harness.logs].count("vm.start_failed") == 2
    # A missing-instance failure of `clone` has no Lima detail to log... but the recorded one has stderr.
    assert [name for name, _ in harness.logs].count("vm.lima_detail") == 2


def test_guest_that_never_gets_healthy(harness: Harness) -> None:
    harness.add_golden()
    harness.fake.dead.update(f"{PREFIX}arp-{suffix}" for suffix in ("00000001", "00000002"))
    hexes = iter(["0000000a", "0000000b", "00000001", "00000002"])  # the VM, its first name, one per clone

    async def body(manager: VmManager) -> Any:
        manager.env.random_hex = lambda _n: next(hexes)
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A)
        return caught.value.code

    assert harness.run(body) == "vm_start_failed"
    codes = [fields["code"] for name, fields in harness.logs if name == "vm.start_failed"]
    assert codes == ["vm_health_timeout", "vm_health_timeout"]
    assert harness.fake.instances.keys() == {GOLDEN_REF.lima_name}
    # Health was polled every 100 ms for 30 s.
    assert harness.clock.sleeps.count(0.1) >= 2 * 299


def test_files_error_counts_as_start_failure(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    harness.add_golden()
    calls = iter([True, False])

    def scrub(_directory: str) -> bool:
        if next(calls):
            raise OSError("disk")
        return True

    monkeypatch.setattr(pool_module, "scrub_param", scrub)

    async def body(manager: VmManager) -> Any:
        return await manager.ensure_vm(ORG, WG_A)

    row = harness.run(body)
    assert [fields["code"] for name, fields in harness.logs if name == "vm.start_failed"] == ["vm_files"]
    assert row.state == "running"


def test_a_token_file_that_exists_already_fails_the_start_and_leaves_nothing(harness: Harness) -> None:
    harness.add_golden()

    async def body(manager: VmManager) -> Any:
        manager.env.random_hex = lambda _n: "00000001"
        manager.env.tokens.write("vm-00000001", "another")
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A)
        return caught.value.code

    assert harness.run(body) == "vm_start_failed"
    assert ("vm.clone_failed", {"vm_id": "vm-00000001", "code": "vm_token_exists"}) in harness.logs
    assert sorted(harness.fake.instances) == [GOLDEN_REF.lima_name]
    assert harness.live() == []
    assert list(harness.tokens_dir.glob("*.token")) == []


# -- VmEnv helpers ----------------------------------------------------------------------------------------------


def test_wait_health_outcomes(harness: Harness) -> None:
    class Fake:
        def __init__(self, answers: list[Any]) -> None:
            self.answers = answers

        async def health(self, *, timeout: float | None = None) -> Health:
            value = self.answers.pop(0)
            if isinstance(value, Exception):
                raise value
            assert isinstance(value, Health)
            return value

    def health(state: str, wg: str | None = None) -> Health:
        return Health(state=state, guest_version="0", claude_version="0", landlock_abi=4, boot_id="b", org_id=None,
                      wg_id=wg, sessions=())  # fmt: skip

    async def body(manager: VmManager) -> Any:
        env = manager.env
        accept_unassigned = pool_module._unassigned
        results = []
        for answers in ([health("broken")], [health("assigned", WG_A)]):
            with pytest.raises(RunnerError) as caught:
                await env.wait_health(Fake(answers), accept_unassigned)  # type: ignore[arg-type]
            results.append(caught.value.code)
        ok = await env.wait_health(Fake([GuestUnauthorized("health"), health("unassigned")]), accept_unassigned)  # type: ignore[arg-type]
        return results, ok.state

    assert harness.run(body) == (["vm_broken", "vm_health_unexpected"], "unassigned")


def test_instance_dir_and_client(harness: Harness) -> None:
    harness.add_golden()

    async def body(manager: VmManager) -> Any:
        env = manager.env
        with pytest.raises(RunnerError) as missing:
            await env.instance_dir(f"{PREFIX}arp-ffffffff")
        row = await manager.ensure_vm(ORG, WG_A)
        env.dirs.clear()
        env.tokens_read.clear()
        path = await env.socket_path(row.lima_name)
        # the token file is read in a worker thread, once per VM and token (2026-12-03: a read on the loop's thread
        # stalled the daemon), and again for a row with another token
        reads: list[str] = []
        read, blocking = env.tokens.read, env.blocking

        def counted(vm_id: str, expected: str) -> str:
            reads.append(vm_id)
            return read(vm_id, expected)

        async def in_thread(function: Any, *args: Any) -> Any:
            assert function is counted
            return await blocking(function, *args)

        env.tokens.read, env.blocking = counted, in_thread  # type: ignore[method-assign,assignment]
        client = await env.client(row)
        await client.aclose()
        await (await env.client(row)).aclose()
        assert reads == [row.id]
        with pytest.raises(RunnerError) as other:
            await env.client(dataclasses.replace(row, control_token_hash="0" * 64))
        assert (reads, other.value.code) == ([row.id, row.id], "vm_token_invalid")
        env.tokens.read, env.blocking = read, blocking  # type: ignore[method-assign]
        await env.delete(row)
        assert row.id not in env.tokens_read
        return missing.value.code, path, isinstance(client, GuestClient)

    code, path, is_client = harness.run(body)
    assert code == "vm_instance_missing"
    assert path.endswith(os.path.join("sock", "agent-guest.sock"))
    assert is_client


def test_a_refused_lookup_is_no_missing_instance(harness: Harness) -> None:
    """A `limactl list` the starter refuses (`spawner.SpawnRefused`) is no absent instance: the start fails instead of
    going ahead without `operator_root_params`."""

    class Refused:
        def get(self, _name: str) -> Any:
            raise SpawnRefused("descriptors_unreadable")

    async def body(manager: VmManager) -> Any:
        env = manager.env
        env.lima = Refused()  # type: ignore[assignment]
        name = f"{PREFIX}arp-ffffffff"
        with pytest.raises(SpawnRefused):
            await env.guest_params(name)

    harness.run(body)


def test_destroy_of_a_missing_instance_is_fine(harness: Harness) -> None:
    async def body(manager: VmManager) -> Any:
        await manager.env.destroy(f"{PREFIX}arp-ffffffff")

    harness.run(body)


def test_store_insert_failure_removes_instance_and_token(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    harness.add_golden()

    async def insert(*_args: Any, **_kwargs: Any) -> Any:
        raise RunnerError("store_unavailable")

    monkeypatch.setattr(records, "insert", insert)

    async def body(manager: VmManager) -> Any:
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A)
        return caught.value.code

    assert harness.run(body) == "store_unavailable"
    assert sorted(harness.fake.instances) == [GOLDEN_REF.lima_name]
    assert list(harness.tokens_dir.glob("*.token")) == []


def test_parameter_that_cannot_be_blanked_fails_the_start(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    harness.add_golden()
    monkeypatch.setattr(pool_module, "scrub_param", lambda _directory: False)

    async def body(manager: VmManager) -> Any:
        with pytest.raises(RunnerError):
            await manager.ensure_vm(ORG, WG_A)

    harness.run(body)
    assert [f["code"] for n, f in harness.logs if n == "vm.start_failed"] == ["vm_param_scrub", "vm_param_scrub"]
