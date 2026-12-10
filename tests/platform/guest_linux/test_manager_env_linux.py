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
OTHER = "AGENT_TEST_OTHER"
RUN, ETC = conftest.ENV_GENERATOR_DIRS[0], conftest.ENV_GENERATOR_DIRS[1]
GENERATOR = ETC / "90-agent-test-foreign"
IDLE = ETC / "91-agent-test-idle"
RESTING = ETC / "92-agent-test-resting"
SHADOWED = "93-agent-test-shadowed"
BROKEN = ETC / "94-agent-test-broken"
EMPTIED = "95-agent-test-emptied"
FILES = (
    GENERATOR,
    IDLE,
    RESTING,
    ETC / SHADOWED,
    RUN / SHADOWED,
    BROKEN,
    ETC / EMPTIED,
    RUN / EMPTIED,
    RUN / GENERATOR.name,
)


def _shown() -> str:
    return subprocess.run(["systemctl", "show-environment"], capture_output=True, text=True, check=True).stdout


def _write(path: Path, text: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


@pytest.fixture
def generators() -> Iterator[None]:
    """Removes the files the tests place in the generator directories, and the masks of them, afterwards."""
    yield
    for path in FILES:
        if path.is_symlink() or path.exists():
            path.unlink()
    subprocess.run(["systemctl", "daemon-reexec"], check=True)


def test_a_variable_of_a_generator_is_cleared_by_masking_it(generators: None) -> None:
    """The generator that emits the variable is masked; one that emits only the image's names and a file that is not
    executable (systemd skips it) are left alone."""
    _write(GENERATOR, f"#!/bin/sh\necho {NAME}=1\n", 0o755)
    _write(IDLE, "#!/bin/sh\necho LANG=C.UTF-8\n", 0o755)
    _write(RESTING, f"#!/bin/sh\necho {NAME}=1\n", 0o644)
    subprocess.run(["systemctl", "daemon-reexec"], check=True)
    assert f"{NAME}=1" in _shown()
    assert conftest._generators_setting([NAME]) == [GENERATOR.name]
    conftest._clear_manager_env()
    assert NAME not in _shown()
    mask = RUN / GENERATOR.name
    assert mask.is_symlink()
    assert os.readlink(mask) == os.devnull
    assert not (RUN / IDLE.name).is_symlink()
    # masked: it runs no more, and masking it again replaces the link
    assert conftest._generators_setting([NAME]) == []
    conftest._mask_generators([GENERATOR.name])
    assert os.readlink(mask) == os.devnull


def test_a_file_that_is_not_executable_hides_no_generator(generators: None) -> None:
    """A file of the first directory that is not executable does not take the name from an executable one of a later
    directory, a line with leading blanks still names its variable, and a file that cannot be started runs nothing."""
    _write(RUN / SHADOWED, "not a generator\n", 0o644)
    _write(ETC / SHADOWED, f"#!/bin/sh\necho '  {OTHER}=1'\n", 0o755)
    _write(BROKEN, f"#!/nonexistent/interpreter\necho {OTHER}=1\n", 0o755)
    # an empty file is a mask, as a link to /dev/null is: the executable of its name in a later directory runs not
    _write(RUN / EMPTIED, "", 0o644)
    _write(ETC / EMPTIED, f"#!/bin/sh\necho {OTHER}=1\n", 0o755)
    assert conftest._generators_setting([OTHER]) == [SHADOWED]


def test_a_variable_set_environment_set_goes_without_a_mask(generators: None) -> None:
    """A variable set with `systemctl set-environment` is cleared by `unset-environment` alone, without a drop-in or a
    mask; on a clean manager environment the fixture changes nothing."""
    subprocess.run(["systemctl", "set-environment", f"{NAME}=1"], check=True)
    assert f"{NAME}=1" in _shown()
    conftest._clear_manager_env()
    assert NAME not in _shown()
    assert not (RUN / GENERATOR.name).is_symlink()
    conftest._clear_manager_env()  # nothing foreign left: nothing to do
    assert NAME not in _shown()


def test_a_variable_no_generator_sets_fails_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """A variable that stays although no generator sets it (a source the fixture does not know) is a failure that names
    the variable, never a silent skip; no generator is masked (the earlier steps, the drop-in `MANAGER_RESET` and a
    re-execution, run as on every host and are kept, as the fixture's settings are)."""
    monkeypatch.setattr(conftest, "_foreign_manager_env", lambda: [NAME])
    assert conftest._generators_setting([NAME]) == []
    with pytest.raises(pytest.fail.Exception, match=f"still holds {NAME}"):
        conftest._clear_manager_env()
    assert not (RUN / GENERATOR.name).is_symlink()


def test_a_generator_that_hangs_fails_naming_it(generators: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """A generator that runs longer than the fixture's limit is a failure naming its file, never a stuck run."""
    _write(GENERATOR, "#!/bin/sh\nsleep 30\n", 0o755)
    monkeypatch.setattr(conftest, "GENERATOR_TIMEOUT_S", 1)
    with pytest.raises(subprocess.TimeoutExpired, match=GENERATOR.name):
        conftest._generators_setting([NAME])
