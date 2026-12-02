"""U-RUN failplace (HOT-59): the place of a failure for the log, never its message or a path."""

from __future__ import annotations

from agent_runner import failplace
from agent_runner.errors import RunnerError


def _raise_os() -> None:
    raise PermissionError(13, "Permission denied", "/private/home/slot/lima.yaml")


def _caught(work: object) -> BaseException:
    try:
        work()  # type: ignore[operator]
    except BaseException as exc:
        return exc
    raise AssertionError("nothing raised")


def test_an_os_error_names_type_errno_and_place_without_the_path() -> None:
    text = failplace.describe(_caught(_raise_os))
    assert text.startswith("error=PermissionError errno=EACCES at=")
    assert "test_failplace.py:" in text
    assert ":_raise_os<" in text
    assert "/private" not in text
    assert "Permission denied" not in text


def test_a_runner_error_names_its_code_but_not_its_item() -> None:
    def fail() -> None:
        raise RunnerError("lima_failed", "secret-item")

    text = failplace.describe(_caught(fail))
    assert "error=RunnerError code=lima_failed at=" in text
    assert "secret-item" not in text


def test_files_of_the_package_keep_their_path_below_the_package() -> None:
    assert failplace._file("/Users/someone/venv/lib/agent_runner/vm/lima.py") == "agent_runner/vm/lima.py"
    assert failplace._file("/opt/other/thing.py") == "thing.py"


def test_an_exception_without_traceback_and_the_frame_limit() -> None:
    assert failplace.describe(ValueError("x")) == "error=ValueError at=-"

    def deep(n: int) -> None:
        if n == 0:
            raise KeyError("k")
        deep(n - 1)

    place = failplace.place(_caught(lambda: deep(10)))
    assert place.count("<") == failplace.FRAMES - 1
