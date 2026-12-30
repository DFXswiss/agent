"""The maximum response time of every endpoint: one place of the default, one row per endpoint, and the hub's table
pinned to the list (owner's rule of 2026-12-30)."""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

from agent_hub.http import maximum, maximum_table
from agent_hub.pulls import list_entries
from agent_runner.github import merge_lists

ROOT = Path(__file__).resolve().parents[2]
HEADER = "endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason\n"
AT = "2026-12-24T08:58:08.685Z"


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"maximum_{name}", ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


times = load("response_times")


def test_the_default_is_500_ms_and_every_reader_takes_it_from_one_place() -> None:
    assert list_entries.DEFAULT_MAX_MS == 500.0
    assert (maximum.DEFAULT_MS, maximum.DEFAULT_SECONDS) == (500.0, 0.5)
    assert times.DEFAULT_MAX_MS == 500.0
    copy = re.compile(r"^DEFAULT_MAX_MS\b[^=\n]*= *[0-9]", re.MULTILINE)
    source = (ROOT / "scripts" / "list_entries.py").read_text(encoding="utf-8")
    assert re.findall(r"^DEFAULT_MAX_MS = ([0-9.]+)$", source, re.MULTILINE) == ["500.0"]  # as the web gate reads it
    copies = [
        path.relative_to(ROOT).as_posix()
        for folder in ("scripts", "src")
        for path in sorted((ROOT / folder).rglob("*.py"))
        if copy.search(path.read_text(encoding="utf-8"))
    ]
    assert copies == ["scripts/list_entries.py", "src/agent_hub/pulls/list_entries.py"]  # byte for byte the same file


def test_the_two_readers_without_the_scripts_hold_the_default_of_the_list() -> None:
    """A runner reads the lists of any repository without this one's scripts, and the measuring run its own definition;
    each names the number itself and is held to the one place here."""
    assert float(merge_lists.UNSAID_MS) == list_entries.DEFAULT_MAX_MS
    definition = json.loads((ROOT / ".agent" / "measuring.json").read_text(encoding="utf-8"))
    assert definition["lists"]["response-times"]["over"] == list_entries.DEFAULT_MAX_MS


@pytest.mark.parametrize("locale", ["en", "de"])
@pytest.mark.parametrize(("area", "key"), [("merge", "tree.found.ignore_unnamed"), ("repos", "rules.intro")])
def test_the_texts_of_an_ignored_test_run_name_the_default(area: str, key: str, locale: str) -> None:
    """The hub takes a measured value as the reason of an ignored test run only above this maximum."""
    path = ROOT / "web" / "src" / "core" / "i18n" / "lazy" / f"{area}.{locale}.json"
    text = json.loads(path.read_text(encoding="utf-8"))[key]
    assert re.findall(r"[0-9.]+ ms\b", text) == [f"{list_entries.DEFAULT_MAX_MS:g} ms"]


def test_every_row_of_the_repository_has_a_maximum_and_one_above_the_default_its_reason() -> None:
    rows = times.file_rows(times.FILE)
    assert times.listed() <= rows.keys(), "an endpoint without a row in the file, where its maximum stands"
    assert {name: found for name, row in rows.items() if (found := times.maximum_problem(row))} == {}


def test_the_table_of_the_hub_is_the_one_of_the_list() -> None:
    """`python3 scripts/response_times.py --table` repairs it."""
    rows = times.file_rows(times.FILE)
    assert (ROOT / times.TABLE).read_text(encoding="utf-8") == times.table_text(rows)
    for name, row in rows.items():
        assert maximum.of_ms(name) == row.maximum, name
        assert maximum.of_seconds(name) == row.maximum / 1000, name


def test_a_statement_has_the_default_or_the_higher_maximum_of_its_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(maximum, "_SECONDS", {("GET", "/slow"): 20.5, ("GET", "/fast"): 0.05})
    assert maximum.route_seconds("GET", "/fast") == 0.05
    assert maximum.statement_seconds("GET", "/fast") == 0.5
    assert maximum.statement_seconds("GET", "/slow") == 20.5
    assert maximum.statement_seconds("", "storage.textfile") == 0.5
    assert maximum.route_seconds("GET", "/v1/unknown") == 0.5
    assert ("POST", "/v1/me/host/poll") in maximum_table.MAXIMA


def write(path: Path, *rows: str) -> None:
    path.write_text(HEADER + "\n".join(f"{row}\n" for row in rows), encoding="utf-8")


def test_a_maximum_above_the_default_needs_a_reason_and_one_below_none(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "response-times.csv"
    write(path, f"GET /v1/me,9.0,{AT},,500,")

    def give(*values: str) -> int:
        return int(times.main(["--file", str(path), "--maximum", "GET /v1/me", *values]))

    before = path.read_text(encoding="utf-8")
    for wrong in (("900",), ("900", " "), ("0", "why"), ("-1", "why"), ("fast", "why"), ("inf", "why")):
        assert give(*wrong) == 2, wrong
        assert path.read_text(encoding="utf-8") == before
    assert "over 500 ms without reason" in capsys.readouterr().err
    assert give("900", "It waits, by its nature.") == 0
    assert path.read_text(encoding="utf-8") == HEADER + f'GET /v1/me,9.0,{AT},,900,"It waits, by its nature."\n'
    assert give("50") == 0
    assert path.read_text(encoding="utf-8") == HEADER + f"GET /v1/me,9.0,{AT},,50,\n"


@pytest.mark.parametrize("folder", [False, True])
def test_a_measurement_is_judged_by_its_own_row_and_never_changes_the_maximum(tmp_path: Path, folder: bool) -> None:
    path = tmp_path / "response-times.csv"
    until = "2027-01-10T00:00:00Z"
    write(path, f"GET /v1/a,999.0,{AT},{until},500,", f"GET /v1/b,999.0,{AT},{until},900,why")
    if folder:
        (tmp_path / "response-times").mkdir()
    line = "2026-12-24T10:00:00Z hub.request method=GET route=/v1/{} kind=plain status=200 ms=700.0 max_ms={} budget={}"
    said = [line.format("a", 500, "over"), line.format("b", 900, "ok")]
    *_, over = times.update(path, said, {"GET /v1/a", "GET /v1/b"})
    assert over == ["500 ms: GET /v1/a: 1 of 1 requests, the slowest 700.0 ms"]
    text = times.list_text(path)
    rows = list(csv.reader(io.StringIO(text)))
    found = {row[0]: row[1:] for row in rows[1:] if row}
    assert found == {
        "GET /v1/a": ["700.0", "2026-12-24T10:00:00.000Z", until, "500", ""],
        "GET /v1/b": ["700.0", "2026-12-24T10:00:00.000Z", "", "900", "why"],
    }
    held = times.held_in(path)
    assert (times.within(held["GET /v1/a"]), times.within(held["GET /v1/b"])) == (False, True)
    if folder:
        entry = "".join(file.read_text(encoding="utf-8") for file in (tmp_path / "response-times").glob("*.csv"))
        assert "why" not in entry


def test_a_flagged_request_with_the_duration_of_its_maximum_is_over_it() -> None:
    line = "2026-12-24T10:00:00Z hub.request method=GET route=/a kind=plain status=200 ms={} max_ms=500 budget={}"
    for ms, flag, want in (("500.0", "over", "500.01"), ("500.0", "ok", "500.0"), ("500.1", "over", "500.1")):
        row = times.measurement(line.format(ms, flag))
        assert row.duration_ms == want
        assert times.within(row) is (flag == "ok")


def test_a_new_route_gets_its_row_with_the_default_in_the_file(tmp_path: Path) -> None:
    path = tmp_path / "response-times.csv"
    write(path, f"GET /v1/a,9.0,{AT},,900,why")
    (tmp_path / "response-times").mkdir()
    assert times.complete(path, {"GET /v1/a", "GET /v1/b"}) == (["GET /v1/b"], [])
    assert path.read_text(encoding="utf-8") == HEADER + f"GET /v1/a,9.0,{AT},,900,why\n\nGET /v1/b,0,0,,500,\n"


def test_a_merge_keeps_the_maximum_of_the_side_that_changed_it() -> None:
    row = times.Row
    old, high = row("GET /a", max_ms="500"), row("GET /a", max_ms="900", max_reason="why")
    low, bare = row("GET /a", max_ms="50"), row("GET /a")
    for mine, base, want in (
        *((high, old, high), (old, high, high), (high, low, low), (low, high, low)),
        *((bare, high, high), (high, bare, high)),
    ):
        assert times.kept_maximum(mine, old, base) == want
