"""The lock of an image build (`agent_runner.vm.building`): the daemon sees a build that runs in another process and
none that ended, however it ended."""

from __future__ import annotations

import fcntl
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from agent_runner.store import cluster
from agent_runner.vm import building

SRC = str(Path(building.__file__).parents[2])
BUILD = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from agent_runner.vm import building
with building.building(Path(sys.argv[2])):
    print("built", flush=True)
    time.sleep(60)
"""


def test_a_build_is_seen_while_it_runs(tmp_path: Path) -> None:
    assert building.running(tmp_path) is False  # never a build on this device
    with building.building(tmp_path):
        assert building.running(tmp_path) is True
        with building.building(tmp_path):  # a golden and a work image at once
            assert building.running(tmp_path) is True
        assert building.running(tmp_path) is True
    assert building.running(tmp_path) is False
    assert (tmp_path / building.LOCK_NAME).stat().st_mode & 0o777 == 0o600
    with pytest.raises(KeyError), building.building(tmp_path):
        raise KeyError("a failed build")
    assert building.running(tmp_path) is False


def test_a_killed_build_holds_nothing_back(tmp_path: Path) -> None:
    with subprocess.Popen(
        [sys.executable, "-c", BUILD, SRC, str(tmp_path)], stdout=subprocess.PIPE, text=True
    ) as process:
        assert process.stdout is not None
        assert process.stdout.readline() == "built\n"
        assert building.running(tmp_path) is True
        process.kill()
        process.wait()
    assert building.running(tmp_path) is False


def test_a_build_begins_only_once_the_next_daemon_has_the_store(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """The daemon looked, found no build and decided its restart: a build begun before its process ended would lose the
    store, and one begun before the next daemon took the store would keep that daemon waiting until the build ends."""
    claimed = building.claim(tmp_path)
    assert claimed is not None
    runs, descriptor = claimed
    assert runs is False
    assert descriptor is not None
    began: list[bool] = []

    def build() -> None:
        with building.building(tmp_path):
            began.append(True)

    waiting = threading.Thread(target=build)
    waiting.start()
    waiting.join(0.3)
    assert (waiting.is_alive(), began) == (True, [])
    os.close(descriptor)  # its process ended, the next one is not there yet
    waiting.join(0.6)
    assert (waiting.is_alive(), began) == (True, [])
    with cluster.store_owner(tmp_path / "pg"):
        waiting.join(10)
        assert began == [True]
    assert capfd.readouterr().err == "image build waits: the daemon restarts itself\n"
    with building.building(tmp_path):
        pass
    assert capfd.readouterr().err == ""  # nothing to wait for


def test_no_second_build_begins_when_the_restart_comes_while_one_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The time of the running build is over, so the restart comes all the same: it closes the gate for the next one."""
    monkeypatch.setattr(building, "NEXT_DAEMON_S", 0.0)
    began: list[bool] = []

    def build() -> None:
        with building.building(tmp_path):
            began.append(True)

    with building.building(tmp_path):
        claimed = building.claim(tmp_path)
        assert claimed is not None
        runs, gate = claimed
        assert runs is True
        assert gate is not None
        assert building.claim(tmp_path) is None  # the gate is held
        waiting = threading.Thread(target=build)
        waiting.start()
        waiting.join(0.3)
        assert (waiting.is_alive(), began) == (True, [])
        os.close(gate)
        waiting.join(10)
        assert began == [True]


def test_a_build_goes_on_when_no_next_daemon_comes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(building, "NEXT_DAEMON_S", 0.1)
    claimed = building.claim(tmp_path)
    assert claimed is not None
    descriptor = claimed[1]
    assert descriptor is not None
    ending = threading.Timer(0.2, os.close, [descriptor])
    ending.start()
    with building.building(tmp_path):
        assert building.running(tmp_path) is True
        assert cluster.store_used(tmp_path / "pg") is False
    ending.join()


def test_a_lock_that_cannot_be_opened_is_no_build(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.touch()
    for name in (building.LOCK_NAME, building.GATE_NAME):
        (tmp_path / name).symlink_to(elsewhere)  # never followed
    with elsewhere.open() as held:
        fcntl.flock(held, fcntl.LOCK_SH)
        assert building.claim(tmp_path) == (False, None)
