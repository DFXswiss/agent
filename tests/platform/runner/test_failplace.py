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
    # an installation directory named agent_... further up never appears
    assert failplace._file("/srv/agent_home/venv/lib/agent_runner/vm/lima.py") == "agent_runner/vm/lima.py"


def test_a_failure_deep_in_the_standard_library_still_names_our_place() -> None:
    import json  # noqa: PLC0415

    def parse() -> None:
        json.loads("not json")

    place = failplace.place(_caught(parse))
    innermost, *ours = place.split("<")
    assert innermost.startswith("decoder.py:")  # where it was raised
    assert ours[0].startswith("test_failplace.py:")
    assert ours[0].endswith(":parse")
    assert all(not part.startswith(("decoder.py", "__init__.py")) for part in ours)


def test_a_note_outside_a_pass_is_only_the_text() -> None:
    assert failplace.note(ValueError("x")) == "error=ValueError at=-"


def test_a_guarded_pass_without_alarm_reports_what_it_caught() -> None:
    import asyncio  # noqa: PLC0415

    lines: list[str] = []

    async def catches() -> None:
        failplace.note(OSError(24, "Too many open files"))

    async def scenario() -> tuple[bool, bool]:
        clean = await failplace.guarded(lines.append, "x", "p", asyncio.sleep(0))
        return clean, await failplace.guarded(lines.append, "x", "p", catches())

    assert asyncio.run(scenario()) == (True, False)
    assert lines == []  # a failure the pass caught was logged by the pass itself


def test_an_exception_without_traceback_and_the_frame_limit() -> None:
    assert failplace.describe(ValueError("x")) == "error=ValueError at=-"

    def deep(n: int) -> None:
        if n == 0:
            raise KeyError("k")
        deep(n - 1)

    place = failplace.place(_caught(lambda: deep(10)))
    assert place.count("<") == failplace.FRAMES - 1
