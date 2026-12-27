"""The comparison of a runner device before and after a VM (`scripts/device_state.py`, rule E-96, amendment of
2026-12-26): a device that looks the same gives no difference, and everything a VM can leave behind gives one."""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import plistlib
import shutil
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("device_state", REPO_ROOT / "scripts" / "device_state.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ds = _load()

Change = Callable[[dict[str, Any]], None]


HUB = {"growth_mib": 0, "vms": 0}
READING = 40
"""The process that reads the device: sshd (10) -> zsh (20) -> sudo (30) -> this one, which starts `ps` (50)."""


def device(used: int = 100 * ds.MIB, processes: str = "") -> Callable[[Sequence[str]], bytes]:
    plist = plistlib.dumps(
        {
            "Containers": [
                {
                    "ContainerReference": "disk3",
                    "CapacityFree": 1000 * ds.MIB - used,
                    "Volumes": [{"Name": "AgentWorkVM", "CapacityInUse": used}],
                }
            ]
        }
    )
    answers = {
        ds.VOLUMES: plist,
        ds.PROCESSES: (
            "    1     0 root     /sbin/launchd\n   10     1 root sshd\n   20    10 admin -zsh\n   30    20 root sudo\n"
            "   40    30 root /Library/Python 3/python3\n   50    40 root /bin/ps\n   60     1 agentrunner limactl\n"
            f"{processes}"
        ).encode(),
        ds.ACCOUNTS: b"agentrunner\nroot\nwvm00\n",
        ds.MOUNTS: b"/dev/disk3s1 on / (apfs)\n",
    }

    def run(argv: Sequence[str]) -> bytes:
        return answers[tuple(argv)]

    return run


@pytest.fixture
def home(tmp_path: Path) -> Path:
    (tmp_path / "lima" / "golden").mkdir(parents=True)
    (tmp_path / "lima" / "golden" / "disk").write_bytes(b"x" * 8192)
    return tmp_path / "lima"


def test_a_vm_that_came_and_went_leaves_no_difference(home: Path) -> None:
    before = ds.record([str(home)], HUB, device(), READING)
    (home / "wvm-1").mkdir()
    (home / "wvm-1" / "disk").write_bytes(b"x" * 65536)
    running = device(200 * ds.MIB, "   70     1 wvm00 limactl\n")
    during = ds.record([str(home)], {"growth_mib": 15360, "vms": 0}, running, READING)
    shutil.rmtree(home / "wvm-1")
    after = ds.record([str(home)], HUB, device(), READING)
    assert ds.differences(before, after) == []
    found = "\n".join(ds.differences(before, during))
    for part in ("volume disk3 AgentWorkVM", f"entry {home}/wvm-1:", "process wvm00 limactl", "hub growth_mib"):
        assert part in found


def leave_entry(state: dict[str, Any]) -> None:
    state["entries"]["/lima/wbase-1"] = {"kind": "directory", "bytes": 0}


def grow_entry(state: dict[str, Any]) -> None:
    next(iter(state["entries"].values()))["bytes"] += 512


def lose_entry(state: dict[str, Any]) -> None:
    state["entries"].popitem()


def leave_process(state: dict[str, Any]) -> None:
    state["processes"]["agentrunner limactl"] += 1


def leave_account(state: dict[str, Any]) -> None:
    state["accounts"].append("wvm01")


def leave_mount(state: dict[str, Any]) -> None:
    state["mounts"].append("/dev/disk3s9 on /private/var/x (apfs)")


def leave_reservation(state: dict[str, Any]) -> None:
    state["hub"]["growth_mib"] = 1


def leave_bytes(state: dict[str, Any]) -> None:
    state["volumes"]["disk3 AgentWorkVM"] += 1


@pytest.mark.parametrize(
    "change",
    [
        leave_entry,
        grow_entry,
        lose_entry,
        leave_process,
        leave_account,
        leave_mount,
        leave_reservation,
        leave_bytes,
    ],
)
def test_everything_left_behind_is_one_difference(home: Path, change: Change) -> None:
    before = ds.record([str(home)], HUB, device(), READING)
    after = copy.deepcopy(before)
    change(after)
    assert len(ds.differences(before, after)) == 1


def test_an_empty_entry_left_far_below_a_root_is_a_difference(tmp_path: Path) -> None:
    """It may hold no block of its own, so the bytes alone would not show it."""
    deep = tmp_path / "a" / "b" / "c" / "d"
    deep.mkdir(parents=True)
    before = ds.entries(str(tmp_path))
    (deep / "left").touch()
    after = ds.entries(str(tmp_path))
    assert before.keys() == after.keys()
    assert after[str(tmp_path)]["below"] == before[str(tmp_path)]["below"] + 1 == 5


def test_an_instance_of_a_slot_is_listed_by_its_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    left = tmp_path / "wvm00" / "lima" / "agent-wvm-1"
    left.mkdir(parents=True)
    assert ds.DEPTHS == {"/private/var/agent-workvm": 3}
    assert "/private/var/agent-workvm" in ds.ROOTS
    monkeypatch.setattr(ds, "DEPTHS", {str(tmp_path): 3})
    assert str(left) in ds.record([str(tmp_path)], HUB, device(), READING)["entries"]


def test_the_default_roots_lie_below_the_home_the_account_database_names(monkeypatch: pytest.MonkeyPatch) -> None:
    homes = {"agentrunner": "/homes/runner"}
    monkeypatch.setattr(ds.pwd, "getpwnam", lambda name: SimpleNamespace(pw_dir=homes[name]))
    monkeypatch.setattr(ds, "record", lambda roots, hub: {"roots": roots})
    assert ds.default_roots() == [
        "/homes/runner/.lima",
        "/homes/runner/.local/share/agent-runner",
        "/private/var/agent-workvm",
        "/private/var/agent-workvm.quota",
    ]
    assert ds.main(["record", "--hub", "vms=0"]) == 0
    homes.clear()
    with pytest.raises(KeyError):
        ds.main(["record", "--hub", "vms=0"])


def test_the_drift_covers_the_volumes_alone(home: Path) -> None:
    before = ds.record([str(home)], HUB, device(), READING)
    after = copy.deepcopy(before)
    after["volumes"]["disk3 AgentWorkVM"] += ds.MIB
    assert ds.differences(before, after, drift_mib=1) == []
    after["volumes"]["disk3 AgentWorkVM"] += 1
    assert len(ds.differences(before, after, drift_mib=1)) == 1
    grow_entry(after)
    assert len(ds.differences(before, after, drift_mib=100)) == 1


def test_a_missing_root_is_empty_and_the_reading_itself_is_left_out(tmp_path: Path) -> None:
    left = device(processes="   80     1 root sudo\n   90    80 root sh\n")
    found = ds.record([str(tmp_path / "gone")], HUB, left, READING)
    assert found["entries"] == {}
    assert found["processes"] == {"root launchd": 1, "agentrunner limactl": 1, "root sudo": 1, "root sh": 1}


@pytest.mark.parametrize("text", ["", "growth_mib", "growth_mib=", "=1", "a=1,a=2", "a=1,"])
def test_a_missing_figure_of_the_hub_is_refused(text: str) -> None:
    with pytest.raises(SystemExit) as refused:
        ds.main(["record", "--hub", text])
    assert refused.value.code == 2


def test_links_are_not_followed_and_a_hard_link_counts_once(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "a").write_bytes(b"x" * 65536)
    alone = ds.entries(str(root))[str(root)]["bytes"]
    os.link(root / "a", root / "b")
    (root / "c").symlink_to(tmp_path)
    found = ds.entries(str(root))
    assert found[str(root / "c")]["kind"] == "link"
    assert found[str(root)]["bytes"] - alone < 65536


def test_the_commands(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setattr(ds, "record", lambda roots, hub: {"roots": roots, "hub": hub})
    assert ds.main(["record", "--hub", "growth_mib=3,vms=0", "--root", "/x"]) == 0
    assert json.loads(capsys.readouterr().out) == {"roots": ["/x"], "hub": {"growth_mib": 3, "vms": 0}}
    monkeypatch.undo()
    state = ds.record([str(home)], HUB, device(), READING)
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    before.write_text(json.dumps(state))
    after.write_text(json.dumps(state))
    assert ds.main(["compare", str(before), str(after)]) == 0
    leave_account(state)
    after.write_text(json.dumps(state))
    assert ds.main(["compare", str(before), str(after)]) == 1
    assert "wvm01: absent -> present" in capsys.readouterr().out
    del state["mounts"]
    after.write_text(json.dumps(state))
    assert ds.main(["compare", str(before), str(after)]) == 2
    after.write_text("{")
    assert ds.main(["compare", str(before), str(after)]) == 2


def test_records_of_other_roots_are_unusable(home: Path) -> None:
    before = ds.record([str(home)], HUB, device())
    with pytest.raises(ds.Unusable):
        ds.differences(before, {**before, "roots": ["/other"]})
