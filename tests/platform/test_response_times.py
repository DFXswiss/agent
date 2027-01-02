"""`scripts/response_times.py`: the hub's `hub.request` lines merged into the response-time file, the slowest request of
every endpoint in the fed log, never an older log over a newer one."""

from __future__ import annotations

import importlib.util
import io
import logging
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

import pytest

from agent_hub.http import timing
from tests.platform.hub.measured import measured as figure_of

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("response_times_under_test", ROOT / "scripts" / "response_times.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


times = load()

HEADER = "endpoint,duration_ms,measured_at,ignored_until\n"
"""The form from before the maxima, which a file keeps; a new file has them (`short`, `test_maximum.py`)."""
FULL = ",".join(times.HEADER) + "\n"
REPOSITORY = times.endpoints
ROUTES = {
    *("GET /v1/config", "GET /v1/me", "GET /v1/a", "GET /v1/health", "POST /v1/tasks", "GET /v1/tasks/{task}"),
    *("GET /v1/device/pr-watch", "POST /v1/device/pr-watch"),
}


@pytest.fixture(autouse=True)
def _routes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The routes of the hub in these tests; `REPOSITORY` reads the real ones."""
    monkeypatch.setattr(times, "endpoints", lambda: ROUTES)


def line(at: str, method: str, route: str, ms: str, *, budget: str = "ok") -> str:
    """A line of `docker logs --timestamps` of the hub, as `agent_hub.http.timing` writes it."""
    return (
        f"{at} INFO:     hub.request method={method} route={route} kind=plain status=200 ms={ms}"
        f" budget={budget} statements=2 db_ms=1.0\n"
    )


def short(text: str) -> str:
    """The text of a new file without the maxima, after every row was seen to have the default."""
    if not text.startswith(FULL):
        return text
    lines = text.removeprefix(FULL).splitlines()
    assert all(line.endswith(",500,") for line in lines if line), text
    return HEADER + "".join(line.removesuffix(",500,") + "\n" for line in lines)


def run(tmp_path: Path, held: str | None, *lines: str) -> tuple[int, str, Path]:
    path = tmp_path / "response-times.csv"
    if held is not None:
        path.write_text(held, encoding="utf-8")
    code = times.main(["--file", str(path)], stdin=io.StringIO("".join(lines)))
    return code, short(path.read_text(encoding="utf-8")) if path.exists() else "", path


def test_a_newer_measurement_replaces_the_row_and_the_others_stay(tmp_path: Path) -> None:
    held = HEADER + "GET /v1/config,18.0,2026-12-24T08:58:08.537Z,\nGET /v1/me,60.9,2026-12-24T08:58:08.685Z,\n"
    code, text, _ = run(tmp_path, held, line("2026-12-24T10:00:00.123456789Z", "GET", "/v1/config", "7.5"))
    assert code == 0
    assert text == HEADER + "GET /v1/config,7.5,2026-12-24T10:00:00.123Z,\nGET /v1/me,60.9,2026-12-24T08:58:08.685Z,\n"


def test_an_older_or_equally_old_measurement_never_replaces_a_row(tmp_path: Path) -> None:
    held = HEADER + "GET /v1/config,18.0,2026-12-24T08:58:08.537Z,\n"
    older = line("2026-12-24T08:00:00.000000000Z", "GET", "/v1/config", "1.0")
    same = line("2026-12-24T08:58:08.537000000Z", "GET", "/v1/config", "2.0")
    code, text, _ = run(tmp_path, held, older, same)
    assert code == 0
    assert text == held


def test_a_time_in_the_future_never_holds_a_row(tmp_path: Path) -> None:
    """It comes from a wrong clock: a real measurement replaces it, in any order of the lines, and never the reverse. In
    one log the time is the real one, and the duration of the request counts like every other."""
    late = line("2999-01-01T00:00:00Z", "GET", "/v1/me", "9.0")
    real = line("2026-12-24T10:00:00Z", "GET", "/v1/me", "2.0")
    want = HEADER + "GET /v1/me,2.0,2026-12-24T10:00:00.000Z,\n"
    held = HEADER + "GET /v1/me,9.0,2999-01-01T00:00:00.000Z,\n"
    assert run(tmp_path, held, real)[1] == want
    assert run(tmp_path, want, late)[1] == want
    slowest = HEADER + "GET /v1/me,9.0,2026-12-24T10:00:00.000Z,\n"
    assert run(tmp_path, None, late, real)[1] == slowest
    (tmp_path / "response-times.csv").unlink()
    assert run(tmp_path, None, real, late)[1] == slowest


def test_a_row_from_the_future_gives_way_to_a_measurement(tmp_path: Path) -> None:
    held = HEADER + "GET /v1/config,18.0,2999-01-01T00:00:00.000Z,\nGET /v1/me,60.9,2999-01-01T00:00:00.000Z,\n"
    _, text, _ = run(tmp_path, held, line("2026-12-24T10:00:00Z", "GET", "/v1/config", "7.5"))
    assert text == HEADER + "GET /v1/config,7.5,2026-12-24T10:00:00.000Z,\nGET /v1/me,60.9,2999-01-01T00:00:00.000Z,\n"


def test_times_compare_at_the_milliseconds_the_file_keeps(tmp_path: Path) -> None:
    """Review 1 of #2507 at 38862a2d: a line older than the row but in its millisecond never replaces it, and a
    second feed of such a line reports nothing replaced."""
    held = HEADER + "GET /v1/config,18.0,2026-12-24T08:58:08.537Z,\n"
    older = line("2026-12-24T08:58:08.537999999Z", "GET", "/v1/config", "1.0")
    code, text, _ = run(tmp_path, held, older)
    assert code == 0
    assert text == held


def test_of_two_lines_of_the_same_time_the_slower_decides(tmp_path: Path) -> None:
    first = line("2026-12-24T10:00:00.100Z", "GET", "/v1/me", "3.0")
    second = line("2026-12-24T10:00:00.100400Z", "GET", "/v1/me", "4.0")
    _, text, path = run(tmp_path, None, first, second)
    assert text == HEADER + "GET /v1/me,4.0,2026-12-24T10:00:00.100Z,\n"
    picked, skipped = times.newest(["another line\n", first, "hub.request without a time\n", second])
    assert (picked["GET /v1/me"].duration_ms, skipped) == ("3.0", 1)  # the pick of a single measurement
    path.unlink()
    assert run(tmp_path, None, second, first)[1] == text


COUNTS = "endpoint,requests,over_max,measured_at\n"


def test_the_slowest_request_of_the_log_decides_whatever_the_order_of_its_lines(tmp_path: Path) -> None:
    lines = [
        line("2026-12-24T10:00:02.000Z", "GET", "/v1/me", "3.0"),
        line("2026-12-24T10:00:03.000Z", "GET", "/v1/me", "4.0"),
        line("2026-12-24T10:00:01.000Z", "GET", "/v1/me", "690.4"),
        line("2026-12-24T10:00:00.000Z", "GET", "/v1/me", "500.0"),
        line("2026-12-24T10:00:04.000Z", "GET", "/v1/a", "5.0"),
    ]
    held = HEADER + f"GET /v1/me,860.9,{AT},{UNTIL}\n"
    for order in (lines, lines[::-1]):
        code, text, path = run(tmp_path, held, *order)
        assert code == 0
        assert text == HEADER + (
            f"GET /v1/a,5.0,2026-12-24T10:00:04.000Z,\n\nGET /v1/me,690.4,2026-12-24T10:00:03.000Z,{UNTIL}\n"
        ), "the ignore entry stays although the newest request was fast"
        counts = path.with_name(times.COUNTS)
        assert counts.read_text(encoding="utf-8") == COUNTS + "GET /v1/me,4,1,2026-12-24T10:00:03.000Z\n"
        assert run(tmp_path, None, *order)[1] == text  # the same log again
        assert counts.read_text(encoding="utf-8") == COUNTS + "GET /v1/me,4,1,2026-12-24T10:00:03.000Z\n"
        counts.unlink()


def test_the_shorter_of_two_logs_with_one_end_never_hides_the_slow_request_of_the_longer(tmp_path: Path) -> None:
    slow = line("2026-12-24T10:00:00Z", "GET", "/v1/me", "700.0")
    fast = line("2026-12-24T10:00:01Z", "GET", "/v1/me", "4.0")
    end = line("2026-12-24T10:00:02Z", "GET", "/v1/me", "5.0")
    want = HEADER + "GET /v1/me,700.0,2026-12-24T10:00:02.000Z,\n"
    counted = COUNTS + "GET /v1/me,3,1,2026-12-24T10:00:02.000Z\n"
    for logs in (((fast, end), (slow, fast, end)), ((slow, fast, end), (fast, end))):
        path = tmp_path / "response-times.csv"
        path.unlink(missing_ok=True)
        path.with_name(times.COUNTS).unlink(missing_ok=True)
        for log in logs:
            run(tmp_path, None, *log)
        assert short(path.read_text(encoding="utf-8")) == want
        assert path.with_name(times.COUNTS).read_text(encoding="utf-8") == counted


@pytest.mark.parametrize(
    ("one", "two", "ms", "count"),
    [
        (("3.0", "5.0"), ("700.0", "5.0"), "700.0", "2,1"),
        (("3.0", "5.0"), ("700.0",), "700.0", ""),
        (("620.0", "630.0", "5.0"), ("700.0", "5.0"), "700.0", "2,1"),
        (("700.0", "5.0"), ("700.0", "600.0", "5.0"), "700.0", "3,2"),
        (("7.0", "5.0"), ("7.0", "6.0", "5.0"), "7.0", "3,0"),
    ],
)
def test_of_two_logs_with_one_end_the_count_never_contradicts_the_row(
    tmp_path: Path, one: tuple[str, ...], two: tuple[str, ...], ms: str, count: str
) -> None:
    """In both orders of the feeds and of the sides of a merge."""
    end = "2026-12-24T10:00:09.000Z"
    path, counts = tmp_path / "response-times.csv", tmp_path / times.COUNTS
    row = f"GET /v1/me,{ms},{end},\n"
    counted = COUNTS + (f"GET /v1/me,{count},{end}\n" if count else "")

    def held() -> str:
        return counts.read_text(encoding="utf-8") if counts.exists() else COUNTS

    for logs in ((one, two), (two, one)):
        rows, numbers = [], []
        for log in logs:
            feed = [
                line(f"2026-12-24T10:00:0{10 - len(log) + at}Z", "GET", "/v1/me", took) for at, took in enumerate(log)
            ]
            path.unlink(missing_ok=True)
            counts.unlink(missing_ok=True)
            rows.append(run(tmp_path, None, *feed)[1].removeprefix(HEADER))
            numbers.append(held().removeprefix(COUNTS))
            if len(rows) == 1:
                first = feed
        run(tmp_path, None, *first)  # onto the second log
        assert (short(path.read_text(encoding="utf-8")), held()) == (HEADER + row, counted)
        for file, head, (ours, base) in ((path, HEADER, rows), (counts, COUNTS, numbers)):
            file.write_text(f"{head}<<<<<<< ours\n{ours}=======\n{base}>>>>>>> base\n", encoding="utf-8")
        assert option(path, "--resolve") == 0
        assert row in path.read_text(encoding="utf-8")
        assert held() == counted


def test_a_log_with_slow_requests_is_named_also_when_a_newer_row_stays(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A value of a test VM of a minute later: its row stays, and the log's requests are neither lost nor silent."""
    held = HEADER + "GET /v1/me,3.1,2026-12-24T11:00:00.000Z,\n"
    lines = [line(f"2026-12-24T10:00:0{at}Z", "GET", "/v1/me", ms) for at, ms in enumerate(("779.1", "3.0"))]
    entered = line("2026-12-24T10:00:00Z", "GET", "/v1/a", "500.1")
    _, text, path = run(tmp_path, held, *lines, entered)
    assert text == HEADER + "GET /v1/a,500.1,2026-12-24T10:00:00.000Z,\n\n" + held.removeprefix(HEADER)
    said = capsys.readouterr().err
    assert "over 500 ms: GET /v1/a: 1 of 1 requests, the slowest 500.1 ms\n" in said
    assert "GET /v1/me: 1 of 2 requests, the slowest 779.1 ms; not entered, its row of 3.1 ms stays\n" in said
    counts = path.with_name(times.COUNTS)
    kept = COUNTS + "GET /v1/me,2,1,2026-12-24T10:00:01.000Z\n"
    assert counts.read_text(encoding="utf-8") == kept
    run(tmp_path, None, line("2026-12-24T12:00:00Z", "GET", "/v1/me", "2.0"))  # one request leaves the last log's count
    assert counts.read_text(encoding="utf-8") == kept
    path.with_name(times.PRODUCTION).write_text("endpoint,duration_ms,measured_at\n", encoding="utf-8")
    test_vm = [line(f"2026-12-24T13:00:0{at}Z", "GET", "/v1/me", "2.0") for at in range(2)]
    assert times.main(["--file", str(path), "--keep-production"], stdin=io.StringIO("".join(test_vm))) == 0
    assert counts.read_text(encoding="utf-8") == kept


@pytest.mark.parametrize(
    "counts",
    [
        "endpoint,requests\n",
        COUNTS + "GET /v1/me,2,1\n",
        COUNTS + "GET /v1/me,1,2,2026-12-24T10:00:00.000Z\n",
        COUNTS + "GET /v1/me,many,2,2026-12-24T10:00:00.000Z\n",
        COUNTS + "GET /v1/me,2,1,today\n",
        COUNTS + "GET /v1/me,2,1,2026-12-24T10:00:00.000Z\n" * 2,
    ],
)
def test_counts_of_another_shape_stop_the_feed_and_nothing_is_written(tmp_path: Path, counts: str) -> None:
    path = tmp_path / times.COUNTS
    path.write_text(counts, encoding="utf-8")
    lines = [line(f"2026-12-24T11:00:0{at}Z", "GET", "/v1/me", "2.0") for at in range(2)]
    assert run(tmp_path, HEADER, *lines)[:2] == (2, HEADER)
    assert path.read_text(encoding="utf-8") == counts


def test_the_counts_follow_the_routes_and_the_resolved_merge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neighbouring counts have a blank line between them; of a conflict each endpoint keeps its newer count."""
    old, new = "2026-12-24T10:00:00.000Z", "2026-12-24T11:00:00.000Z"
    path, counts = tmp_path / "response-times.csv", tmp_path / times.COUNTS
    path.write_text(HEADER + "GET /v1/a,0,0,\n\nGET /v1/me,0,0,\n", encoding="utf-8")
    counts.write_text(
        COUNTS + f"<<<<<<< ours\nGET /v1/a,5,1,{new}\n\nGET /v1/me,7,0,{old}\n=======\n"
        f"GET /v1/a,9,9,{old}\n\nGET /v1/me,8,2,{old}\n\nGET /v1/old,2,2,{old}\n>>>>>>> base\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(times, "endpoints", lambda: {"GET /v1/a", "GET /v1/me"})
    assert option(path, "--resolve") == 0
    assert counts.read_text(encoding="utf-8") == COUNTS + f"GET /v1/a,5,1,{new}\n\nGET /v1/me,8,2,{old}\n"
    monkeypatch.setattr(times, "endpoints", lambda: {"GET /v1/me"})
    assert option(path, "--routes") == 0
    assert counts.read_text(encoding="utf-8") == COUNTS + f"GET /v1/me,8,2,{old}\n"


def test_the_counts_of_the_repository_are_in_form() -> None:
    """The file is there once a log was fed."""
    counts = times.counts_beside(times.FILE)
    assert counts.keys() <= REPOSITORY()
    if counts:
        text = times.FILE.with_name(times.COUNTS).read_text(encoding="utf-8")
        assert times.counts_text(counts.values()) == text


def test_new_endpoints_are_added_sorted_by_path_then_method(tmp_path: Path) -> None:
    held = HEADER + "GET /v1/tasks/{task},285.4,2026-12-24T08:58:09.290Z,\n"
    lines = (
        line("2026-12-24T10:00:00Z", "POST", "/v1/device/pr-watch", "482.6"),
        line("2026-12-24T10:00:00Z", "GET", "/v1/device/pr-watch", "266.6"),
    )
    code, text, _ = run(tmp_path, held, *lines)
    assert code == 0
    assert text.splitlines()[1:] == [
        "GET /v1/device/pr-watch,266.6,2026-12-24T10:00:00.000Z,",
        "",
        "POST /v1/device/pr-watch,482.6,2026-12-24T10:00:00.000Z,",
        "",
        "GET /v1/tasks/{task},285.4,2026-12-24T08:58:09.290Z,",
    ]


def test_every_request_counts_not_only_the_slow_ones(tmp_path: Path) -> None:
    lines = (
        line("2026-12-24T10:00:00Z", "GET", "/v1/health", "1.1"),
        line("2026-12-24T10:00:01Z", "POST", "/v1/tasks", "1084.6", budget="over"),
        "2026-12-24T10:00:01Z WARNING:  hub.slow method=POST route=/v1/tasks ms=1084.6 db_ms=12.0\n",
    )
    _, text, _ = run(tmp_path, None, *lines)
    rows = ("GET /v1/health,1.1,2026-12-24T10:00:00.000Z,\n", "POST /v1/tasks,1084.6,2026-12-24T10:00:01.000Z,\n")
    assert text == HEADER + "\n".join(rows)


def test_a_whole_zero_is_a_measurement_and_reads_back(tmp_path: Path) -> None:
    _, text, _ = run(tmp_path, None, line("2026-12-24T10:00:00Z", "GET", "/v1/me", "0"))
    assert text == HEADER + "GET /v1/me,0.0,2026-12-24T10:00:00.000Z,\n"


def test_an_offset_is_turned_into_utc(tmp_path: Path) -> None:
    _, text, _ = run(tmp_path, None, line("2026-12-24T11:00:00.5+01:00", "GET", "/v1/me", "2.0"))
    assert text == HEADER + "GET /v1/me,2.0,2026-12-24T10:00:00.500Z,\n"


def test_lines_without_a_timestamp_or_with_a_broken_field_are_skipped_and_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    held = HEADER + "GET /v1/me,60.9,2026-12-24T08:58:08.685Z,\n"
    lines = (
        "INFO:     hub.request method=GET route=/v1/me kind=plain status=200 ms=1.0 budget=ok\n",
        line("2026-12-24T10:00:00", "GET", "/v1/me", "1.0"),  # no time zone
        line("2026-12-24T10:00:00Z", "GET", "/v1/me", "fast"),
        line("2026-12-24T10:00:00Z", "GET", "/v1/me", "-1.0"),
        line("0001-01-01T00:00:00+01:00", "GET", "/v1/me", "1.0"),  # before the year 1 in UTC
        '2026-12-24T10:00:00Z INFO:     127.0.0.1:1 - "GET /v1/me HTTP/1.1" 200 OK\n',  # no hub.request line
    )
    code, text, _ = run(tmp_path, held, *lines)
    assert code == 0
    assert text == held
    assert "0 rows replaced, 0 added, 5 hub.request lines skipped" in capsys.readouterr().err


def test_feeding_the_same_log_twice_changes_nothing(tmp_path: Path) -> None:
    lines = (line("2026-12-24T10:00:00Z", "GET", "/v1/me", "2.0"), line("2026-12-24T10:00:01Z", "GET", "/v1/a", "3.0"))
    _, first, path = run(tmp_path, None, *lines)
    _, second, _ = run(tmp_path, first, *lines)
    assert first == second
    assert list(path.parent.iterdir()) == [path]


def test_two_runs_at_the_same_time_keep_both_rows(tmp_path: Path) -> None:
    """The second run waits from its reading on until the first one wrote."""
    path = tmp_path / "response-times.csv"
    path.write_text(HEADER + "GET /v1/a,0,0,\nGET /v1/me,0,0,\n", encoding="utf-8")
    second = threading.Thread(
        target=times.update, args=(path, [line("2026-12-24T10:00:01Z", "GET", "/v1/a", "3.0")], ROUTES)
    )
    with times.alone(path):
        held = times.held_in(path)
        second.start()
        second.join(0.2)
        assert second.is_alive()
        times.store(path, times.merged(held, times.newest([line("2026-12-24T10:00:00Z", "GET", "/v1/me", "2.0")])[0]))
    second.join(10)
    assert path.read_text(encoding="utf-8") == (
        HEADER + "GET /v1/a,3.0,2026-12-24T10:00:01.000Z,\nGET /v1/me,2.0,2026-12-24T10:00:00.000Z,\n"
    )


def test_missing_routes_are_said_and_nothing_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(times, "endpoints", lambda: REPOSITORY(tmp_path))
    assert times.main(["--file", str(tmp_path / "times.csv"), "--routes"]) == 2
    assert "nothing was written" in capsys.readouterr().err


def test_a_file_of_another_shape_is_never_written(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    new = line("2026-12-24T10:00:00Z", "GET", "/v1/me", "2.0")
    for held in (
        "measured_at,duration_ms,endpoint\n2026-12-24T08:58:08.685Z,60.9,GET /v1/me\n",
        HEADER + "GET /v1/me,60.9,2026-12-24T08:58:08.685Z,,extra\n",
        HEADER + "GET /v1/me,60.9,2026-12-24T08:58:08.685Z,\nGET /v1/me,1.0,2026-12-24T08:58:09.000Z,\n",
        HEADER + f"GET /v1/me,{'1' * 200_000},2026-12-24T08:58:08.685Z,\n",  # over the limit of the CSV reader
    ):
        code, text, _ = run(tmp_path, held, new)
        assert code == 2
        assert text == held
        assert "nothing was written" in capsys.readouterr().err


def test_a_measurement_fills_a_row_without_one_and_the_others_stay(tmp_path: Path) -> None:
    held = HEADER + "GET /v1/config,0,0,\nGET /v1/me,0,0,\n"
    code, text, _ = run(tmp_path, held, line("2026-12-24T10:00:00Z", "GET", "/v1/config", "7.5"))
    assert code == 0
    assert text == HEADER + "GET /v1/config,7.5,2026-12-24T10:00:00.000Z,\nGET /v1/me,0,0,\n"


@pytest.mark.parametrize("between", ["", "\n"])
def test_a_file_with_and_without_blank_lines_holds_the_same_rows_and_keeps_its_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, between: str
) -> None:
    rows = ["GET /v1/a,0,0,\n", "GET /v1/config,1.5,2026-12-24T08:58:08.537Z,\n", "GET /v1/me,0,0,\n"]
    held = HEADER + between.join(rows)
    assert list(times.read(held)) == ["GET /v1/a", "GET /v1/config", "GET /v1/me"]
    assert times.read(held) == times.read(HEADER + "".join(rows))
    code, text, path = run(tmp_path, held, line("2026-12-24T10:00:00Z", "GET", "/v1/me", "2.0"))
    rows[2] = "GET /v1/me,2.0,2026-12-24T10:00:00.000Z,\n"
    assert (code, text) == (0, HEADER + between.join(rows))
    monkeypatch.setattr(times, "endpoints", lambda: {"GET /v1/a", "GET /v1/me", "PUT /v1/me"})
    assert times.main(["--file", str(path), "--routes"]) == 0
    assert path.read_text(encoding="utf-8") == HEADER + between.join([rows[0], rows[2], "PUT /v1/me,0,0,\n"])


@pytest.mark.parametrize("between", ["", "\n"])
def test_two_changes_of_neighbouring_rows_merge_without_a_conflict(tmp_path: Path, between: str) -> None:
    """Git joins changes of adjacent lines to one conflict; the blank line between two rows keeps them apart."""
    old, new = ("0,0,\n", "2.0,2026-12-24T10:00:00.000Z,\n")
    sides = {"ours": (new, old, old), "base": (old, old, old), "theirs": (old, new, old)}
    names = ("GET /v1/a,", "GET /v1/config,", "GET /v1/me,")
    texts = {side: HEADER + between.join(map(str.__add__, names, values)) for side, values in sides.items()}
    for side, text in texts.items():
        (tmp_path / side).write_text(text, encoding="utf-8")
    command = ["git", "merge-file", "-p", *sides]
    done = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=False)
    assert done.returncode == int(not between), done.stderr
    if between:
        assert done.stdout == HEADER + between.join(map(str.__add__, names, (new, new, old)))


def test_what_is_no_route_gets_no_row_and_is_named(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    lines = (
        line("2026-12-24T10:00:00Z", "POST", "(unmatched)", "0.8"),
        line("2026-12-24T10:00:00Z", "GET", "/v1/me", "2.0"),
    )
    code, text, _ = run(tmp_path, None, *lines)
    assert code == 0
    assert text == HEADER + "GET /v1/me,2.0,2026-12-24T10:00:00.000Z,\n"
    assert "left out, no route of the hub: POST (unmatched)" in capsys.readouterr().err


def test_an_empty_file_takes_measurements(tmp_path: Path) -> None:
    _, text, _ = run(tmp_path, "", line("2026-12-24T10:00:00Z", "GET", "/v1/me", "2.0"))
    assert text == HEADER + "GET /v1/me,2.0,2026-12-24T10:00:00.000Z,\n"


def test_a_zero_in_only_one_value_and_empty_values_are_no_row(tmp_path: Path) -> None:
    for fields in ("7.5,0", "0,2026-12-24T10:00:00.000Z", ","):
        held = HEADER + f"GET /v1/me,{fields}\n"
        code, text, _ = run(tmp_path, held, line("2026-12-24T11:00:00Z", "GET", "/v1/me", "1.0"))
        assert (code, text) == (2, held)


UNTIL = "2027-01-10T00:00:00Z"
AT = "2026-12-24T08:58:08.685Z"
NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)


def option(path: Path, *options: str) -> int:
    return int(times.main(["--file", str(path), *options], stdin=io.StringIO("never read"), now=NOW))


def test_a_row_is_ignored_and_counts_again_through_the_script(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "response-times.csv"
    held = HEADER + f"GET /v1/a,0,0,\n\nGET /v1/me,860.9,{AT},\n"
    path.write_text(held, encoding="utf-8")
    assert option(path, "--ignore", "GET /v1/me", UNTIL) == 0
    assert path.read_text(encoding="utf-8") == held.replace(f"{AT},", f"{AT},{UNTIL}")
    assert option(path, "--unignore", "GET /v1/me") == 0
    assert path.read_text(encoding="utf-8") == held
    assert capsys.readouterr().out == f"GET /v1/me: ignored until {UNTIL}\nGET /v1/me: counts again\n"


@pytest.mark.parametrize(
    ("name", "until", "why"),
    [
        ("GET /v1/me", "2027-01-23T12:00:01Z", "at most 30 days ahead, such as 2026-12-31T12:00:00Z"),
        ("GET /v1/me", "2026-12-24T12:00:00Z", "at most 30 days ahead"),
        ("GET /v1/me", "2027-01-10", "at most 30 days ahead"),
        ("GET /v1/gone", UNTIL, "no row GET /v1/gone"),
    ],
)
def test_what_cannot_be_set_changes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, until: str, why: str
) -> None:
    path = tmp_path / "response-times.csv"
    path.write_text(HEADER + "GET /v1/me,0,0,\n", encoding="utf-8")
    assert option(path, "--ignore", name, until) == 2
    assert why in capsys.readouterr().err
    with pytest.raises(SystemExit):
        option(path, "--ignore", name)
    assert path.read_text(encoding="utf-8") == HEADER + "GET /v1/me,0,0,\n"
    assert option(path, "--ignore", "GET /v1/me", "2027-01-23T12:00:00Z") == 0  # exactly 30 days


@pytest.mark.parametrize(("ms", "until"), [("500.0", ""), ("500.1", UNTIL)])
def test_a_measurement_within_its_maximum_takes_the_time_back(tmp_path: Path, ms: str, until: str) -> None:
    held = HEADER + f"GET /v1/a,0,0,{UNTIL}\nGET /v1/me,860.9,{AT},{UNTIL}\n"
    _, text, _ = run(tmp_path, held, line("2026-12-24T10:00:00Z", "GET", "/v1/me", ms))
    assert text == HEADER + f"GET /v1/a,0,0,{UNTIL}\nGET /v1/me,{ms},2026-12-24T10:00:00.000Z,{until}\n"
    _, text, _ = run(tmp_path, held, line("2026-12-24T07:00:00Z", "GET", "/v1/me", ms))  # older: not entered
    assert text == held


@pytest.mark.parametrize(("before", "until"), [("185.5", ""), ("500.0", ""), ("500.1", UNTIL), ("100.0", UNTIL)])
def test_an_overrun_the_row_has_left_hands_its_time_to_no_later_one(tmp_path: Path, before: str, until: str) -> None:
    """Over the former bound of 100 ms when its time was set, and within the maximum of the row now."""
    held = HEADER + f"GET /v1/me,{before},{AT},{UNTIL}\n"
    _, text, _ = run(tmp_path, held, line("2026-12-24T10:00:00Z", "GET", "/v1/me", "630.0"))
    assert text == HEADER + f"GET /v1/me,630.0,2026-12-24T10:00:00.000Z,{until}\n"


@pytest.mark.parametrize(
    ("maximum", "ms", "budget", "entered"),
    [
        ("500.03", "500.0", "over", "500.04"),  # 500.04 ms, which the hub writes with one decimal
        ("500.04", "500.0", "over", "500.05"),
        ("500.001", "500.0", "over", "500.01"),
        ("500", "500.0", "over", "500.01"),
        ("500.03", "500.0", "ok", "500.0"),
        ("500.03", "620.0", "over", "620.0"),
    ],
)
def test_a_request_flagged_over_a_maximum_of_any_decimals_stays_over_it_and_keeps_the_time(
    tmp_path: Path, maximum: str, ms: str, budget: str, entered: str
) -> None:
    """The hub judges the unrounded duration: its verdict holds also where the written one lies below the maximum."""
    fixed = f"{maximum},It waits."
    path = tmp_path / "response-times.csv"
    path.write_text(FULL + f"GET /v1/me,860.9,{AT},{UNTIL},{fixed}\n", encoding="utf-8")
    flagged = line("2026-12-24T10:00:00Z", "GET", "/v1/me", f"{ms} max_ms={maximum}", budget=budget)
    row = times.measurement(flagged)
    assert row is not None
    assert row.duration_ms == entered
    assert times.within(row._replace(max_ms=maximum)) == (budget == "ok")
    assert times.main(["--file", str(path)], stdin=io.StringIO(flagged)) == 0
    until = "" if budget == "ok" else UNTIL
    assert path.read_text(encoding="utf-8") == FULL + f"GET /v1/me,{entered},2026-12-24T10:00:00.000Z,{until},{fixed}\n"


@pytest.mark.parametrize(
    ("maximum", "ms", "entered"),
    [
        ("100000000.03", "100000000.0", "100000000.04"),  # 100000000.04 ms; the line names the maximum 100000000
        ("123456789.44", "123456789.4", "123456789.45"),  # 123456789.445 ms; the line names 123456789.4
        ("1000000000.4", "1000000000.4", "1000000000.41"),  # 1000000000.42 ms, written over the named 1000000000
        ("100000000000000000", "100000000000000000.0", "100000000000000016.00"),  # no step of 0.01 at that size
        ("50000000000000.003", "50000000000000.0", "50000000000000.01"),
        ("0.125", "0.1", "0.14"),
        ("0.004", "0.0", "0.01"),
    ],
)
def test_a_flagged_request_is_entered_over_the_maximum_of_its_own_row_at_every_magnitude(
    tmp_path: Path, maximum: str, ms: str, entered: str
) -> None:
    """The hub names the maximum with ten digits and the duration with one decimal: the entered duration is over the
    maximum the row itself says, so the log counts the request as over it and a row that was over it keeps its time."""
    fixed = f"{maximum},It waits."
    path = tmp_path / "response-times.csv"
    path.write_text(FULL + f"GET /v1/me,{entered},{AT},{UNTIL},{fixed}\n", encoding="utf-8")
    said = f"{ms} max_ms={float(maximum):.10g}"  # as `agent_hub.http.timing` writes both
    good = line("2026-12-24T09:59:59Z", "GET", "/v1/me", said)
    flagged = line("2026-12-24T10:00:00Z", "GET", "/v1/me", said, budget="over")
    assert float(entered) > float(maximum)
    rows, counts, skipped = times.fed([good, flagged], times.read(path.read_text(encoding="utf-8")))
    assert (rows["GET /v1/me"].duration_ms, counts["GET /v1/me"].over, skipped) == (entered, 1, 0)
    assert not times.within(rows["GET /v1/me"])
    assert times.main(["--file", str(path)], stdin=io.StringIO(good + flagged)) == 0
    assert path.read_text(encoding="utf-8") == FULL + f"GET /v1/me,{entered},2026-12-24T10:00:00.000Z,{UNTIL},{fixed}\n"
    kept = path.with_name(times.COUNTS).read_text(encoding="utf-8")
    assert kept == COUNTS + "GET /v1/me,2,1,2026-12-24T10:00:00.000Z\n"


@pytest.mark.parametrize("maximum", ["0.004", "500", "100000000.03", "35184372088832.5", "1e17", "1e300"])
def test_a_duration_over_a_maximum_reads_back_over_it_at_every_magnitude(maximum: str) -> None:
    over = times.above(float(maximum))
    assert times.duration(over) == over
    assert float(over) > float(maximum)
    assert not times.within(times.Row("GET /v1/me", over, NOW, max_ms=maximum))


def test_a_request_flagged_by_another_maximum_than_its_row_has_stays_as_its_line_says(tmp_path: Path) -> None:
    """The hub judged it by 500 ms and wrote 500.0 ms: the row allows 900 ms, which that request cannot have reached, so
    it is within the maximum of its row and takes the time back."""
    fixed = "900,It waits."
    path = tmp_path / "response-times.csv"
    path.write_text(FULL + f"GET /v1/me,960.9,{AT},{UNTIL},{fixed}\n", encoding="utf-8")
    flagged = line("2026-12-24T10:00:00Z", "GET", "/v1/me", "500.0 max_ms=500", budget="over")
    assert times.main(["--file", str(path)], stdin=io.StringIO(flagged)) == 0
    assert path.read_text(encoding="utf-8") == FULL + f"GET /v1/me,500.01,2026-12-24T10:00:00.000Z,,{fixed}\n"


REAL = "2026-12-24T08:58:05.583Z"
"""When production measured its value in the tests of `--keep-production`."""


def night(tmp_path: Path, row: str, ms: str, now: str = "2026-12-26T01:30:00Z") -> tuple[int, str]:
    """Enter `ms` of a test VM at the time `now` for an endpoint whose value in production is 737.3 ms and whose row is
    `row`."""
    path = tmp_path / "response-times.csv"
    path.write_text(HEADER + row, encoding="utf-8")
    path.with_name(times.PRODUCTION).write_text(
        f"endpoint,duration_ms,measured_at\nGET /v1/me,737.3,{REAL}\n", encoding="utf-8"
    )
    lines = line("2026-12-26T09:00:00Z", "GET", "/v1/me", ms) + line("2026-12-26T09:00:00Z", "GET", "/v1/a", "3.0")
    at = datetime.fromisoformat(now)
    code = times.main(["--file", str(path), "--keep-production"], stdin=io.StringIO(lines), now=at)
    return code, path.read_text(encoding="utf-8")


@pytest.mark.parametrize("ms", ["6.9", "628.7", "737.3"])
@pytest.mark.parametrize(
    ("row", "now"),
    [
        (f"GET /v1/me,737.3,{REAL},{UNTIL}\n", "2026-12-26T01:30:00Z"),
        (f"GET /v1/me,737.3,{REAL},2026-12-28T01:30:01Z\n", "2026-12-26T01:30:00Z"),  # more than two days are left
        (f"GET /v1/me,737.3,{REAL},\n", "2026-12-25T08:58:05Z"),  # a day old, not ignored
        (f"GET /v1/me,800.0,2026-12-26T01:00:00.000Z,{UNTIL}\n", "2026-12-26T01:30:00Z"),  # a slower one since
        ("GET /v1/me,800.0,2026-12-26T01:00:00.000Z,\n", "2026-12-26T01:30:00Z"),  # the same, not ignored
    ],
)
def test_a_faster_test_value_leaves_a_slow_one_of_production_that_holds_nothing_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], row: str, now: str, ms: str
) -> None:
    code, text = night(tmp_path, row, ms, now)
    assert code == 0
    assert text == HEADER + "GET /v1/a,3.0,2026-12-26T09:00:00.000Z,\n\n" + row
    held = row.split(",")[1]
    assert capsys.readouterr().out == f"production value kept: GET /v1/me: {held} ms, test VM {ms} ms\n"


@pytest.mark.parametrize(
    ("row", "ms", "until"),
    [
        (f"GET /v1/me,737.3,{REAL},{UNTIL}\n", "737.4", UNTIL),  # slower than production
        ("GET /v1/me,20.0,2026-12-26T01:00:00.000Z,\n", "5.0", ""),  # repaired since
        ("GET /v1/me,628.0,2026-12-26T01:00:00.000Z,\n", "5.0", ""),  # slow in a test VM after the repair
        ("GET /v1/me,0,0,\n", "5.0", ""),
    ],
)
def test_every_other_test_value_is_entered(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], row: str, ms: str, until: str
) -> None:
    code, text = night(tmp_path, row, ms)
    assert code == 0
    assert f"GET /v1/me,{ms},2026-12-26T09:00:00.000Z,{until}\n" in text
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("until", "ms", "left"),
    [
        ("", "6.9", ""),
        ("2026-12-25T00:00:00Z", "6.9", ""),  # its time is over
        ("2026-12-28T01:30:00Z", "6.9", ""),  # exactly two days are left: over before the next night is merged
        ("2026-12-28T01:30:00Z", "628.7", "2026-12-28T01:30:00Z"),  # slow as well: no script ends the ignore
    ],
)
def test_a_value_of_production_goes_before_its_row_holds_anything_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], until: str, ms: str, left: str
) -> None:
    """Nobody renews a kept row, so it would turn develop and the release red for ever once its ignore ends."""
    code, text = night(tmp_path, f"GET /v1/me,737.3,{REAL},{until}\n", ms)
    assert code == 0
    assert f"GET /v1/me,{ms},2026-12-26T09:00:00.000Z,{left}\n" in text
    assert capsys.readouterr().out == ""


def test_a_kept_value_is_renewed_by_the_next_night_before_it_is_too_old() -> None:
    """The numbers belong together: a value kept at `KEPT_HOURS` is still in time `RENEWAL_HOURS` later."""
    check = times.beside("response_times_check")
    assert times.KEPT_HOURS + times.RENEWAL_HOURS == check.MAX_AGE_HOURS


def test_a_slow_night_opens_no_way_for_a_fast_value_while_the_row_is_young(tmp_path: Path) -> None:
    path = tmp_path / "response-times.csv"
    path.write_text(HEADER + f"GET /v1/me,737.3,{REAL},{UNTIL}\n", encoding="utf-8")
    path.with_name(times.PRODUCTION).write_text(
        f"endpoint,duration_ms,measured_at\nGET /v1/me,737.3,{REAL}\n", encoding="utf-8"
    )

    def enter(at: str, ms: str, *options: str) -> str:
        lines = io.StringIO(line(at, "GET", "/v1/me", ms))
        assert times.main(["--file", str(path), *options], stdin=lines, now=datetime.fromisoformat(at)) == 0
        return path.read_text(encoding="utf-8").splitlines()[1]

    slower = enter("2026-12-25T01:00:00Z", "800.0", "--keep-production")
    assert slower == f"GET /v1/me,800.0,2026-12-25T01:00:00.000Z,{UNTIL}"
    times.ignore(path, "GET /v1/me", "")
    assert enter("2026-12-26T01:00:00Z", "5.0", "--keep-production") == "GET /v1/me,800.0,2026-12-25T01:00:00.000Z,"
    # a pull request that touches the endpoint enters its own value, and the next night renews that one
    assert enter("2026-12-26T09:00:00Z", "20.0") == "GET /v1/me,20.0,2026-12-26T09:00:00.000Z,"
    assert enter("2026-12-26T20:00:00Z", "5.0", "--keep-production") == "GET /v1/me,5.0,2026-12-26T20:00:00.000Z,"


def test_without_the_values_of_production_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "response-times.csv"
    path.write_text(HEADER, encoding="utf-8")
    lines = io.StringIO(line("2026-12-26T09:00:00Z", "GET", "/v1/me", "5.0"))
    assert times.main(["--file", str(path), "--keep-production"], stdin=lines) == 2
    assert path.read_text(encoding="utf-8") == HEADER
    assert "nothing was written" in capsys.readouterr().err


def test_the_values_of_production_are_in_form_and_over_their_maximum_or_named() -> None:
    """Read by the script itself. One within its maximum is there only for another request of its endpoint over it,
    which the notes name."""
    rows = times.read(times.FILE.with_name(times.PRODUCTION).read_text(encoding="utf-8"))
    limits = times.file_rows(times.FILE)
    notes = times.FILE.with_suffix(".md").read_text(encoding="utf-8")
    (kept,) = [line for line in notes.splitlines() if line.startswith("Six more stay although")]
    assert [name for name, row in rows.items() if row.measured_at is None] == []
    within = {name for name, row in rows.items() if times.within(times.limited(row, limits[name]))}
    assert within == {name for name in rows if f"`{name}`" in kept}


def test_the_kept_values_are_judged_again_by_the_maximum_of_their_row(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--judge`: what is within its own maximum leaves, what is over it or named stays, and no value changes."""
    path = tmp_path / "response-times.csv"
    rows = (
        *("GET /v1/a,1.0,{},,500,", "GET /v1/config,1.0,{},,900,why"),
        *("GET /v1/health,1.0,{},,50,", "GET /v1/me,1.0,{},,500,"),
    )
    path.write_text(FULL + "\n".join(f"{row.format(AT)}\n" for row in rows), encoding="utf-8")
    listed = path.read_text(encoding="utf-8")
    values = ("GET /v1/a,500.1", "GET /v1/config,700.0", "GET /v1/health,60.0", "GET /v1/me,159.9")
    held = [f"{value},{REAL}\n" for value in values]
    for name in (times.PRODUCTION, times.VOLUME_VALUES):
        path.with_name(name).write_text(VALUES + "\n".join(held), encoding="utf-8")
    counts = path.with_name(times.COUNTS)
    counts.write_text(
        f"endpoint,requests,over_100_ms,measured_at\nGET /v1/a,9,0,{AT}\n\nGET /v1/me,2590,1,{AT}\n", encoding="utf-8"
    )
    assert option(path, "--judge", "GET /v1/gone") == 2
    assert "production-values.csv has no value of GET /v1/gone" in capsys.readouterr().err
    assert option(path, "--judge", "GET /v1/me") == 0
    assert capsys.readouterr().out.splitlines() == [
        "production-values.csv: GET /v1/config: 700.0 ms is within its maximum",
        "volume-values.csv: GET /v1/config: 700.0 ms is within its maximum",
        "volume-values.csv: GET /v1/me: 159.9 ms is within its maximum",
    ]
    production = path.with_name(times.PRODUCTION).read_text(encoding="utf-8")
    assert production == VALUES + "\n".join((held[0], held[2], held[3]))
    assert path.with_name(times.VOLUME_VALUES).read_text(encoding="utf-8") == VALUES + "\n".join((held[0], held[2]))
    # a count of requests over 100 ms says nothing about the maximum; one without any stays
    assert counts.read_text(encoding="utf-8") == COUNTS + f"GET /v1/a,9,0,{AT}\n"
    assert path.read_text(encoding="utf-8") == listed


AT_VOLUME = "2026-12-27T10:00:00.000Z"
"""When the volume scenes measured their value in the tests of `volume-values.csv`."""
NIGHT = datetime(2026, 12, 28, 1, tzinfo=UTC)
"""The night after it, while such a value is less than a day old."""
VALUES = "endpoint,duration_ms,measured_at\n"


def test_a_slow_value_of_the_volume_scenes_is_kept_like_one_of_production(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The measuring run of develop measures on a small database; only a change that touches the endpoint, or a new
    measurement at volume, replaces such a row."""
    path = tmp_path / "response-times.csv"
    row = f"GET /v1/me,650.0,{AT_VOLUME},\n"
    path.write_text(HEADER + row, encoding="utf-8")
    path.with_name(times.PRODUCTION).write_text(VALUES, encoding="utf-8")
    path.with_name(times.VOLUME_VALUES).write_text(f"{VALUES}GET /v1/me,650.0,{AT_VOLUME}\n", encoding="utf-8")
    night = io.StringIO(line("2026-12-28T01:00:00Z", "GET", "/v1/me", "5.0"))
    assert times.main(["--file", str(path), "--keep-production"], stdin=night, now=NIGHT) == 0
    assert path.read_text(encoding="utf-8") == HEADER + row
    assert capsys.readouterr().out == "volume value kept: GET /v1/me: 650.0 ms, test VM 5.0 ms\n"
    second = io.StringIO(line("2026-12-29T01:00:00Z", "GET", "/v1/me", "6.0"))
    later = NIGHT + timedelta(days=1)
    assert times.main(["--file", str(path), "--keep-production"], stdin=second, now=later) == 0  # else too old for ever
    assert path.read_text(encoding="utf-8") == HEADER + "GET /v1/me,6.0,2026-12-29T01:00:00.000Z,\n"
    path.write_text(HEADER + row, encoding="utf-8")
    touched = io.StringIO(line("2026-12-28T09:00:00Z", "GET", "/v1/me", "5.0"))
    assert times.main(["--file", str(path)], stdin=touched) == 0
    assert path.read_text(encoding="utf-8") == HEADER + "GET /v1/me,5.0,2026-12-28T09:00:00.000Z,\n"


def test_a_measuring_run_of_the_volume_scenes_keeps_its_values_over_their_maximum(tmp_path: Path) -> None:
    """Its own value enters the row unless production's is slower, and only the scenes change `volume-values.csv`."""
    path = tmp_path / "response-times.csv"
    path.write_text(HEADER + f"GET /v1/a,0,0,\n\nGET /v1/me,737.3,{REAL},\n", encoding="utf-8")
    path.with_name(times.PRODUCTION).write_text(f"{VALUES}GET /v1/me,737.3,{REAL}\n", encoding="utf-8")
    young = datetime.fromisoformat(REAL)  # the value of production still stays
    volume = path.with_name(times.VOLUME_VALUES)
    volume.write_text(f"{VALUES}GET /v1/a,640.0,{AT_VOLUME}\n\nGET /v1/me,900.0,{AT_VOLUME}\n", encoding="utf-8")
    at = "2026-12-28T09:00:00Z"
    lines = [line(at, "GET", "/v1/me", "7.0"), line(at, "GET", "/v1/me", "620.0"), line(at, "GET", "/v1/a", "3.0")]
    times.update(path, lines, {"GET /v1/a", "GET /v1/me"}, keep=True, volume=True, now=young)
    assert path.read_text(encoding="utf-8") == HEADER + f"GET /v1/a,3.0,{at[:-1]}.000Z,\n\nGET /v1/me,737.3,{REAL},\n"
    assert volume.read_text(encoding="utf-8") == f"{VALUES}GET /v1/me,620.0,{at[:-1]}.000Z\n"
    times.update(path, [line(at, "GET", "/v1/me", "620.0")], {"GET /v1/me"}, keep=True, now=young)
    assert volume.read_text(encoding="utf-8") == f"{VALUES}GET /v1/me,620.0,{at[:-1]}.000Z\n"


def test_the_values_of_the_volume_scenes_change_only_in_the_order_a_row_is_replaced(tmp_path: Path) -> None:
    """An older fast measurement at volume, or a fast one of the same time, leaves a newer slow value of
    `volume-values.csv`, as the list leaves its row (`replaces`); a newer one takes it out, and a slower one of the same
    time puts it in."""
    path = tmp_path / "response-times.csv"
    at, later = AT_VOLUME, "2026-12-27T11:00:00.000Z"
    path.write_text(HEADER + f"GET /v1/me,650.0,{later},\n", encoding="utf-8")
    path.with_name(times.PRODUCTION).write_text(VALUES, encoding="utf-8")
    volume = path.with_name(times.VOLUME_VALUES)
    slow = f"{VALUES}GET /v1/me,650.0,{later}\n"
    volume.write_text(slow, encoding="utf-8")
    for older in (at, later):
        times.update(path, [line(older, "GET", "/v1/me", "5.0")], {"GET /v1/me"}, keep=True, volume=True)
        assert path.read_text(encoding="utf-8") == HEADER + f"GET /v1/me,650.0,{later},\n"
        assert volume.read_text(encoding="utf-8") == slow
    times.update(path, [line(later, "GET", "/v1/me", "700.0")], {"GET /v1/me"}, keep=True, volume=True)
    assert volume.read_text(encoding="utf-8") == f"{VALUES}GET /v1/me,700.0,{later}\n"
    newest = "2026-12-27T12:00:00.000Z"
    times.update(path, [line(newest, "GET", "/v1/me", "5.0")], {"GET /v1/me"}, keep=True, volume=True)
    assert volume.read_text(encoding="utf-8") == VALUES
    assert path.read_text(encoding="utf-8") == HEADER + f"GET /v1/me,5.0,{newest},\n"


def test_the_values_of_the_volume_scenes_are_in_form_and_over_their_maximum() -> None:
    """Read by the script itself; one within its maximum would keep nothing."""
    limits = times.file_rows(times.FILE)
    rows = {name: times.limited(row, limits[name]) for name, row in times.volume_values(times.FILE).items()}
    assert [name for name, row in rows.items() if row.measured_at is None or times.within(row)] == []


def test_a_file_from_before_the_last_column_keeps_every_other_line(tmp_path: Path) -> None:
    old = HEADER.replace(",ignored_until", "") + f"GET /v1/a,0,0\nGET /v1/me,860.9,{AT}\n"
    _, text, path = run(tmp_path, old)
    assert text == old
    assert option(path, "--ignore", "GET /v1/me", UNTIL) == 0
    ignored = old.replace(f"860.9,{AT}", f"860.9,{AT},{UNTIL}")
    assert path.read_text(encoding="utf-8") == ignored
    assert option(path, "--unignore", "GET /v1/me") == 0
    assert path.read_text(encoding="utf-8") == old
    _, text, _ = run(tmp_path, ignored, line("2026-12-24T10:00:00Z", "GET", "/v1/me", "2.0"))
    assert text == old.replace(f"860.9,{AT}", "2.0,2026-12-24T10:00:00.000Z")
    path.write_text(ignored, encoding="utf-8")
    assert option(path, "--column") == 0
    assert path.read_text(encoding="utf-8") == HEADER + f"GET /v1/a,0,0,\nGET /v1/me,860.9,{AT},{UNTIL}\n"


def test_a_row_without_the_last_column_gets_it_in_a_file_that_has_it(tmp_path: Path) -> None:
    _, text, _ = run(tmp_path, HEADER + f"GET /v1/a,0,0,{UNTIL}\nGET /v1/me,1.0,{AT}\n")
    assert text == HEADER + f"GET /v1/a,0,0,{UNTIL}\nGET /v1/me,1.0,{AT},\n"


@pytest.mark.parametrize("style", [[], ["--diff3"]])
def test_the_script_resolves_the_conflicts_of_a_change_from_before_the_last_column(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, style: list[str]
) -> None:
    """A pull request whose rows have the old form, against a base that gave every row the last column. An endpoint
    only one side has keeps its row while it is a route."""
    monkeypatch.setattr(times, "endpoints", lambda: {"GET /v1/a", "GET /v1/config", "GET /v1/me", "PUT /v1/new"})
    late, later = "2026-12-24T10:00:00.000Z", "2026-12-24T11:00:00.000Z"
    old = HEADER.replace(",ignored_until", "")
    texts = {
        "ancestor": [old + f"GET /v1/a,5.0,{AT}\n", "GET /v1/config,0,0\n", f"GET /v1/me,860.9,{AT}\n"],
        "ours": [old + f"GET /v1/a,1.0,{late}\n", f"GET /v1/config,2.0,{late}\n", f"GET /v1/me,700.0,{late}\n"],
        "base": [
            HEADER + f"GET /v1/a,3.0,{later},\n",
            f"GET /v1/config,0,0,{UNTIL}\n",
            f"GET /v1/me,860.9,{AT},{UNTIL}\n",
        ],
    }
    texts["ours"].append("PUT /v1/new,0,0\n")
    for name, parts in texts.items():
        (tmp_path / name).write_text("\n".join(parts), encoding="utf-8")
    command = ["git", "merge-file", "-p", *style, "ours", "ancestor", "base"]
    done = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=False)
    assert "<<<<<<<" in done.stdout
    path = tmp_path / "response-times.csv"
    path.write_text(done.stdout, encoding="utf-8")
    assert option(path, "--resolve") == 0
    assert path.read_text(encoding="utf-8") == HEADER + "\n".join(
        [
            f"GET /v1/a,3.0,{later},\n",
            f"GET /v1/config,2.0,{late},\n",
            f"GET /v1/me,700.0,{late},{UNTIL}\n",
            "PUT /v1/new,0,0,\n",
        ]
    )
    path.write_text(done.stdout.replace(">>>>>>>", ""), encoding="utf-8")
    assert option(path, "--resolve") == 2


def test_routes_gives_every_route_its_row_and_removes_the_rows_of_no_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "response-times.csv"
    measured = "GET /v1/me,60.9,2026-12-24T08:58:08.685Z,\n"
    path.write_text(
        HEADER
        + "POST (unmatched),0.8,2026-12-24T08:58:05.531Z,\n"
        + measured
        + "GET /v1/old,1.0,2026-12-24T08:58:08.685Z,\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(times, "endpoints", lambda: {"GET /v1/me", "PUT /v1/new", "GET /v1/new"})
    assert times.main(["--file", str(path), "--routes"], stdin=io.StringIO("never read")) == 0
    done = path.read_text(encoding="utf-8")
    assert done == HEADER + measured + "GET /v1/new,0,0,\nPUT /v1/new,0,0,\n"
    err = capsys.readouterr().err
    assert "2 rows without a measurement added, 2 rows removed" in err
    assert "removed, no route of the hub: GET /v1/old" in err
    assert times.main(["--file", str(path), "--routes"]) == 0
    assert path.read_text(encoding="utf-8") == done


def test_the_routes_are_those_of_the_inventory_as_the_hub_names_them(tmp_path: Path) -> None:
    """The hub writes a WebSocket as `GET` (`agent_hub.http.timing.method_of`)."""
    directory = tmp_path / times.ROUTES
    directory.mkdir(parents=True)
    with pytest.raises(ValueError, match="no route file"):
        REPOSITORY(tmp_path)
    head = "| Method | Path | Auth | Kind | State |\n|---|---|---|---|---|\n"
    (directory / "GET_a.md").write_text(head + "| GET | `/a` | anon | plain | not measured |\n", encoding="utf-8")
    (directory / "WEBSOCKET_ws_id.md").write_text(
        head + "| WEBSOCKET | `/ws/{id}` | device | websocket | measured |\n", encoding="utf-8"
    )
    assert REPOSITORY(tmp_path) == {"GET /a", "GET /ws/{id}"}
    (directory / "GET_b.md").write_text("no table\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"routes/GET_b\.md"):
        REPOSITORY(tmp_path)


def test_every_route_of_the_hub_has_exactly_one_row_and_no_row_is_left_over() -> None:
    """The structure alone: a row `0,0` or an old measurement never fails here. `python3 scripts/response_times.py
    --routes` repairs it. `held_in` refuses an endpoint that stands twice."""
    routes = REPOSITORY()
    assert len(routes) == len(list((ROOT / times.ROUTES).iterdir())), "two routes share a row"
    named = routes | set(times.work_of(times.FILE))  # and each piece of measured work its row
    rows = times.held_in(times.FILE)  # a route comes and goes with an entry (ADR-3245)
    assert sorted(named - rows.keys()) == [], "routes without a row"
    assert sorted(rows.keys() - named) == [], "rows without a route"


def test_every_measured_work_is_measured_by_the_test_it_names() -> None:
    """Each test `measured-work.csv` names is there and hands the figure of its work, by that name, to
    `tests/platform/hub/measured.py`; no test judges it (ADR-3753)."""
    work = times.work_of(times.FILE)
    assert work, "no measured work"
    for name, test in work.items():
        file, _, function = test.partition("::")
        source = (ROOT / file).read_text(encoding="utf-8")
        assert f"def {function.rpartition('::')[2]}(" in source, test
        assert f'"{name.partition(" ")[2]}"' in source, test
        assert "tests.platform.hub.measured import measured" in source, test


def write_work(path: Path, text: str) -> None:
    path.with_name(times.WORK_FILE).write_text(text, encoding="utf-8")


def test_the_measured_work_beside_the_list_is_read_as_it_is_written(tmp_path: Path) -> None:
    path = tmp_path / "response-times.csv"
    assert times.work_of(path) == {}
    write_work(path, "work,test\nhubfacts.due,tests/a.py::test_a\n\nreview_carry.DUE,tests/b.py::test_b[1]\n")
    assert times.work_of(path) == {
        "WORK hubfacts.due": "tests/a.py::test_a",
        "WORK review_carry.DUE": "tests/b.py::test_b[1]",
    }
    for wrong in ("", "name,test\n", "work,test\na b,tests/a.py\n", "work,test\na,\n", "work,test\na\n"):
        write_work(path, wrong)
        with pytest.raises(ValueError, match=r"measured-work\.csv"):
            times.work_of(path)
    write_work(path, "work,test\na,tests/a.py::t\na,tests/b.py::t\n")
    with pytest.raises(ValueError, match=r"line 3 of measured-work\.csv"):
        times.work_of(path)


def test_listed_names_the_routes_and_the_measured_work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(times, "endpoints", lambda root: ["GET /v1/a"])
    file = tmp_path / times.FILE.relative_to(times.ROOT)
    file.parent.mkdir(parents=True)
    assert times.listed(tmp_path) == {"GET /v1/a"}
    write_work(file, "work,test\nx,tests/x.py::test_x\n")
    assert times.listed(tmp_path) == {"GET /v1/a", "WORK x"}


def test_a_figure_of_measured_work_is_fed_into_its_row(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`tests/platform/hub/measured.py` writes the line; `--routes` gives the work its row like a route."""
    path = tmp_path / "response-times.csv"
    path.write_text(HEADER + "GET /v1/me,1.0,2026-12-24T08:00:00.000Z,\n", encoding="utf-8")
    write_work(path, "work,test\nhubfacts.due,tests/a.py::test_a\n")
    assert times.main(["--file", str(path), "--routes"]) == 0
    assert "WORK hubfacts.due,0,0,\n" in path.read_text(encoding="utf-8")
    figure = "2026-12-24T10:00:00.5Z hub.measured work=hubfacts.due ms=620.50 kind=work\n"
    other = "2026-12-24T10:00:01Z hub.measured work=unnamed ms=1.00 kind=work\n"
    broken = "2026-12-24T10:00:02Z hub.measured work=hubfacts.due ms=fast kind=work\n"
    code, text, _ = run(tmp_path, None, figure, other, broken)
    assert code == 0
    assert "WORK hubfacts.due,620.50,2026-12-24T10:00:00.500Z,\n" in text
    err = capsys.readouterr().err
    assert "1 hub.request lines skipped" in err
    assert "left out, no route of the hub: WORK unnamed" in err
    assert "over 500 ms: WORK hubfacts.due: 1 of 1 requests, the slowest 620.50 ms" in err


def test_a_figure_just_over_its_maximum_stays_over_it_in_its_line(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """`tests/platform/hub/measured.py` rounds only what it prints: the line of 500.004 ms reads over 500 ms, so its row
    is over its maximum (`scripts/response_times_check.py`)."""
    with caplog.at_level(logging.INFO, logger=timing.LOGGER):
        figure_of("hubfacts.due", 0.500004)
    assert capsys.readouterr().out == "hubfacts.due: 500.00 ms\n"
    (line,) = [record.getMessage() for record in caplog.records if "hub.measured" in record.getMessage()]
    row = times.measurement(f"2026-12-24T10:00:00Z INFO: {line}")
    assert row is not None
    assert row.endpoint == "WORK hubfacts.due"
    assert float(row.duration_ms) > times.DEFAULT_MAX_MS
    assert not times.within(row)


def test_the_file_of_the_repository_reads_back_unchanged_when_it_exists() -> None:
    """The file `docs/platform/measurements/response-times.csv` is of the script's shape: reading and writing it
    without a new line gives the same text, with one blank line between two rows."""
    if not times.FILE.exists():
        pytest.skip("the response-time file is not on this branch yet")
    text = times.FILE.read_text(encoding="utf-8")
    assert times.text_of(times.merged(times.read(text), {}), header=times.header_of(text)) == text
