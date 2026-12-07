"""U-RUN-github (ADR-552): the excerpts of a GitHub Actions job log around its failures (`github.joblogs`), with logs
in the form GitHub writes them - a time prefix on every line, groups, colours - for a pytest failure, a Python
traceback, GitHub's `##[error]` annotations, a job that ran out of time, a log without any marker and a huge log cut to
the budget."""

from __future__ import annotations

from agent_runner.github import joblogs
from agent_runner.github.joblogs import Excerpt, clean, marker_of, trim

STAMP = "2026-12-04T10:15:{:02d}.{:07d}Z "


def log(*lines: str) -> bytes:
    """A job log as GitHub serves it: every line with its time prefix, CRLF line ends."""
    stamped = [STAMP.format(number % 60, number) + line for number, line in enumerate(lines)]
    return ("\r\n".join(stamped) + "\r\n").encode("utf-8")


def excerpts(data: bytes, *, pieces: int = 1, **budget: int) -> tuple[list[dict[str, object]], bool]:
    found = Excerpt(**budget)
    size = max(1, len(data) // pieces)
    for start in range(0, len(data), size):
        found.feed(data[start : start + size])
    return found.finish()


SETUP = [
    "##[group]Run actions/checkout@v4",
    "with:",
    "  repository: example-org/example-repo",
    "##[endgroup]",
    "Syncing repository: example-org/example-repo",
    "##[group]Run pip install -e .[platform-test]",
    "Collecting pytest",
    "Successfully installed pytest-8.3.3",
    "##[endgroup]",
]
PYTEST = [
    "##[group]Run coverage run -m pytest -n 4 tests/platform",
    "============================= test session starts ==============================",
    "platform linux -- Python 3.12.7, pytest-8.3.3, pluggy-1.5.0",
    "collected 4211 items",
    "",
    "tests/platform/runner/test_a.py ........................................ [  1%]",
    "tests/platform/runner/test_b.py .......F................................ [  2%]",
    "tests/platform/runner/test_c.py ........................................ [  3%]",
    "",
    "=================================== FAILURES ===================================",
    "_______________________________ test_rounds_up ________________________________",
    "",
    "    def test_rounds_up() -> None:",
    ">       assert round_up(1.5) == 3",
    "E       assert 2 == 3",
    "E        +  where 2 = round_up(1.5)",
    "",
    "tests/platform/runner/test_b.py:41: AssertionError",
    "=========================== short test summary info ============================",
    "FAILED tests/platform/runner/test_b.py::test_rounds_up - assert 2 == 3",
    "ERROR tests/platform/runner/test_c.py::test_store - psycopg.OperationalError: connection refused",
    "============= 1 failed, 4209 passed, 1 error in 312.45s (0:05:12) =============",
    "##[error]Process completed with exit code 1.",
]


def test_a_pytest_failure_keeps_the_failure_section_the_summary_and_the_exit_code() -> None:
    found, cut = excerpts(log(*SETUP, *PYTEST), pieces=7)
    assert cut is False
    text = "\n".join(str(item["text"]) for item in found)
    for expected in (
        "=================================== FAILURES ===================================",
        "E       assert 2 == 3",
        "tests/platform/runner/test_b.py:41: AssertionError",
        "FAILED tests/platform/runner/test_b.py::test_rounds_up - assert 2 == 3",
        "ERROR tests/platform/runner/test_c.py::test_store - psycopg.OperationalError: connection refused",
        "##[error]Process completed with exit code 1.",
    ):
        assert expected in text, expected
    assert "Successfully installed" not in text  # far from every failure line
    assert "2026-12-04T" not in text
    assert "\r" not in text
    numbers = [int(str(item["line"])) for item in found]
    assert numbers == sorted(numbers)
    assert numbers[0] == len(SETUP) + PYTEST.index(PYTEST[9]) + 1
    lines = [line for item in found for line in str(item["text"]).split("\n")]
    assert len(lines) == len(set(zip(lines, range(len(lines)), strict=True)))  # no line taken twice


def test_a_traceback_and_the_exception_line() -> None:
    data = log(
        "Run python -m scripts.check_migrations",
        "Checking 412 migrations",
        "Traceback (most recent call last):",
        '  File "/home/runner/work/agent/scripts/check_migrations.py", line 88, in <module>',
        "    main()",
        '  File "/home/runner/work/agent/scripts/check_migrations.py", line 80, in main',
        "    raise ValueError(f'duplicate migration {name}')",
        "ValueError: duplicate migration 0050_operation_quota",
        "##[error]Process completed with exit code 1.",
    )
    found, cut = excerpts(data)
    assert cut is False
    assert len(found) == 1
    assert found[0]["line"] == 2  # one line before the traceback
    text = str(found[0]["text"])
    assert text.startswith("Checking 412 migrations\nTraceback (most recent call last):")
    assert text.endswith(
        "ValueError: duplicate migration 0050_operation_quota\n##[error]Process completed with exit code 1."
    )


def test_error_annotations_and_colours() -> None:
    data = log(
        "\x1b[36;1mnpm ci\x1b[0m",
        "added 812 packages in 21s",
        "\x1b[31mError\x1b[0m: src/core/crypto/dedupe.ts(12,3): error TS2322: Type 'boolean' is not assignable.",
        "##[error]src/core/crypto/dedupe.ts(12,3): error TS2322: Type 'boolean' is not assignable.",
        "##[warning]Node.js 16 actions are deprecated.",
        "Cleaning up orphan processes",
    )
    found, cut = excerpts(data)
    assert cut is False
    text = str(found[0]["text"])
    assert "\x1b" not in text
    assert "##[error]src/core/crypto/dedupe.ts(12,3)" in text
    assert text.endswith("Cleaning up orphan processes")  # two lines after the annotation


def test_a_job_that_ran_out_of_time() -> None:
    lines = [f"tests/platform/runner/test_slow.py::test_{n} PASSED" for n in range(40)]
    data = log(
        *lines,
        "##[error]The job running on runner GitHub Actions 12 has exceeded the maximum execution time of 10 minutes.",
        "##[error]The operation was canceled.",
    )
    found, cut = excerpts(data)
    assert cut is False
    text = str(found[0]["text"])
    assert found[0]["line"] == 31  # the ten lines before the time limit
    assert text.endswith("##[error]The operation was canceled.")
    assert "exceeded the maximum execution time of 10 minutes" in text


def test_the_lines_after_an_exit_code_are_not_taken() -> None:
    data = log(
        "make: *** [Makefile:12: test] Error 2", "Error: Process completed with exit code 2.", "Post job cleanup."
    )
    assert excerpts(data) == (
        [{"line": 1, "text": "make: *** [Makefile:12: test] Error 2\nError: Process completed with exit code 2."}],
        False,
    )


def test_a_log_without_any_marker_gives_its_last_lines() -> None:
    lines = [f"step output {n}" for n in range(100)]
    found, cut = excerpts(log(*lines))
    assert cut is False
    assert found == [{"line": 61, "text": "\n".join(lines[60:])}]
    assert excerpts(b"") == ([], False)


def test_a_huge_log_is_cut_to_the_budget_keeping_the_first_and_the_last_failures() -> None:
    lines: list[str] = []
    for n in range(3000):
        lines += [f"tests/platform/test_{n}.py::test_case PASSED"] * 5
        lines.append(f"FAILED tests/platform/test_{n}.py::test_case - assert {n} == 0")
    lines.append("##[error]Process completed with exit code 1.")
    data = log(*lines)
    assert len(data) > 1_000_000
    found, cut = excerpts(data, pieces=50)
    assert cut is True
    texts = [str(item["text"]) for item in found]
    assert "assert 0 == 0" in texts[0]  # the first failure stays
    assert texts[-1].endswith("##[error]Process completed with exit code 1.")  # and so does the end
    assert "assert 1500 == 0" not in "\n".join(texts)  # the middle is left out
    assert sum(len(text.split("\n")) for text in texts) <= joblogs.JOB_LINES
    assert sum(len(text.encode("utf-8")) + 1 for text in texts) <= joblogs.JOB_BYTES


def test_a_long_run_of_failure_lines_is_split_and_long_lines_are_cut() -> None:
    lines = [f"FAILED tests/test_many.py::test_{n} - assert False" for n in range(200)]
    found, cut = excerpts(log(*lines), lines=40, size=100_000)
    assert cut is True
    numbers = [int(str(item["line"])) for item in found]
    assert numbers[0] == 1
    assert numbers[-1] > 100
    long, shortened = clean("E   " + "x" * 1000)
    assert shortened is True
    assert long.endswith(joblogs.CUT_MARK)
    assert len(long) == joblogs.LINE_CHARS + 6
    found, cut = excerpts(log("E   " + "y" * 1000, "##[error]Process completed with exit code 2."))
    assert cut is True
    assert joblogs.CUT_MARK in str(found[0]["text"])


def test_an_endless_line_keeps_only_its_beginning() -> None:
    found = Excerpt()
    found.feed(b"##[error]" + b"z" * 10_000)
    found.feed(b"z" * 10_000)
    assert len(found.partial) == joblogs.PARTIAL_BYTES
    excerpts_, cut = found.finish()
    assert cut is True
    assert str(excerpts_[0]["text"]).startswith("##[error]zzz")


def test_a_window_too_large_for_its_half_keeps_its_last_lines() -> None:
    # the first window takes the head; the next one holds more bytes than the tail's half: only its last lines stay
    lines = ["FAILED tests/test_first.py::test_one - boom", *[f"output {n}" for n in range(60)]]
    lines += [f"noise line {n}".ljust(50, ".") for n in range(30)] + ["##[error]Process completed with exit code 1."]
    found, cut = excerpts(log(*lines), size=600)
    assert cut is True
    assert found[0] == {"line": 1, "text": "FAILED tests/test_first.py::test_one - boom\noutput 0"}
    last = str(found[-1]["text"]).split("\n")
    assert last[-1] == "##[error]Process completed with exit code 1."
    assert len(last) == 6
    assert found[-1]["line"] == len(lines) - 5


def test_markers_and_trim() -> None:
    assert marker_of("plain output") is None
    names = {
        "Error: Process completed with exit code 2.": "exit_code",
        "Error: The operation was canceled.": "timeout",
        "pytest: test timed out after 60s": "timeout",
        "##[error]Something failed": "error",
        "Traceback (most recent call last):": "traceback",
        "==================================== ERRORS ====================================": "pytest_section",
        "ERROR tests/x.py::test_y - KeyError": "pytest_summary",
        "E       KeyError: 'x'": "assertion",
        "AssertionError": "exception",
        "psycopg.OperationalError: connection refused": "exception",
    }
    for line, name in names.items():
        found = marker_of(line)
        assert found is not None, line
        assert found.name == name, line
    window = joblogs.Window(5, ["a", "b", "c"])
    assert trim(window, 2, 1000) is True
    assert (window.first, window.lines) == (6, ["b", "c"])
    assert trim(window, 2, 1000) is False
    assert window.as_json() == {"line": 6, "text": "b\nc"}
    # a last line larger than the size keeps its beginning; no line at all is allowed: it goes
    single = joblogs.Window(3, ["abcdef"])
    assert trim(single, 1, 4) is True
    assert (single.first, single.lines) == (3, ["abc"])
    assert trim(joblogs.Window(1, ["abc"]), 1, 0) is True
    gone = joblogs.Window(1, ["a"])
    assert trim(gone, 0, 1000) is True
    assert gone.lines == []


def test_a_single_line_larger_than_the_tail_keeps_its_beginning() -> None:
    # the only window of the tail half is one line of four-byte characters larger than the half: its beginning stays,
    # at its own line number, and the excerpts say that they are cut
    found, cut = excerpts(("ok\nFAILED " + "\U0001d11e" * 500 + "\n").encode("utf-8"), size=3072)
    assert cut is True
    assert [entry["line"] for entry in found] == [2]
    text = str(found[0]["text"])
    assert text.startswith("FAILED \U0001d11e")
    assert len(text.encode("utf-8")) + 1 <= 3072 // 2
