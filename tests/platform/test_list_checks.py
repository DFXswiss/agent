"""`scripts/list_checks.py`: the two list checks of the release gate on a pull request and on develop (ADR-2559,
amendment of 2026-12-27), the check `heavy test rows` of a pull request (ADR-3478), and the two steps of
platform-pr-check: the one of its part `platform` that runs it, without a token that writes, and the one of its job
`check` that posts the commit statuses."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from agent_hub.merging import mergecheck
from tests.platform import dispatch_status
from tests.platform.test_heavy_results_check import FRESH, GROUP, NOW, ONE, RESULTS, RUN, UNITS, Repository

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "platform-pr-check.yml"
TIMES = "docs/platform/measurements/response-times.csv"
ROUTES = "docs/platform/hub-call-inventory/routes"
ENTRIES_OF_RUNS = RESULTS.removesuffix(".csv")
TASK = "01a2b852-4481-792b-b74a-ad21e12f5c24"
A, B = "GET /a", "GET /b"
OLD = f"2026-12-20T12:00:00Z,{RUN}"
RED = f"{FRESH},1.000,4,fail"
MEASURED = "2026-12-24T11:00:00.000Z"
AGED = "2026-12-20T11:00:00.000Z"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("list_checks_under_test", ROOT / "scripts" / "list_checks.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lists = load()


def route(repository: Repository, name: str) -> None:
    row = f"| GET | `/{name}` | anon | plain | not measured |"
    text = f"| Method | Path | Auth | Kind | State |\n|---|---|---|---|---|\n{row}\n"
    repository.write(f"{ROUTES}/GET_{name}.md", text)


def measured(repository: Repository, **rows: str) -> None:
    lines = [f"GET /{name},3.0,{at},,500," for name, at in rows.items()]
    header = "endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason"
    repository.write(TIMES, "\n".join([header, *lines]) + "\n")


@pytest.fixture
def repository(tmp_path: Path) -> Repository:
    """Both lists are green, with a run and an endpoint each that a test changes; `base` is the state of develop."""
    made = Repository(tmp_path / "repository", tmp_path)
    route(made, "a")
    route(made, "b")
    measured(made, a=MEASURED, b=MEASURED)
    return made


def develop(repository: Repository) -> None:
    repository.commit()
    repository.git("branch", "--force", "base")


def judged(repository: Repository, hold: str, code: int, *more: str) -> tuple[dict[str, Any], dict[str, Any]]:
    repository.save()
    out = repository.out / "lists.json"
    assert lists.main(["--hold", hold, *more, "--base", "base", "--json", str(out)], repository.root, NOW) == code
    heavy, times = json.loads(out.read_text(encoding="utf-8"))
    assert (heavy["context"], times["context"]) == dispatch_status.LISTS_CONTEXTS
    return heavy, times


@pytest.mark.parametrize("hold", ["all", "own"])
def test_green_lists_say_what_the_release_gate_says(repository: Repository, hold: str) -> None:
    develop(repository)
    heavy, times = judged(repository, hold, 0)
    assert (heavy["state"], heavy["level"]) == (times["state"], times["level"]) == ("success", "notice")
    assert heavy["description"] == "All 5 heavy test runs passed within 72 h, 0 ignored"
    assert times["description"] == "All 2 routes measured within 72 h, 0 ignored; 0 over maximum"


@pytest.mark.parametrize(("run", "words"), [(OLD, "1 too old"), (RED, "1 failed"), ("0,0,,", "1 never ran")])
def test_a_row_of_develop_holds_develop_and_shows_on_a_pull_request(
    repository: Repository, capsys: pytest.CaptureFixture[str], run: str, words: str
) -> None:
    repository.rows[ONE] = run
    develop(repository)
    message = f"Heavy test runs: 0 ignored, {words}: {ONE}"
    heavy, times = judged(repository, "all", 1)
    assert (heavy["state"], heavy["level"], heavy["description"]) == ("failure", "error", message)
    assert times["state"] == "success"
    repository.write("src/change.py", "pass\n")
    heavy, _times = judged(repository, "own", 0)
    assert (heavy["state"], heavy["level"]) == ("success", "warning")
    assert heavy["description"] == f"Not of this change. {message}"
    assert "\n## 0 of this change\n" in capsys.readouterr().out


def test_a_red_run_the_change_enters_holds_it(repository: Repository, capsys: pytest.CaptureFixture[str]) -> None:
    repository.rows[GROUP] = OLD
    develop(repository)
    repository.write("src/change.py", "pass\n")
    repository.rows[ONE] = RED
    heavy, _times = judged(repository, "own", 1)
    assert heavy["state"] == "failure"
    assert heavy["description"] == f"Heavy test runs: 0 ignored, 1 failed, 1 too old: {ONE}, {GROUP}"
    # the row that was old before is no reason of the change
    assert f"\n## 1 of this change\n\nOnly these hold this pull request.\n\n- `{ONE}`\n" in capsys.readouterr().out


def test_a_change_of_the_lists_alone_reports_a_red_run_and_does_not_cause_it(repository: Repository) -> None:
    """The measuring run of develop (ADR-2852) enters every result, also a red one, and renews the others with it."""
    develop(repository)
    repository.rows[ONE] = RED
    assert judged(repository, "own", 0)[0]["description"].startswith("Not of this change. ")
    assert judged(repository, "all", 1)[0]["state"] == "failure"


@pytest.mark.parametrize("row", [None, "0,0,,", OLD])
def test_a_new_run_without_a_fresh_pass_holds_the_change(repository: Repository, row: str | None) -> None:
    run = repository.definition["runs"].pop(1)
    kept = repository.rows.pop(GROUP)
    develop(repository)
    repository.definition["runs"].insert(1, run)
    if row:
        repository.rows[GROUP] = row
    assert judged(repository, "own", 1)[0]["state"] == "failure"
    repository.rows[GROUP] = kept
    assert judged(repository, "own", 0)[0]["level"] == "notice"


@pytest.mark.parametrize("ignored", ["", ",2027-01-10T00:00:00Z"])
def test_a_change_that_takes_the_newer_result_away_is_held(repository: Repository, ignored: str) -> None:
    """The row of the base still passes or is ignored, so time did not make the row of the change old."""
    if ignored:
        repository.rows[ONE] = f"{OLD}{ignored}"
        measured(repository, a=AGED, b=MEASURED)
        times_file = repository.root / TIMES
        text = times_file.read_text(encoding="utf-8")
        repository.write(TIMES, text.replace(f"{AGED},", f"{AGED}{ignored}"))
    develop(repository)
    repository.rows[ONE] = OLD
    measured(repository, a=AGED, b=MEASURED)
    heavy, times = judged(repository, "own", 1)
    assert (heavy["state"], times["state"]) == ("failure", "failure")


def test_an_old_row_changed_to_another_old_one_is_not_of_the_change(repository: Repository) -> None:
    repository.rows[ONE] = f"2026-12-19T12:00:00Z,{RUN}"
    measured(repository, a="2026-12-19T11:00:00.000Z", b=MEASURED)
    develop(repository)
    repository.rows[ONE] = OLD
    measured(repository, a=AGED, b=MEASURED)
    heavy, times = judged(repository, "own", 0)
    assert (heavy["level"], times["level"]) == ("warning", "warning")


@pytest.mark.parametrize("until", ["soon", "2027-03-01T00:00:00Z"])
def test_a_fresh_row_of_the_base_with_an_invalid_ignored_until_does_not_pass(
    repository: Repository, until: str
) -> None:
    """The release was held by that row already, so an older row in its place is no reason of the change."""
    repository.rows[ONE] = f"{FRESH},{RUN},{until}"
    measured(repository, a=MEASURED, b=MEASURED)
    text = (repository.root / TIMES).read_text(encoding="utf-8")
    repository.write(TIMES, text.replace(f"GET /a,3.0,{MEASURED},", f"GET /a,3.0,{MEASURED},{until}"))
    develop(repository)
    heavy, times = judged(repository, "all", 1)
    assert (heavy["state"], times["state"]) == ("failure", "failure")
    repository.rows[ONE] = OLD
    measured(repository, a=AGED, b=MEASURED)
    heavy, times = judged(repository, "own", 0)
    assert (heavy["level"], times["level"]) == ("warning", "warning")


def test_a_row_of_the_base_that_cannot_be_read_never_passes() -> None:
    assert not lists.holds_nothing(None, "unreadable", NOW)


def test_a_test_in_no_run_holds_the_change(repository: Repository) -> None:
    develop(repository)
    repository.write("web/e2e/other.spec.ts", "test('opens', async () => {});\n")
    heavy, _times = judged(repository, "own", 1)
    assert "1 tests in no run" in heavy["description"]


def test_an_ignored_row_holds_nothing_and_taking_the_time_back_does(repository: Repository) -> None:
    repository.rows[ONE] = f"{RED},2027-01-10T00:00:00Z"
    develop(repository)
    assert judged(repository, "all", 0)[0]["state"] == "success"
    repository.write("src/change.py", "pass\n")
    repository.rows[ONE] = RED
    assert judged(repository, "own", 1)[0]["state"] == "failure"


def test_the_endpoints_are_judged_the_same_way(repository: Repository) -> None:
    measured(repository, a=AGED, b=MEASURED)
    develop(repository)
    _heavy, times = judged(repository, "all", 1)
    message = "Response times: 0 over maximum; 0 ignored, 1 too old; oldest 2026-12-20T11:00Z"
    assert times["description"] == message
    _heavy, times = judged(repository, "own", 0)
    assert times["description"].startswith("Not of this change. Response times: ")
    route(repository, "new")
    _heavy, times = judged(repository, "own", 1)
    assert "1 without row, 1 too old" in times["description"]
    measured(repository, a=AGED, b=MEASURED, new="2026-12-24T12:00:01.000Z")
    assert judged(repository, "own", 1)[1]["state"] == "failure"
    measured(repository, a=AGED, b=MEASURED, new=MEASURED)
    assert judged(repository, "own", 0)[1]["state"] == "success"


def test_the_rows_that_end_within_24_hours_are_named_and_hold_nothing(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    repository.rows[ONE] = f"2026-12-22T12:00:00Z,{RUN}"
    repository.rows[GROUP] = f"2026-12-22T12:00:01Z,{RUN}"
    repository.rows[UNITS] = f"2026-12-22T10:00:00Z,{RUN},2027-01-10T00:00:00Z"
    measured(repository, a="2026-12-22T11:59:59.000Z", b="2026-12-22T12:00:00.000Z")
    develop(repository)
    heavy, times = judged(repository, "all", 0)
    assert heavy["soon"] == f"1 pass today and are too old within the next 24 hours: {ONE}"
    assert times["soon"] == f"1 pass today and are too old within the next 24 hours: {A}"
    assert B not in times["soon"]
    title = "\n## 1 pass today and are too old within the next 24 hours\n\n"
    out = capsys.readouterr().out
    assert f"{title}- `{ONE}`\n" in out
    assert f"{title}- `{A}`\n" in out


def test_a_merge_result_is_judged_at_the_time_of_develops_own_run(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    """Rows nobody touched got too old between the check of a pull request and develop's run after its merge."""
    repository.rows[ONE] = f"2026-12-21T12:45:00Z,{RUN}"
    repository.rows[GROUP] = f"2026-12-21T12:45:01Z,{RUN}"
    measured(repository, a="2026-12-21T12:44:59.000Z", b="2026-12-21T12:45:01.000Z")
    develop(repository)
    assert [found["state"] for found in judged(repository, "all", 0)] == ["success", "success"]
    assert [found["state"] for found in judged(repository, "all", 0, "--ahead", "44")] == ["success", "success"]
    heavy, times = judged(repository, "all", 1, "--ahead", "45")
    assert heavy["description"] == f"Within 45 minutes: Heavy test runs: 0 ignored, 1 too old: {ONE}"
    assert times["description"].startswith("Within 45 minutes: ")
    assert (heavy["state"], times["state"]) == ("failure", "failure")
    assert "\nWithin 45 minutes:\n\n" in capsys.readouterr().out


def test_what_holds_now_is_said_as_it_is_now(repository: Repository) -> None:
    repository.rows[ONE] = RED
    develop(repository)
    heavy, _times = judged(repository, "all", 1, "--ahead", "45")
    assert heavy["description"] == f"Heavy test runs: 0 ignored, 1 failed: {ONE}"


@pytest.mark.parametrize("call", [["--hold", "own", "--ahead", "45"], ["--hold", "all", "--ahead", "-1"]])
def test_only_what_develop_judges_is_judged_ahead(call: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        lists.main(call)
    assert "--ahead needs --hold all" in capsys.readouterr().err


def test_a_route_that_stands_twice_is_unreadable_and_never_ends_soon(repository: Repository) -> None:
    """Each of the two lines would pass today and be too old within 24 hours, so alone the route would be named in
    `soon`. Twice it is no row: `of_times` asks `reason_of` of the response-time check for it as the file gives it,
    and that answers `unreadable` instead of reading a time it does not have."""
    soon = "2026-12-22T11:59:59.000Z"
    measured(repository, a=soon, b=MEASURED)
    file = repository.root / TIMES
    file.write_text(file.read_text(encoding="utf-8") + f"{A},3.0,{soon},,500,\n", encoding="utf-8")
    found = lists.of_times(repository.root, NOW)
    assert isinstance(found.rows[A], lists.times.Unread)
    assert found.problems == {"unreadable": [A]}
    assert list(found.soon) == []
    measured(repository, a=soon, b=MEASURED)
    assert list(lists.of_times(repository.root, NOW).soon) == [A]


@pytest.mark.parametrize("more", [0, 1])
def test_the_annotation_names_twenty_rows_and_the_report_all(
    repository: Repository, capsys: pytest.CaptureFixture[str], more: int
) -> None:
    names = [f"r{index:02}" for index in range(lists.NAMED + more)]
    for name in names:
        route(repository, name)
    measured(repository, a=MEASURED, b=MEASURED, **dict.fromkeys(names, "2026-12-22T11:00:00.000Z"))
    develop(repository)
    _heavy, times = judged(repository, "all", 0)
    shown = ", ".join(f"GET /{name}" for name in names[: lists.NAMED])
    rest = " and 1 more (job summary)" if more else ""
    title = f"{len(names)} pass today and are too old within the next 24 hours"
    assert times["soon"] == f"{title}: {shown}{rest}"
    assert f"## {title}\n\n" + "".join(f"- `GET /{name}`\n" for name in names) in capsys.readouterr().out


def test_entries_beside_the_file_count_on_both_sides(repository: Repository) -> None:
    """A row renewed by an entry of develop is one of develop, and one the branch added is one of the branch."""
    values = lists.heavy.results.Run
    folder = repository.root / "docs/platform/test-results"
    folder.mkdir(parents=True)
    file = repository.root / RESULTS
    repository.save()
    held = lists.heavy.results.held(file)
    red = values(FRESH, "1.000", "4", "fail")
    lists.heavy.results.save(file, held | {ONE: red}, NOW)
    develop(repository)
    repository.write("src/change.py", "pass\n")
    assert judged(repository, "own", 0)[0]["description"].endswith(f"1 failed: {ONE}")
    lists.heavy.results.save(file, lists.heavy.results.held(file) | {GROUP: red}, NOW)
    assert judged(repository, "own", 1)[0]["state"] == "failure"


def test_the_values_beside_the_response_times_count_on_both_sides(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    """A row that came back holds its value of production again (ADR-3245 point 3), here and at the commit, and the
    report names the slow values of production and of the scenes."""
    folder = TIMES.removesuffix(".csv")
    repository.write(f"{folder}/20261224T113000Z-0011aabb.csv", f"0011aabb,{MEASURED},0,gone,{A}\n")
    repository.write(f"{folder}/20261224T113100Z-0011aabb.csv", f"0011aabb,0,0,new,{A}\n")
    develop(repository)
    assert lists.times_before(repository.root, "base")[A].measured_at is None
    beside = Path(TIMES).parent
    values = f"endpoint,duration_ms,measured_at\n{A},3.0,{MEASURED}\n"
    repository.write((beside / "production-values.csv").as_posix(), values)
    repository.write((beside / "volume-values.csv").as_posix(), values.replace("3.0", "580.0"))
    develop(repository)
    assert lists.times_before(repository.root, "base")[A].duration_ms == "3.0"
    times = judged(repository, "all", 0)[1]
    assert times["state"] == "success"
    assert times["description"].endswith("; 0 over maximum, 1 in production, 1 at volume")
    assert f"- `{A}`: 580.0 ms in the volume scenes, measured {MEASURED}\n" in capsys.readouterr().out


def test_what_cannot_be_judged_is_an_error_of_that_list_alone(repository: Repository) -> None:
    develop(repository)
    repository.write(TIMES, "other\n")
    heavy, times = judged(repository, "own", 2)
    assert heavy["state"] == "success"
    assert (times["state"], times["level"]) == ("error", "error")
    assert times["description"].startswith("Not judged: ")
    measured(repository, a=AGED, b=MEASURED)
    out = repository.out / "lists.json"
    assert lists.main(["--hold", "own", "--base", "gone", "--json", str(out)], repository.root, NOW) == 2
    assert json.loads(out.read_text(encoding="utf-8"))[1]["state"] == "error"


# --- the check `heavy test rows` ------------------------------------------------------------------------------------


def with_rows(repository: Repository, code: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """The entry of the list of the heavy runs and the one of the check of their rows."""
    repository.save()
    out = repository.out / "lists.json"
    call = ["--hold", "own", "--base", "base", "--rows", "--json", str(out)]
    assert lists.main(call, repository.root, NOW) == code
    heavy, _times, rows = json.loads(out.read_text(encoding="utf-8"))
    assert rows["context"] == dispatch_status.ROWS_CONTEXT
    return heavy, rows


def touch(repository: Repository) -> None:
    """Change a test file of the run `ONE`, which touches `GROUP` as well, and renew that one."""
    path = next(path for path in repository.root.glob("tests/**/test_*.py") if touched(repository, path))
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    repository.rows[GROUP] = f"2026-12-24T11:30:00Z,{RUN}"


def touched(repository: Repository, path: Path) -> bool:
    definition = lists.due.heavy.load(repository.root)
    return ONE in lists.due.heavy.touched(definition, [path.relative_to(repository.root).as_posix()]).runs


def test_a_change_that_touches_no_heavy_run_passes(repository: Repository) -> None:
    develop(repository)
    heavy, rows = with_rows(repository, 0)
    assert heavy["state"] == "success"
    assert (rows["state"], rows["level"], rows["soon"]) == ("success", "notice", "")
    assert rows["description"].startswith("0 heavy test runs touched since ")


def test_a_touched_run_without_its_row_is_open_and_never_red(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    """The owner's order of 2026-12-28 (ADR-3478): the check has a result only once every due run has its row. Red on
    the old state: `failure` while the runs were still running."""
    repository.save()
    develop(repository)
    touch(repository)
    heavy, rows = with_rows(repository, 0)
    assert heavy["state"] == "success"
    assert (rows["state"], rows["level"]) == ("open", "warning")
    assert rows["description"] == f"1 heavy runs still open (due or running): {ONE}"
    assert f"start each of these runs and commit its row.\n\n- `{ONE}`\n" in capsys.readouterr().out
    repository.rows[ONE] = RED
    heavy, rows = with_rows(repository, 0)
    assert (heavy["state"], heavy["level"]) == ("success", "warning")
    assert (rows["state"], rows["level"]) == ("failure", "error")
    assert rows["description"] == f"1 heavy runs failed and not ignored: {ONE}"
    assert "## 1 failed and not ignored\n\nRepair the cause of each" in capsys.readouterr().out
    assert heavy["description"] == f"Judged by `heavy test rows`. Heavy test runs: 0 ignored, 1 failed: {ONE}"
    repository.rows[ONE] = f"{RED},2026-12-26T00:00:00Z"
    assert with_rows(repository, 0)[1]["state"] == "failure"  # a line of the CSV file names no repair (ADR-3374)
    repository.rows[ONE] = RED
    repository.write(f"{ENTRIES_OF_RUNS}/README.md", "What these files are.\n")
    repository.save()
    lists.heavy.results.ignore(repository.root / RESULTS, ONE, "2026-12-26T00:00:00Z", NOW, TASK)
    assert with_rows(repository, 0)[1]["state"] == "success"  # ignored (ADR-2777) while its task repairs it
    shutil.rmtree(repository.root / ENTRIES_OF_RUNS)
    repository.rows[ONE] = f"{RED},2099-01-10T00:00:00Z"
    assert with_rows(repository, 0)[1]["state"] == "failure"
    repository.rows[ONE] = f"2026-12-24T11:30:00Z,{RUN}"
    assert with_rows(repository, 0)[1]["state"] == "success"


@pytest.mark.parametrize(("newer", "state"), [(None, "success"), ("pass", "success"), ("fail", "failure")])
def test_a_merge_of_the_base_into_a_finished_branch_makes_no_row_due_again(
    repository: Repository, newer: str | None, state: str
) -> None:
    """The hub takes the base into a finished pull request (ADR-1660 section 4): the rows the branch entered stay its
    own, although the base changed the same file of the touched runs. Only a newer row of the base for the same run
    changes the verdict, and only one that failed."""
    values, file, shared = lists.heavy.results.Run, repository.root / RESULTS, "tests/test_a.py"
    text = (repository.root / shared).read_text(encoding="utf-8") + "# a line between both changes\n" * 20

    def entered(at: str, result: str, *names: str) -> None:
        run, minutes = values(f"2026-12-24T{at}:00Z", "1.000", "4", result), 20 if at == "11:30" else 5
        rows = lists.heavy.results.held(file) | dict.fromkeys(names, run)
        lists.heavy.results.save(file, rows, NOW - timedelta(minutes=minutes))

    repository.write(shared, text)
    repository.write(f"{ENTRIES_OF_RUNS}/README.md", "What these files are.\n")
    develop(repository)
    repository.git("checkout", "--quiet", "-b", "topic")
    repository.write(shared, text + "# of the branch\n")
    entered("11:30", "pass", ONE, GROUP)
    repository.commit()
    assert with_rows(repository, 0)[1]["state"] == "success"
    repository.git("checkout", "--quiet", "base")
    repository.write(shared, "# of the base\n" + text)
    if newer:
        entered("11:45", newer, ONE)
    repository.commit()
    repository.git("checkout", "--quiet", "topic")
    repository.git("merge", "--quiet", "--message", "take the base in", "base")
    assert repository.git("rev-list", "--count", "--merges", "base..HEAD") == "1"
    rows = with_rows(repository, 0)[1]
    assert rows["state"] == state
    if state == "failure":
        assert rows["description"] == f"1 heavy runs failed and not ignored: {ONE}"


def test_a_failed_run_is_no_result_while_another_one_is_open(repository: Repository) -> None:
    """Both runs are touched: one failed, the other has no row yet. The check is final only with the last row."""
    repository.save()
    develop(repository)
    touch(repository)
    repository.rows[GROUP] = RED
    rows = with_rows(repository, 0)[1]
    assert (rows["state"], rows["level"]) == ("open", "warning")
    assert rows["description"] == (
        f"1 heavy runs still open (due or running): {ONE}; 1 heavy runs failed and not ignored: {GROUP}"
    )
    repository.rows[ONE] = f"2026-12-24T11:30:00Z,{RUN}"
    assert with_rows(repository, 0)[1]["state"] == "failure"


def test_an_open_check_names_every_run_in_full(repository: Repository, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its text is the annotation alone, which no limit of a commit status cuts."""
    develop(repository)
    names = [f"hub/run {number} with a long name" for number in range(40)]
    monkeypatch.setattr(lists.due, "touched_text", lambda *_: lists.due.Touched("t", names, [], {}))
    rows = with_rows(repository, 0)[1]
    assert rows["state"] == "open"
    assert all(name in rows["description"] for name in names)


@pytest.mark.parametrize(("row", "state"), [(None, "open"), ("0,0,,", "open"), (RED, "failure")])
def test_a_new_run_can_have_green_light_checks_before_it_ever_ran(
    repository: Repository, row: str | None, state: str
) -> None:
    run = repository.definition["runs"].pop(1)
    repository.rows.pop(GROUP)
    develop(repository)
    repository.definition["runs"].insert(1, run)
    if row:
        repository.rows[GROUP] = row
    heavy, rows = with_rows(repository, 0)
    assert (heavy["state"], rows["state"]) == ("success", state)
    assert GROUP in rows["description"]


def test_what_an_edit_cures_still_fails_the_light_check(repository: Repository) -> None:
    develop(repository)
    repository.write("web/e2e/other.spec.ts", "test('opens', async () => {});\n")
    heavy, _rows = with_rows(repository, 1)
    assert "1 tests in no run" in heavy["description"]


def test_a_time_that_may_not_stand_in_an_untouched_row_holds_the_rows(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    repository.rows[ONE] = f"{FRESH},1.000,4,pass,2099-01-10T00:00:00Z"
    develop(repository)
    repository.write("src/change.py", "pass\n")
    heavy, rows = with_rows(repository, 0)
    assert heavy["state"] == "success"
    assert rows["state"] == "failure"
    title = "1 with an `ignored_until` that may not stand there"
    assert rows["description"] == f"1 entries to correct: {ONE}"
    report = capsys.readouterr().out
    assert f"## {title}\n\nNo run is asked for these" in report
    assert "start each of these runs" not in report


def test_the_report_names_every_run_in_full_and_apart_from_what_needs_an_edit(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    """A commit status is cut after `MESSAGE` characters, so the report of the script is what a session reads. A run
    that lacks its row is asked for once, also when its time may not stand there either."""
    repository.save()
    develop(repository)
    touch(repository)
    repository.rows[ONE] = f"{RED},2099-01-10T00:00:00Z"
    repository.rows[GROUP] = f"2026-12-24T11:30:00Z,{RUN},2099-01-10T00:00:00Z"
    _heavy, rows = with_rows(repository, 0)
    assert rows["state"] == "failure"
    assert len(rows["description"]) <= lists.MESSAGE
    assert rows["description"].startswith(f"1 heavy runs failed and not ignored: {ONE}; 1 entries to correct: ")
    edits, runs = capsys.readouterr().out.split(f"# {lists.ROWS}\n")[1].split("failed and not ignored")
    assert f"- `{GROUP}`: " in edits
    assert f"- `{ONE}`: " not in edits
    assert f"- `{ONE}`\n" in runs
    assert GROUP not in runs


def test_rows_that_cannot_be_judged_fail_the_call(repository: Repository) -> None:
    develop(repository)
    out = repository.out / "lists.json"
    call = ["--hold", "own", "--base", "gone", "--rows", "--json", str(out)]
    assert lists.main(call, repository.root, NOW) == 2
    rows = json.loads(out.read_text(encoding="utf-8"))[2]
    assert (rows["context"], rows["state"]) == (dispatch_status.ROWS_CONTEXT, "error")
    assert rows["description"].startswith("Not judged: ")


@pytest.mark.parametrize("branches", [("base",), ("develop",), ("develop", "base")])
def test_without_a_named_base_a_clone_of_a_bundle_compares_with_the_base_it_has(
    repository: Repository, capsys: pytest.CaptureFixture[str], branches: tuple[str, ...]
) -> None:
    """The command of the coordinator's job names no base, and a clone of the platform's bundle has `origin/base`
    alone; where `origin/develop` is there, it is the base."""
    repository.save()
    develop(repository)
    for branch in branches:
        repository.git("update-ref", f"refs/remotes/origin/{branch}", "HEAD")
    touch(repository)
    repository.save()
    if len(branches) == 2:  # what `origin/base` holds would leave nothing touched
        repository.commit()
        repository.git("update-ref", "refs/remotes/origin/base", "HEAD")
    assert lists.main(["--hold", "own", "--rows"], repository.root, NOW) == 0
    assert f"start each of these runs and commit its row.\n\n- `{ONE}`\n" in capsys.readouterr().out
    assert lists.due.main(["check"], repository.root, NOW) == 1
    assert ONE in capsys.readouterr().out


def test_without_any_base_the_rows_are_not_judged(repository: Repository) -> None:
    develop(repository)
    assert lists.due.base_of(repository.root, None) == "origin/develop"
    assert lists.due.base_of(repository.root, "x") == "x"
    assert lists.main(["--hold", "own", "--rows"], repository.root, NOW) == 2


def test_the_rows_are_judged_on_a_pull_request_alone(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        lists.main(["--hold", "all", "--rows"])
    assert "--rows needs --hold own" in capsys.readouterr().err


# --- the steps of platform-pr-check ---------------------------------------------------------------------------------


def step(name: str = dispatch_status.LISTS_STEP) -> dict[str, Any]:
    job = "platform" if name == dispatch_status.LISTS_STEP else "check"
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"][job]["steps"]
    [found] = [step for step in steps if step.get("name") == name]
    return dict(found)


TOKEN = "invented-token"
FAKE_PYTHON = """#!/bin/sh
echo "$*" >> "$CALLS"
env >> "$RUNNER_TEMP/seen"; tr '\\0' '\\n' < "/proc/$PPID/environ" >> "$RUNNER_TEMP/seen"
echo "# a report"
if [ -n "$ENTRIES" ]; then printf '%s' "$ENTRIES" > "$RUNNER_TEMP/lists.json"; fi
exit "$CODE"
"""
FAKE_GH = """#!/bin/sh
printf '%s\\n' "$*" >> "$CALLS"
case "$*" in *" POST "*) ;; *) printf '%s' "$STANDING" ;; esac
exit "$GH_CODE"
"""
ENTRIES = [
    {"context": "heavy results check", "state": "failure", "description": "1 failed: a", "level": "error", "soon": ""},
    {"context": "response times check", "state": "success", "description": "All", "level": "notice", "soon": "1: b"},
]
ROWS = {
    "context": dispatch_status.ROWS_CONTEXT, "state": "failure", "description": "1", "level": "error", "soon": "",
}  # fmt: skip
OPEN_ROWS = {**ROWS, "state": "open", "description": "2 heavy runs still open: a, b", "level": "warning"}


def judged_of(output: str) -> str:
    """The output `judged` as the runner reads it from the file of the step."""
    if not output:
        return ""
    head, _, rest = output.partition("\n")
    name, _, end = head.partition("<<")
    assert name == "judged"
    value, _, after = f"\n{rest}".partition(f"\n{end}\n")
    assert after == ""
    return value.removeprefix("\n")


def run_step(
    tmp_path: Path,
    ref: str,
    code: int,
    *,
    entries: Any = ENTRIES,
    gh: int = 0,
    more: Mapping[str, str] | None = None,
    attempt: str = "1",
    standing: str = "",
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Both steps, the second one also after a red first one, as its condition says: what both said, and the code of the
    first one that failed, with which `check` ends red. The part judged in attempt 1; the second step runs in
    `attempt`, over the final statuses `standing` of the commit."""
    folder = tmp_path / "bin"
    folder.mkdir()
    for name, text in (("python3", FAKE_PYTHON), ("gh", FAKE_GH), ("sleep", "#!/bin/sh\n"), *(more or {}).items()):
        (folder / name).write_text(text, encoding="utf-8")
        (folder / name).chmod(0o755)
    calls = tmp_path / "calls"
    calls.touch()
    env = {
        "PATH": f"{folder}{os.pathsep}{os.environ['PATH']}",
        "CALLS": str(calls),
        "CODE": str(code),
        "GH_CODE": str(gh),
        "ENTRIES": json.dumps(entries) if entries else "",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_RUN_ID": "7",
        "GITHUB_RUN_ATTEMPT": attempt,
        "STANDING": standing,
    }
    (tmp_path / "output").touch()
    values = {
        "${{ github.token }}": TOKEN,
        "${{ github.ref }}": ref,
        "${{ github.sha }}": "a" * 40,
    }

    def run(name: str, script: str) -> subprocess.CompletedProcess[str]:
        own = {key: values.get(value, value) for key, value in step(name)["env"].items()}
        return subprocess.run(
            ["bash", "-e", "-c", script], env={**env, **own}, capture_output=True, text=True, check=False
        )

    first = run(dispatch_status.LISTS_STEP, step()["run"])
    # as the outputs of the part give them to the job `check` (`dispatch_status.PLATFORM_OUTPUTS`)
    values["${{ needs.platform.outputs.judged }}"] = judged_of((tmp_path / "output").read_text(encoding="utf-8"))
    values["${{ needs.platform.outputs.attempt }}"] = "1"
    second = run(dispatch_status.LISTS_POST_STEP, step(dispatch_status.LISTS_POST_STEP)["run"])
    done = subprocess.CompletedProcess(
        [], first.returncode or second.returncode, first.stdout + second.stdout, first.stderr + second.stderr
    )
    return done, calls.read_text(encoding="utf-8").splitlines()


needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="the step reads its entries with jq")


def test_the_steps_take_their_values_through_env_and_run_after_a_failed_guard() -> None:
    """Their conditions need the static checks, not the guards nor the consistency tests in the jobs beside them, so
    both statuses show when one of those is red; no `continue-on-error` hides a failure."""
    judges, posts = step(), step(dispatch_status.LISTS_POST_STEP)
    assert set(judges) == {"name", "id", "if", "env", "run"}
    assert set(posts) == {"name", "if", "env", "run"}
    assert judges["if"] == dispatch_status.LISTS_CONDITION
    assert posts["if"] == dispatch_status.LISTS_POST_CONDITION
    for one in (judges, posts):
        assert "${{" not in one["run"]
    assert judges["env"] == {"REF": "${{ github.ref }}"}
    assert dispatch_status.PLATFORM_OUTPUTS["judged"] == f"${{{{ steps.{judges['id']}.outputs.judged }}}}"
    # that no job which runs code of the branch has a token that writes holds tests/platform/test_ci_token_apart.py
    assert posts["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "REF": "${{ github.ref }}",
        "COMMIT": "${{ github.sha }}",
        "JUDGED": "${{ needs.platform.outputs.judged }}",
        "JUDGED_IN": "${{ needs.platform.outputs.attempt }}",
    }


@needs_jq
def test_a_repeat_that_did_not_judge_again_leaves_a_verdict_that_stands(tmp_path: Path) -> None:
    """A repeat of other jobs alone gives `check` what the part judged before, and another run of the commit may have
    judged since. A verdict that never got its status is posted."""
    stands = "heavy results check\ncheck\nheavy test rows\n"
    done, calls = run_step(tmp_path, "refs/heads/feature", 0, entries=[*ENTRIES, ROWS], attempt="2", standing=stands)
    assert done.returncode == 0, done.stderr
    [_judge, read, post] = calls
    assert read.startswith(f"api --paginate repos/o/r/commits/{'a' * 40}/status?per_page=100 --jq ")
    assert "-f context=response times check -f" in post
    assert done.stdout.count(" of this commit stands\n") == 2


@needs_jq
def test_a_repeat_that_cannot_read_the_statuses_posts_no_earlier_verdict(tmp_path: Path) -> None:
    done, calls = run_step(tmp_path, "refs/heads/feature", 0, entries=[*ENTRIES, ROWS], attempt="2", gh=1)
    assert (done.returncode, len(calls)) == (1, 1 + 3)
    assert not [call for call in calls if " POST " in call]
    assert "::error::the statuses of " in done.stdout


@needs_jq
def test_the_script_of_the_branch_sees_no_token_not_even_that_of_its_parent(tmp_path: Path) -> None:
    done, calls = run_step(tmp_path, "refs/heads/feature", 0, entries=[*ENTRIES, ROWS])
    assert (done.returncode, len(calls)) == (0, 4), done.stderr
    seen = (tmp_path / "seen").read_text(encoding="utf-8")
    assert seen.count("REF=refs/heads/feature\n") == 2  # its own environment and that of the shell
    assert TOKEN not in seen
    assert "GH_TOKEN" not in seen


@needs_jq
@pytest.mark.parametrize(
    "forged",
    [
        {"context": "agent/approval"},
        {"context": "check"},
        {"context": "heavy results check "},
        {"state": "pending"},
        {"state": "success -f context=check"},
        {"state": "open"},
    ],
)
def test_only_the_known_contexts_and_states_are_posted(tmp_path: Path, forged: dict[str, str]) -> None:
    """What the script of the branch judged is data: an entry of another name or state is no status."""
    done, calls = run_step(tmp_path, "refs/heads/feature", 0, entries=[{**ENTRIES[0], **forged}, ENTRIES[1], ROWS])
    assert done.returncode == 0
    contexts = [call.partition("-f context=")[2].partition(" -f ")[0] for call in calls[1:]]
    assert contexts == ["response times check", "heavy test rows"]
    assert "::warning::the lists have no verdict heavy results check\n" in done.stdout


@needs_jq
@pytest.mark.parametrize("state", ["pending", "OPEN"])
def test_a_verdict_on_the_rows_in_no_known_state_fails_the_part(tmp_path: Path, state: str) -> None:
    done, calls = run_step(tmp_path, "refs/heads/feature", 0, entries=[*ENTRIES, {**ROWS, "state": state}])
    assert (done.returncode, len(calls)) == (1, 3)
    assert "::error::the lists have no verdict heavy test rows\n" in done.stdout


@needs_jq
def test_a_verdict_on_the_rows_is_posted_only_where_it_is_owed(tmp_path: Path) -> None:
    done, calls = run_step(tmp_path, "refs/heads/develop", 0, entries=[*ENTRIES, ROWS])
    assert (done.returncode, len(calls)) == (0, 3)
    assert not [call for call in calls if "heavy test rows" in call]


@needs_jq
def test_a_description_is_one_line_of_at_most_140_characters(tmp_path: Path) -> None:
    long = "a\nLISTS\njudged<<X\n" + "b" * 200
    _done, calls = run_step(tmp_path, "refs/heads/develop", 0, entries=[{**ENTRIES[0], "description": long}])
    [_judge, post] = calls
    description = post.partition("-f description=")[2].partition(" -f target_url=")[0]
    assert len(description) == 140
    assert description.endswith("bbb")


@needs_jq
@pytest.mark.parametrize(
    ("ref", "hold"),
    [
        ("refs/heads/develop", "all"),
        ("refs/heads/merge-check/develop", f"all --ahead {mergecheck.AHEAD_MINUTES}"),
        ("refs/heads/merge-check/other", "own --rows"),
        ("refs/heads/Develop", "own --rows"),
        ("refs/heads/feature", "own --rows"),
        ("refs/heads/gh-readonly-queue/develop/pr-1-a", "own"),
    ],
)
@pytest.mark.parametrize("code", [0, 1, 2])
def test_the_step_posts_both_verdicts_and_ends_as_the_script(tmp_path: Path, ref: str, hold: str, code: int) -> None:
    entries = [*ENTRIES, ROWS] if "--rows" in hold else ENTRIES
    done, calls = run_step(tmp_path, ref, code, entries=entries)
    assert done.returncode == code, done.stderr
    post = f"api -X POST repos/o/r/statuses/{'a' * 40}"
    link = "-f target_url=https://github.com/o/r/actions/runs/7"
    assert calls == [
        f"-I scripts/list_checks.py --hold {hold} --json {tmp_path}/lists.json",
        f"{post} -f state=failure -f context=heavy results check -f description=1 failed: a {link}",
        f"{post} -f state=success -f context=response times check -f description=All {link}",
        *([f"{post} -f state=failure -f context=heavy test rows -f description=1 {link}"] if "--rows" in hold else []),
    ]
    assert "::error title=heavy results check::1 failed: a\n" in done.stdout
    assert "::notice title=response times check::All\n::warning title=response times check::1: b\n" in done.stdout
    assert (tmp_path / "summary").read_text(encoding="utf-8") == "# a report\n"


@pytest.mark.parametrize("ref", ["refs/heads/staging", "refs/heads/main"])
def test_the_release_gate_alone_judges_staging_and_main(tmp_path: Path, ref: str) -> None:
    done, calls = run_step(tmp_path, ref, 1)
    assert (done.returncode, calls) == (0, [])


def test_a_script_that_wrote_no_verdict_fails_the_step(tmp_path: Path) -> None:
    done, calls = run_step(tmp_path, "refs/heads/feature", 0, entries=None)
    assert done.returncode == 1
    assert len(calls) == 1
    assert "::error title=lists of the release gate::not judged" in done.stdout


@needs_jq
@pytest.mark.parametrize("code", [0, 1])
def test_a_status_that_is_not_posted_changes_no_verdict(tmp_path: Path, code: int) -> None:
    done, calls = run_step(tmp_path, "refs/heads/develop", code, gh=1)
    assert done.returncode == code
    assert len(calls) == 1 + 2 * 3
    assert done.stdout.count("was not posted") == 2


@needs_jq
@pytest.mark.parametrize(("code", "ends"), [(0, 1), (1, 1), (2, 2)])
def test_the_part_fails_when_the_check_of_the_rows_is_not_posted(tmp_path: Path, code: int, ends: int) -> None:
    """Nothing else says that the rows are missing: green light checks always come with this status."""
    done, _calls = run_step(tmp_path, "refs/heads/feature", code, entries=[ROWS], gh=1)
    assert done.returncode == ends
    assert "::error::the commit status heavy test rows (failure) was not posted" in done.stdout


@needs_jq
def test_a_red_check_of_the_rows_fails_no_light_check(tmp_path: Path) -> None:
    done, calls = run_step(tmp_path, "refs/heads/feature", 0, entries=[*ENTRIES[1:], ROWS])
    assert done.returncode == 0
    assert "state=failure -f context=heavy test rows" in calls[-1]


@needs_jq
@pytest.mark.parametrize("gh", [0, 1])
def test_open_runs_get_no_status_and_fail_no_light_check(tmp_path: Path, gh: int) -> None:
    """The owner's order of 2026-12-28 (ADR-3478): no status, neither red nor pending, while a run has no row. The
    annotation, which the hub reads, says so and names the runs."""
    done, calls = run_step(tmp_path, "refs/heads/feature", 0, entries=[*ENTRIES[1:], OPEN_ROWS], gh=gh)
    assert done.returncode == 0, done.stdout
    assert not [call for call in calls if "heavy test rows" in call]
    assert "::warning title=heavy test rows::2 heavy runs still open: a, b\n" in done.stdout
    assert "::error" not in done.stdout


@needs_jq
@pytest.mark.parametrize(("code", "ends"), [(0, 1), (1, 1), (2, 2)])
def test_the_part_fails_when_the_script_wrote_no_verdict_on_the_rows(tmp_path: Path, code: int, ends: int) -> None:
    """A report without that entry is no proof that no row is missing."""
    done, calls = run_step(tmp_path, "refs/heads/feature", code)
    assert done.returncode == ends
    assert len(calls) == 1 + 2
    assert "::error::the lists have no verdict heavy test rows" in done.stdout


@pytest.mark.parametrize("ref", ["refs/heads/feature", "refs/heads/develop"])
def test_the_part_fails_when_its_entries_do_not_read(tmp_path: Path, ref: str) -> None:
    """A `jq` that fails ends the step also after it wrote some lines."""
    broken = "#!/bin/sh\nprintf 'heavy test rows\\tsuccess\\tnotice\\tAll\\t\\n'\nexit 5\n"
    done, calls = run_step(tmp_path, ref, 0, entries=[*ENTRIES, ROWS], more={"jq": broken})
    assert done.returncode == 1
    assert len(calls) == 1
    assert "::error title=lists of the release gate::the entries of the lists do not read" in done.stdout
    assert "title=heavy test rows" not in done.stdout  # nothing the hub could take for a verdict
