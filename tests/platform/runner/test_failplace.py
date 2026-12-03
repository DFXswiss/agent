"""U-RUN failplace (HOT-59): the place of a failure for the log, never its message or a path."""

from __future__ import annotations

import errno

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
    assert failplace._file("/opt/venv/lib/agent_runner/vm/lima.py") == "agent_runner/vm/lima.py"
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


def test_a_library_frame_below_a_directory_named_agent_keeps_only_its_base_name() -> None:
    import json  # noqa: PLC0415

    def parse() -> None:
        json.loads("not json")

    error = _caught(parse)
    assert error.__traceback__ is not None
    tb = error.__traceback__
    while tb.tb_next is not None:
        tb = tb.tb_next
    stdlib = tb.tb_frame.f_code.co_filename
    assert failplace.place(error).startswith(f"{stdlib.rsplit('/', 1)[-1]}:")
    assert "/" not in failplace.place(error).split("<")[0]


def test_our_packages_count_as_our_own_frames_also_when_installed() -> None:
    assert failplace._own("/v/lib/python3.12/site-packages/agent_runner/vm/lima.py")
    assert not failplace._own("/v/lib/python3.12/site-packages/psycopg/pool.py")


def test_a_pass_that_fails_every_other_round_does_not_flap() -> None:
    """Review of HOT-59: the alarm ends only after clean passes in a row."""
    lines: list[str] = []
    alarm = failplace.PassAlarm(lines.append, "workvm")
    for _ in range(4):
        alarm.failed("slot_pass", "error=OSError errno=EMFILE at=-")
        alarm.ok("slot_pass")
    alarm.ok("health_pass")  # a pass without alarm stays quiet
    assert lines == ["runner.alert pass_failing area=workvm pass=slot_pass error=OSError errno=EMFILE at=-"]
    for _ in range(alarm.CLEAN_PASSES - 1):
        alarm.ok("slot_pass")
    assert lines[-1] == "runner.alert pass_recovered area=workvm pass=slot_pass"
    alarm.failed("reconcile", "error=RuntimeError at=-")
    alarm.clear("reconcile")  # a pass that runs no more ends its alarm at once
    alarm.clear("reconcile")
    assert lines[-2:] == [
        "runner.alert pass_failing area=workvm pass=reconcile error=RuntimeError at=-",
        "runner.alert pass_recovered area=workvm pass=reconcile",
    ]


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


def test_a_failure_to_start_a_thread_is_named_in_every_failure_line() -> None:
    """2026-12-02: `step_failed ... error=RuntimeError` hid that the process had run out of threads."""
    assert failplace.describe(RuntimeError("can't start new thread")) == (
        "error=RuntimeError reason=threads_exhausted at=-"
    )
    wrapped = OSError(errno.ENOMEM, "Cannot allocate memory")
    wrapped.__cause__ = RuntimeError("can't start new thread")
    assert failplace.describe(wrapped) == "error=OSError errno=ENOMEM reason=threads_exhausted at=-"
    assert failplace.describe(RuntimeError("other")) == "error=RuntimeError at=-"


def test_an_exception_without_traceback_and_the_frame_limit() -> None:
    assert failplace.describe(ValueError("x")) == "error=ValueError at=-"

    def deep(n: int) -> None:
        if n == 0:
            raise KeyError("k")
        deep(n - 1)

    place = failplace.place(_caught(lambda: deep(10)))
    assert place.count("<") == failplace.FRAMES - 1
