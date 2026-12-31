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


def test_a_build_begins_only_once_the_claim_of_the_daemon_ends(tmp_path: Path) -> None:
    """The daemon looked, found no build and decided its restart: a build begun before its process ended would lose the
    store."""
    runs, descriptor = building.claim(tmp_path)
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
    os.close(descriptor)
    waiting.join(10)
    assert began == [True]
    with building.building(tmp_path):
        assert building.claim(tmp_path) == (True, None)


def test_a_lock_that_cannot_be_opened_is_no_build(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.touch()
    (tmp_path / building.LOCK_NAME).symlink_to(elsewhere)  # never followed
    with elsewhere.open() as held:
        fcntl.flock(held, fcntl.LOCK_SH)
        assert building.claim(tmp_path) == (False, None)
