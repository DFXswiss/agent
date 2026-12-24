"""The result files of placed test runs (ADR-2488 with ADR-1776): the parts of a suite run on another device `B`, their
files come sealed to the session's device `A`, and a run placed on either device combines them. The devices, the hub and
the streams are those of `test_placed_run`; the VMs run the work image's own job helper (`RealHelper`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner.crypto import ids
from agent_runner.runplace import target
from agent_runner.subagents.guest_features import RUN_FILES
from agent_runner.workvm import resultfiles

from .kit import VM_ID
from .test_placed_run import DEVICE_A, DEVICE_B, Device, FakeHub, play, scene
from .test_resultfiles import COMBINE, WORKSPACE, RealHelper, kept, part

__all__ = ["scene"]


@pytest.fixture
def devices(scene: dict[str, Device], tmp_path: Path) -> dict[str, Device]:
    for device_id, device in scene.items():
        device.world.helper = RealHelper(device.world, tmp_path / "vms" / device_id)
        device.world.workspace = dict(WORKSPACE)
        device.world.executable = set()
        device.files = lambda vms, home=device.world.tmp: kept(vms, home / "tmp")
    with psycopg.connect(scene[DEVICE_A].world.dsn, autocommit=True) as conn:  # a guest that knows the change
        conn.execute(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, state,"
            " guest_changes) VALUES ('g-test', 'golden-test', '2.1.330', '0.100.0', 'sha256:x', 'ready', %s)",
            ([RUN_FILES.name],),
        )
        conn.execute(
            "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
            " VALUES (%s, 'wp-t-vm', 'g-test', 'running', 'x', 2, 4096)",
            (VM_ID,),
        )
    return scene


def run_on(devices: dict[str, Device], device: str, command: str, **params: Any) -> dict[str, Any]:
    hub = FakeHub(choose=lambda _refused: device)
    named = {"kind": "unit", "command": command, **params}
    return play(devices, hub, operation=ids.uuid7(), params=named)


def left_over(tmp_path: Path) -> list[Path]:
    """The sealed parts of any target (`resultfiles.directory` of its scratch)."""
    return list((tmp_path / resultfiles.DIRECTORY).glob("*.parts"))


def test_parts_on_another_device_are_combined_on_either(devices: dict[str, Device], tmp_path: Path) -> None:
    first = run_on(devices, DEVICE_B, part("a"), files=["parts"])
    second = run_on(devices, DEVICE_A, part("b"), files=["parts"])
    assert (first["files"]["count"], second["files"]["count"]) == (1, 1), first["tail"] + second["tail"]
    assert left_over(tmp_path) == []  # the target's sealed copy is gone once the source took it
    named = [first["run_id"], second["run_id"]]
    for device in (DEVICE_B, DEVICE_A):
        both = run_on(devices, device, COMBINE, files_from=named)
        assert (both["state"], both["exit_code"]) == ("passed", 0), both["tail"]
        assert [(item["present"], item["count"]) for item in both["files_from"]] == [(True, 1), (True, 1)]


def test_a_target_that_cannot_offer_the_files_leaves_the_result_and_the_reason(
    devices: dict[str, Device], monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(_path: Path) -> None:
        raise OSError("full")

    monkeypatch.setattr(target, "ensure_private_dir", full)
    result = run_on(devices, DEVICE_B, "echo x > x", files=["x"])
    assert result["state"] == "passed"
    assert (result["files"]["reason"], result["files"]["missing"]) == ("not_collected", ["x"])
    assert any("runner.runplace files_failed" in line for line in devices[DEVICE_B].world.logs)


def test_parts_the_target_cannot_read_cost_the_files_and_never_the_result(
    devices: dict[str, Device], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_path: Path, _index: int) -> bytes:
        raise OSError("read")

    monkeypatch.setattr(target, "_read_part", broken)
    result = run_on(devices, DEVICE_B, "echo x > x", files=["x"])
    assert (result["state"], result["files"]["reason"]) == ("passed", "not_collected")
    assert left_over(tmp_path) == []
    assert any("files_failed" in line and "error=OSError" in line for line in devices[DEVICE_B].world.logs)
