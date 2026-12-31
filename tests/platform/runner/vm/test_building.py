"""The lock of an image build (`agent_runner.vm.building`): the daemon sees a build that runs in another process and
none that ended, however it ended."""

from __future__ import annotations

import subprocess
import sys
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


def test_a_lock_that_cannot_be_opened_is_no_build(tmp_path: Path) -> None:
    (tmp_path / building.LOCK_NAME).symlink_to(tmp_path / "elsewhere")
    assert building.running(tmp_path) is False
