"""`scripts/response_times_check.py` passes only when every route of the hub has a measurement at most 72 hours old,
refuses a row without a maximum and one above the default without its reason, names every measurement over the maximum
of its own row without judging it, and measures nothing."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "response_times_check.py"
NOW = datetime(2026, 12, 27, 12, tzinfo=UTC)
HEADER = "endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason"
A, B, WS = "GET /a", "PUT /b/{id}", "GET /ws"
FRESH = "2026-12-27T11:00:00.000Z"
LIMIT = "2026-12-24T12:00:00.000Z"
"""Exactly 72 hours before `NOW`."""
ROWS = (f"{A},3.0,{FRESH}", f"{B},100.0,{LIMIT}", f"{WS},5.0,{FRESH}")


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("response_times_check_under_test", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A checkout with three routes, one of them a WebSocket."""
    routes = tmp_path / check.times.ROUTES
    routes.mkdir(parents=True)
    listed = (("GET", "/a", "GET_a"), ("PUT", "/b/{id}", "PUT_b_id"), ("WEBSOCKET", "/ws", "WEBSOCKET_ws"))
    for method, path, name in listed:
        row = f"| {method} | `{path}` | anon | plain | not measured |"
        (routes / f"{name}.md").write_text(
            f"| Method | Path | Auth | Kind | State |\n|---|---|---|---|---|\n{row}\n", encoding="utf-8"
        )
    return tmp_path


def whole(line: str) -> str:
    """A line of three or four fields with the default as its maximum; every other line as it is."""
    return line + {2: ",,500,", 3: ",500,"}.get(line.count(","), "")


def judged(root: Path, *rows: str, header: str = HEADER) -> int:
    """The exit code over these rows; under `HEADER` a row that names no maximum gets the default."""
    path = root / "docs/platform/measurements/response-times.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = "\n".join(rows).split("\n")
    given = [whole(line) for line in lines] if header == HEADER else lines
    path.write_text("\n".join((header, *given)) + "\n", encoding="utf-8")
    return int(check.main(["--root", str(root), "--json", str(root / "out.json")], NOW))


def out(root: Path) -> dict[str, object]:
    found: dict[str, object] = json.loads((root / "out.json").read_text(encoding="utf-8"))
    return found


def test_it_passes_with_every_route_measured(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A measurement of exactly 72 hours still counts: there is no margin."""
    assert judged(root, *ROWS) == 0
    printed = capsys.readouterr().out
    first = printed.splitlines()[0]
    assert first == "All 3 routes measured within 72 h, 0 ignored; 0 over maximum"
    assert "valid until" not in printed
    assert out(root) == {
        "schema": "response-times-check/v1",
        "verdict": "passed",
        "message": first,
        "now": "2026-12-27T12:00:00.000Z",
        "max_age_hours": 72,
        "routes": 3,
        "oldest": LIMIT,
        "reasons": {},
        "over_budget": {},
        "logs_over_budget": {},
        "production_over_budget": {},
        "volume_over_budget": {},
        "rows_without_route": [],
        "ignored": {},
    }


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        (None, "no_row"),
        (f"{B},0,0", "not_measured"),
        (f"{B},3.0,2026-12-24T11:59:59.999Z", "too_old"),
        (f"{B},3.0,2026-12-27T12:00:00.001Z", "future"),
        (f"{B},,", "unreadable"),
        (f"{B},3.0,0", "unreadable"),
        (f"{B},0,{FRESH}", "unreadable"),
        (f"{B},fast,{FRESH}", "unreadable"),
        (f"{B},3.0,yesterday", "unreadable"),
        (f"{B},3.0,0001-01-01T00:00:00+01:00", "unreadable"),
        (f"{B},3.0,{FRESH},,500,,more", "unreadable"),
        (f"{B},3.0,{FRESH}\n{B},3.0,{FRESH}", "unreadable"),
    ],
)
def test_each_reason_does_not_pass_and_names_the_route(
    root: Path, capsys: pytest.CaptureFixture[str], row: str | None, reason: str
) -> None:
    assert judged(root, ROWS[0], *([row] if row else []), ROWS[2]) == 1
    found = out(root)
    assert found["reasons"] == {reason: [B]}
    printed = capsys.readouterr().out
    assert printed.startswith(f"Response times: 0 over maximum; 0 ignored, 1 {check.REASONS[reason][0]}; oldest ")
    assert f"## 1 {check.REASONS[reason][0]}\n\nWhat to do: {check.REASONS[reason][1]}.\n\n- `{B}`\n" in printed


def test_a_file_without_a_measurement_has_no_oldest_one(root: Path) -> None:
    assert judged(root, f"{A},0,0", f"{B},0,0", f"{WS},0,0") == 1
    assert out(root)["message"] == "Response times: 0 over maximum; 0 ignored, 3 not measured; no measurement"


def test_a_duration_over_the_maximum_of_its_row_is_named_and_does_not_decide(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Each row is judged by its own maximum: the same 600 ms are over the default and within a higher one."""
    slow = f"600.0,{FRESH}"
    assert judged(root, f"{A},{slow},,500,", f"{B},{slow},,900,why", f"{WS},50.1,{FRESH},,50,") == 0
    said = {A: "600.0 ms, maximum 500 ms", WS: "50.1 ms, maximum 50 ms"}
    assert out(root)["over_budget"] == said
    printed = capsys.readouterr().out
    assert printed.splitlines()[0].endswith("; 2 over maximum")
    named = "".join(f"- `{name}`: {words}\n" for name, words in said.items())
    assert f"## 2 over their maximum\n\nThey do not decide this check.\n\n{named}" in printed


@pytest.mark.parametrize(
    ("maximum", "reason"),
    [
        *((",", "no_maximum"), ("0,", "no_maximum"), ("fast,why", "no_maximum"), ("-5,why", "no_maximum")),
        *(("500.1,", "no_reason"), ("900, ", "no_reason")),
    ],
)
@pytest.mark.parametrize("until", ["", "2027-01-10T00:00:00Z"])
def test_a_row_without_a_maximum_or_without_the_reason_it_needs_does_not_pass(
    root: Path, maximum: str, reason: str, until: str
) -> None:
    """Ignored or not: `ignored_until` is about the measurement."""
    assert judged(root, ROWS[0], f"{B},3.0,{FRESH},{until},{maximum}", ROWS[2]) == 1
    assert out(root)["reasons"] == {reason: [B]}


@pytest.mark.parametrize("maximum", ["500,", "50,", "500.1,why", "20500,why"])
def test_a_maximum_up_to_the_default_or_with_its_reason_passes(root: Path, maximum: str) -> None:
    assert judged(root, ROWS[0], f"{B},3.0,{FRESH},,{maximum}", ROWS[2]) == 0


def test_a_duration_over_the_bound_is_named_beside_a_reason_as_well(root: Path) -> None:
    assert judged(root, f"{A},900.0,2026-12-01T00:00:00.000Z", *ROWS[1:]) == 1
    assert out(root)["reasons"] == {"too_old": [A]}
    assert out(root)["over_budget"] == {A: "900.0 ms, maximum 500 ms"}


def test_the_requests_over_the_maximum_of_a_fed_log_are_named_and_do_not_decide(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Also of an endpoint whose row is within its maximum since."""
    judged(root, *ROWS)
    capsys.readouterr()
    counts = root / "docs/platform/measurements/request-counts.csv"
    head = "endpoint,requests,over_max,measured_at\n"
    counts.write_text(f"{head}{A},2223,859,{LIMIT}\n\n{B},9,0,{LIMIT}\n\nGET /gone,2,2,{LIMIT}\n", encoding="utf-8")
    assert judged(root, *ROWS) == 0
    assert out(root)["logs_over_budget"] == {A: {"requests": 2223, "over": 859, "measured_at": LIMIT}}
    named = f"- `{A}`: 859 of 2223 requests, the newest of {LIMIT}\n"
    assert (
        "## 1 with requests over their maximum in their last fed log of more than one request\n\n"
        f"They do not decide this check.\n\n{named}" in capsys.readouterr().out
    )
    counts.write_text(head + "broken\n", encoding="utf-8")
    assert judged(root, *ROWS) == 2


@pytest.mark.parametrize(
    ("name", "key", "where"),
    [
        (check.times.PRODUCTION, "production_over_budget", "in production"),
        (check.times.VOLUME_VALUES, "volume_over_budget", "in the volume scenes"),
    ],
)
def test_a_slow_value_of_production_or_of_the_scenes_is_named_whatever_a_test_vm_measured_since(
    root: Path, capsys: pytest.CaptureFixture[str], name: str, key: str, where: str
) -> None:
    """The measuring run replaces its row in the end (`scripts/response_times.py`, `lasts`), and nothing hides it: no
    fast value and no slow one that is far below it."""
    judged(root, *ROWS)
    capsys.readouterr()
    values = root / "docs/platform/measurements" / name
    head = "endpoint,duration_ms,measured_at\n"
    slow = "\n\n".join(f"{endpoint},882.6,{LIMIT}" for endpoint in (A, B, "GET /gone"))
    values.write_text(f"{head}{slow}\n", encoding="utf-8")
    assert judged(root, ROWS[0], f"{B},505.0,{LIMIT}", ROWS[2]) == 0
    found = {"duration_ms": "882.6", "measured_at": LIMIT}
    other = ({"production_over_budget", "volume_over_budget"} - {key}).pop()
    assert (out(root)[key], out(root)[other]) == ({A: found, B: found}, {})
    assert out(root)["over_budget"] == {B: "505.0 ms, maximum 500 ms"}
    assert (
        f"## 2 over their maximum {where}, whatever the row holds\n\nThey do not decide this check.\n\n"
        f"- `{A}`: 882.6 ms {where}, measured {LIMIT}\n- `{B}`: 882.6 ms {where}, measured {LIMIT}\n"
        in capsys.readouterr().out
    )
    short = {"in production": "in production", "in the volume scenes": "at volume"}[where]
    assert str(out(root)["message"]).endswith(f"; 1 over maximum, 2 {short}")
    judged(root, ROWS[0], f"{B},0,0", ROWS[2])  # also while the check does not pass
    assert str(out(root)["message"]).startswith(f"Response times: 0 over maximum, 2 {short}; 0 ignored, 1 ")
    values.write_text(head + "broken\n", encoding="utf-8")
    assert judged(root, *ROWS) == 2


def test_an_overrun_of_the_scenes_alone_is_named_after_a_faster_measurement_replaced_its_row(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The way of the nightly measuring run: the kept row is over its time, so the small database's value enters it."""
    judged(root, f"{A},650.0,{LIMIT}", *ROWS[1:])
    path = root / "docs/platform/measurements/response-times.csv"
    head = "endpoint,duration_ms,measured_at\n"
    path.with_name(check.times.PRODUCTION).write_text(head, encoding="utf-8")
    path.with_name(check.times.VOLUME_VALUES).write_text(f"{head}{A},650.0,{LIMIT}\n", encoding="utf-8")
    line = f"{FRESH} INFO:     hub.request method=GET route=/a kind=plain status=200 ms=4.0 max_ms=500 budget=ok"
    check.times.update(path, [line], [A], keep=True, now=NOW)
    capsys.readouterr()
    assert check.main(["--root", str(root), "--json", str(root / "out.json")], NOW) == 0
    assert out(root)["over_budget"] == {}
    assert out(root)["volume_over_budget"] == {A: {"duration_ms": "650.0", "measured_at": LIMIT}}
    printed = capsys.readouterr().out
    assert printed.splitlines()[0].endswith("; 0 over maximum, 1 at volume")
    assert f"- `{A}`: 650.0 ms in the volume scenes, measured {LIMIT}\n" in printed


IN_30_DAYS = "2027-01-26T12:00:00Z"
"""Exactly 30 days after `NOW`."""


@pytest.mark.parametrize(
    ("row", "result"),
    [
        ("0,0", "not measured"),
        ("3.0,2026-12-01T00:00:00.000Z", "too old"),
        (f"900.0,{FRESH}", "900.0 ms"),
        (f"3.0,{FRESH}", "3.0 ms"),
    ],
)
def test_an_ignored_row_holds_nothing_back_and_is_named(
    root: Path, capsys: pytest.CaptureFixture[str], row: str, result: str
) -> None:
    assert judged(root, ROWS[0], f"{B},{row},{IN_30_DAYS}", ROWS[2]) == 0
    found = out(root)
    assert str(found["message"]).startswith("2 of 3 routes measured within 72 h, 1 ignored; ")
    assert found["ignored"] == {B: {"result": result, "until": IN_30_DAYS}}
    assert f"\n## 1 ignored\n\n- `{B}`: {result}, ignored until {IN_30_DAYS}\n" in capsys.readouterr().out


def test_a_time_a_second_ahead_still_counts_and_every_row_may_be_ignored(root: Path) -> None:
    assert judged(root, ROWS[0], f"{B},0,0,2026-12-27T12:00:01Z", ROWS[2]) == 0
    assert out(root)["ignored"] == {B: {"result": "not measured", "until": "2026-12-27T12:00:01Z"}}
    assert judged(root, *(f"{name},0,0,{IN_30_DAYS}" for name in (A, B, WS))) == 0
    assert str(out(root)["message"]).startswith("0 of 3 routes measured within 72 h, 3 ignored; ")


@pytest.mark.parametrize("until", ["", "2026-12-27T12:00:00Z", "2026-12-01T00:00:00Z"])
def test_a_row_counts_again_once_its_time_has_come(root: Path, until: str) -> None:
    assert judged(root, ROWS[0], f"{B},0,0,{until}", ROWS[2]) == 1
    assert out(root)["reasons"] == {"not_measured": [B]}
    assert judged(root, ROWS[0], f"{B},3.0,{FRESH},{until}", ROWS[2]) == 0
    assert out(root)["ignored"] == {}


@pytest.mark.parametrize(
    ("until", "reason", "words"),
    [
        ("2027-01-26T12:00:01Z", "ignored_too_far", "ignored for over 30 days"),
        ("2027-01-10", "ignored_unreadable", "with an unreadable ignored_until"),
        ("soon", "ignored_unreadable", "with an unreadable ignored_until"),
    ],
)
def test_a_time_too_far_ahead_or_unreadable_is_red_also_for_a_fresh_row(
    root: Path, until: str, reason: str, words: str
) -> None:
    assert judged(root, ROWS[0], f"{B},3.0,{FRESH},{until}", ROWS[2]) == 1
    assert out(root)["reasons"] == {reason: [B]}
    assert str(out(root)["message"]).startswith(f"Response times: 0 over maximum; 0 ignored, 1 {words}; ")
    assert judged(root, ROWS[0], f"{B},0,0,{until}", ROWS[2]) == 1
    assert out(root)["reasons"] == {"not_measured": [B], reason: [B]}


def test_a_file_from_before_the_maxima_is_read_and_does_not_pass(root: Path) -> None:
    """No row of it has a maximum, and nothing else is wrong with it."""
    for header, end in ((check.times.OLDER[0], ","), (check.times.OLDER[1], "")):
        assert judged(root, *(f"{row}{end}" for row in ROWS), header=",".join(header)) == 1
        assert out(root)["reasons"] == {"no_maximum": [A, B, WS]}


def test_a_row_without_a_route_is_named_and_decides_by_its_maximum_alone(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert judged(root, "POST (unmatched),900.0,2026-01-01T00:00:00.000Z", *ROWS) == 0
    assert out(root)["rows_without_route"] == ["POST (unmatched)"]
    printed = capsys.readouterr().out
    words = "No measurement is due for them: only their maximum decides this check."
    assert f"## 1 rows without a route\n\n{words}\n\n- `POST (unmatched)`" in printed
    assert printed.count("They do not decide this check.") == 1  # the rows over their maximum alone
    needed = (
        "each of the 3 routes of the hub needs a measurement that is at most 72 hours old.\n"
        "Every row of the list, with or without a route, needs a maximum, and one over 500 ms its reason.\n"
    )
    assert needed in printed


@pytest.mark.parametrize(
    ("lines", "reasons"),
    [
        (("{0},0,0,,900",), ["no_reason"]),  # five fields: no row, and 900 without a reason
        (("{0},0,0,,x",), ["no_maximum"]),
        (("{0},0",), ["no_maximum"]),  # too short to say one
        (("{0},fast,yesterday,,900,",), ["no_reason"]),
        (("{0},3.0,{1},,500,,more",), []),
        (("{0},3.0,{1},,900,why,more",), []),
        (("{0},0,0,,500,", "{0},0,0,,900,"), ["no_reason"]),  # it stands twice
        (("{0},0,0,,x,why", "{0},0,0,,500,"), ["no_maximum"]),
        (("{0},0,0,,900,", "{0},0,0,,,"), ["no_maximum", "no_reason"]),
        (("{0},0,0,,500,", "{0},0,0,,900,why"), []),
    ],
)
def test_a_line_that_is_no_row_of_its_own_is_held_to_its_maximum_all_the_same(
    root: Path, lines: tuple[str, ...], reasons: list[str]
) -> None:
    """Whatever else is wrong with a line, a row of another form or an endpoint that stands twice, the fields that say
    its maximum are judged: without a route, where nothing else decides, and as the row of a route beside its form."""
    other = "POST /gone"
    path = root / "docs/platform/measurements/response-times.csv"
    given = [line.format(other, FRESH) for line in lines]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join((HEADER, *given, *(whole(row) for row in ROWS))) + "\n", encoding="utf-8")
    assert check.main(["--root", str(root), "--json", str(root / "out.json")], NOW) == bool(reasons)
    assert out(root)["reasons"] == {reason: [other] for reason in reasons}
    assert out(root)["rows_without_route"] == [other]
    route = [line.format(B, FRESH) for line in lines]
    path.write_text("\n".join((HEADER, whole(ROWS[0]), *route, whole(ROWS[2]))) + "\n", encoding="utf-8")
    assert check.main(["--root", str(root), "--json", str(root / "out.json")], NOW) == 1
    assert out(root)["reasons"] == {"unreadable": [B]} | {reason: [B] for reason in reasons}


@pytest.mark.parametrize(("maximum", "reason"), [(",", "no_maximum"), ("x,why", "no_maximum"), ("900,", "no_reason")])
@pytest.mark.parametrize("measured", [f"3.0,{FRESH}", "0,0"])
def test_a_row_without_a_route_is_held_to_its_maximum_like_every_other_row(
    root: Path, capsys: pytest.CaptureFixture[str], maximum: str, reason: str, measured: str
) -> None:
    """No measurement is due for it, but the maximum of every row of the file is judged."""
    other = "POST (unmatched)"
    assert judged(root, f"{other},{measured},,{maximum}", *ROWS) == 1
    assert out(root)["reasons"] == {reason: [other]}
    assert out(root)["rows_without_route"] == [other]
    assert f"## 1 {check.REASONS[reason][0]}\n\nWhat to do: {check.REASONS[reason][1]}.\n\n- `{other}`\n" in (
        capsys.readouterr().out
    )
    # after the routes of the same reason, and not at all with a maximum that passes
    assert judged(root, ROWS[0], f"{B},3.0,{FRESH},,{maximum}", ROWS[2], f"{other},{measured},,{maximum}") == 1
    assert out(root)["reasons"] == {reason: [B, other]}
    assert judged(root, f"{other},{measured},,900,why", *ROWS) == 0
    assert out(root)["reasons"] == {}


def test_a_row_of_measured_work_is_judged_like_a_route(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`measured-work.csv` beside the file names work that is no route; its row is due like a route's, also in a
    commit, whose files hold the work file as well."""
    work = root / "docs/platform/measurements" / check.times.WORK_FILE
    work.parent.mkdir(parents=True)
    work.write_text("work,test\nhubfacts.due,tests/platform/hub/test_x.py::test_y\n", encoding="utf-8")
    assert judged(root, *ROWS) == 1
    assert out(root)["reasons"] == {"no_row": ["WORK hubfacts.due"]}
    assert judged(root, *ROWS, f"WORK hubfacts.due,520.0,{FRESH}") == 0
    assert (out(root)["routes"], out(root)["over_budget"]) == (4, {"WORK hubfacts.due": "520.0 ms, maximum 500 ms"})
    capsys.readouterr()
    work.write_text("work,test\nhubfacts.due\n", encoding="utf-8")
    assert judged(root, *ROWS) == 2
    assert f"no row of its own of {','.join(check.times.WORK_HEADER)}" in capsys.readouterr().out


def test_blank_lines_between_the_rows_change_no_verdict(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert judged(root, *ROWS) == 0
    dense, text = out(root), capsys.readouterr().out
    assert judged(root, "\n\n".join(ROWS)) == 0
    assert (out(root), capsys.readouterr().out) == (dense, text)


def test_what_cannot_be_read_is_not_judged(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert judged(root, *ROWS, header="endpoint,ms,at") == 2
    assert out(root)["verdict"] == "error"
    assert judged(root, *ROWS, f'"{A}') == 2
    (root / check.times.ROUTES / "GET_c.md").write_text("no table\n", encoding="utf-8")
    assert judged(root, *ROWS) == 2
    (root / "docs/platform/measurements/response-times.csv").unlink()
    assert check.main(["--root", str(root)], NOW) == 2
    assert capsys.readouterr().out.splitlines()[-1].startswith("Not judged: ")
    assert not (root / "docs/platform/measurements/response-times.csv").exists()


def test_it_writes_no_file_without_the_option(root: Path) -> None:
    judged(root, *ROWS)
    (root / "out.json").unlink()
    assert check.main(["--root", str(root)], NOW) == 0
    assert not (root / "out.json").exists()


def test_the_message_fits_a_commit_status_with_every_reason() -> None:
    names = [f"GET /{number}" for number in range(999)]
    verdict = check.Verdict(NOW, 999, dict.fromkeys(check.REASONS, names), NOW, dict.fromkeys(names, "101.0"), [], {})
    assert len(check.message(verdict)) <= check.MESSAGE
    many = check.Verdict(NOW, 9999, dict.fromkeys(check.REASONS, names * 2), NOW, dict.fromkeys(names, "101.0"), [], {})
    assert len(check.message(many)) == check.MESSAGE


def test_no_reason_and_no_words_before_the_line_cut_off_the_overruns() -> None:
    """A commit status ends after `MESSAGE` characters, and `scripts/list_checks.py` puts words before the line."""
    names = [f"GET /{number}" for number in range(9999)]
    over = dict.fromkeys(names, "101.0")
    counts = "9999 over maximum, 9999 in production, 9999 at volume"
    words = "Not of this change. "
    held = check.Verdict(NOW, 9999, dict.fromkeys(check.REASONS, names), NOW, over, [], {}, {}, over, over)
    until = dict.fromkeys(names, ("too old", NOW))
    passed = check.Verdict(NOW, 9999, {}, NOW, over, [], until, {}, over, over)
    for verdict in (held, passed):
        assert counts in (words + check.message(verdict))[: check.MESSAGE]


def test_a_verdict_that_cannot_be_written_is_not_judged(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    judged(root, *ROWS)
    capsys.readouterr()
    assert check.main(["--root", str(root), "--json", str(root / "gone" / "out.json")], NOW) == 2
    assert capsys.readouterr().out.startswith("Not judged: ")


def test_it_judges_a_commit_and_runs_nothing_of_it(
    root: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    judged(root, *ROWS, f"WORK x,3.0,{FRESH}")
    (root / "out.json").unlink()
    counts = root / "docs/platform/measurements/request-counts.csv"
    counts.write_text(f"endpoint,requests,over_max,measured_at\n{A},3,1,{LIMIT}\n", encoding="utf-8")
    counts.with_name(check.times.WORK_FILE).write_text("work,test\nx,tests/x.py::test_x\n", encoding="utf-8")
    slow = f"endpoint,duration_ms,measured_at\n{A},150.0,{LIMIT}\n"
    for name in (check.times.PRODUCTION, check.times.VOLUME_VALUES):
        counts.with_name(name).write_text(slow, encoding="utf-8")
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    for args in (("init", "-q"), ("add", "."), ("commit", "-q", "-m", "one")):
        subprocess.run(["git", "-C", str(root), *identity, *args], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "config", "uploadpack.allowFilter", "true"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "uploadpack.allowAnySHA1InWant", "true"], check=True)
    head = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    judged(root, f"{A},0,0")  # the checkout moved on; the commit counts
    capsys.readouterr()
    answer = tmp_path_factory.mktemp("answer") / "out.json"
    options = ["--url", root.as_uri(), "--json", str(answer)]
    assert check.main(["--commit", head, *options], NOW) == 0
    assert json.loads(answer.read_text("utf-8"))["routes"] == 4  # the work file came with the commit
    assert list(json.loads(answer.read_text("utf-8"))["logs_over_budget"]) == [A]
    assert list(json.loads(answer.read_text("utf-8"))["production_over_budget"]) == [A]
    assert list(json.loads(answer.read_text("utf-8"))["volume_over_budget"]) == [A]
    # an entry beside the file counts as well (ADR-3245), here one that takes the measurement away
    folder = check.times.entries.folder(root / check.times.FILE.relative_to(check.times.ROOT))
    folder.mkdir()
    (folder / "20261224T110000Z-0011aabb.csv").write_text(f"0011aabb,{NOW.isoformat()},0,gone,{A}\n", "utf-8")
    for args in (("add", "."), ("commit", "-q", "-m", "an entry")):
        subprocess.run(["git", "-C", str(root), *identity, *args], check=True)
    newest = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True)
    assert check.main(["--commit", newest.stdout.strip(), *options], NOW) == 1
    assert check.main(["--commit", "f" * 40, *options], NOW) == 2
    assert json.loads(answer.read_text("utf-8"))["verdict"] == "error"
    assert "Not judged: commit ffffffff could not be fetched" in capsys.readouterr().out
    assert check.main(["--commit", "develop", *options], NOW) == 2


def test_it_judges_the_repository_alone_without_the_project() -> None:
    """`python3 -I` from another directory: the file and the routes of the repository are readable, whatever their
    age; a file that is not complete never fails this test."""
    done = subprocess.run([sys.executable, "-I", str(SCRIPT)], cwd="/", capture_output=True, text=True, check=False)
    assert done.returncode in (0, 1), done.stdout + done.stderr
    assert "unreadable" not in done.stdout.splitlines()[0]
