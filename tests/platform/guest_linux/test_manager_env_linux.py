"""The guest tests give systemd the golden image's manager environment (`conftest._clear_manager_env`): a variable a
system environment generator emits survives `unset-environment`, an empty `DefaultEnvironment=` and every
re-execution, so the generator is masked for this boot (GitHub's runners set `SGX_AESM_ADDR` that way)."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from . import conftest

pytestmark = pytest.mark.linux

NAME = "AGENT_TEST_FOREIGN"
GENERATOR = conftest.ENV_GENERATOR_DIRS[1] / "90-agent-test-foreign"
IDLE = conftest.ENV_GENERATOR_DIRS[1] / "91-agent-test-idle"


def _shown() -> str:
    return subprocess.run(["systemctl", "show-environment"], capture_output=True, text=True, check=True).stdout


@pytest.fixture
def foreign_generator() -> Iterator[Path]:
    """A generator that emits `NAME`, one that emits nothing and a non-executable file, active after a re-execution;
    all removed (with their masks) afterwards."""
    GENERATOR.parent.mkdir(parents=True, exist_ok=True)
    GENERATOR.write_text(f"#!/bin/sh\necho {NAME}=1\n")
    GENERATOR.chmod(0o755)
    IDLE.write_text("#!/bin/sh\necho LANG=C.UTF-8\n")
    IDLE.chmod(0o644)  # not executable: never run
    subprocess.run(["systemctl", "daemon-reexec"], check=True)
    yield GENERATOR
    for path in (GENERATOR, IDLE, conftest.ENV_GENERATOR_DIRS[0] / GENERATOR.name):
        if path.is_symlink() or path.exists():
            path.unlink()
    subprocess.run(["systemctl", "daemon-reexec"], check=True)


def test_a_variable_of_a_generator_is_cleared_by_masking_it(foreign_generator: Path) -> None:
    assert f"{NAME}=1" in _shown()
    assert conftest._generators_setting([NAME]) == [foreign_generator.name]
    conftest._clear_manager_env()
    assert NAME not in _shown()
    mask = conftest.ENV_GENERATOR_DIRS[0] / foreign_generator.name
    assert mask.is_symlink()
    assert os.readlink(mask) == os.devnull
    # masked: it runs no more, and masking it again replaces the link
    assert conftest._generators_setting([NAME]) == []
    conftest._mask_generators([foreign_generator.name])
    assert os.readlink(mask) == os.devnull


def test_a_variable_no_generator_sets_fails_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """A variable that stays although no generator sets it (a source the fixture does not know) is a failure that names
    the variable, never a silent skip; nothing is masked."""
    monkeypatch.setattr(conftest, "_foreign_manager_env", lambda: [NAME])
    assert conftest._generators_setting([NAME]) == []
    with pytest.raises(pytest.fail.Exception, match=f"still holds {NAME}"):
        conftest._clear_manager_env()
    assert not (conftest.ENV_GENERATOR_DIRS[0] / GENERATOR.name).is_symlink()


def test_a_generator_that_hangs_fails_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """A generator that waits longer than systemd would is a failure naming its file, never a stuck run."""
    GENERATOR.parent.mkdir(parents=True, exist_ok=True)
    GENERATOR.write_text("#!/bin/sh\nsleep 30\n")
    GENERATOR.chmod(0o755)
    monkeypatch.setattr(conftest, "GENERATOR_TIMEOUT_S", 1)
    try:
        with pytest.raises(subprocess.TimeoutExpired, match=GENERATOR.name):
            conftest._generators_setting([NAME])
    finally:
        GENERATOR.unlink()
