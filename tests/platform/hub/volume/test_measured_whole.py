"""The volume test fails when the hub's own measurement fails (`measured_whole` in `test_hub_calls_at_volume.py`):
`agent_hub.http.timing` catches its exceptions and only counts them (`Timings.failures`), so a request or statement
could otherwise go unmeasured and read as fast. An overrun the scenes report fails a test only in a measuring run of the
response times (`overrun.py`, ADR-3753). This checks both without a scene, a database or the marker `volume`, so it runs
in the hub suite."""

from __future__ import annotations

import pytest

from agent_hub.http import maximum, timing
from tests.platform.hub import statement_budget
from tests.platform.hub.volume import overrun
from tests.platform.hub.volume.test_fields_subtasks_at_volume import Steps
from tests.platform.hub.volume.test_fields_subtasks_at_volume import judge as follow_judge
from tests.platform.hub.volume.test_hub_calls_at_volume import Bench, Call, Cell, measured_whole


def test_a_failed_measurement_fails_the_cell_and_names_the_call() -> None:
    failed = timing.Snapshot(routes=(), statements=(), failures=2)
    with pytest.raises(AssertionError, match=r"^GET /v1/me/host: the hub's measurement failed 2 times"):
        Cell().add(Call("V27", "GET", "/v1/me/host", Bench.host), failed)


def test_a_failed_measurement_fails_the_baseline_and_a_whole_one_passes() -> None:
    with pytest.raises(AssertionError, match=r"^the machine baseline: the hub's measurement failed 1 times"):
        measured_whole(timing.Snapshot(routes=(), statements=(), failures=1), "the machine baseline")
    measured_whole(timing.Snapshot(routes=(), statements=(), failures=0), "the machine baseline")


def test_outside_a_measuring_run_an_overrun_is_reported_and_fails_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(statement_budget, "JUDGES", False)
    assert overrun.report("steps of the job", ["tasks.counts 120.5 ms", 7]) == ["tasks.counts 120.5 ms", "7"]
    assert overrun.report("maxima", []) == []
    overrun.judge()
    assert overrun.FOUND == []
    assert capsys.readouterr().out == f"\nsteps of the job: {overrun.HEADING}:\ntasks.counts 120.5 ms\n7\n"


def test_in_a_measuring_run_every_overrun_fails_the_test_once_at_its_end(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The scene goes on after the first overrun, so the measuring run still measures every call after it."""
    monkeypatch.setattr(statement_budget, "JUDGES", True)
    overrun.report("steps of the job", ["tasks.counts 120.5 ms"])
    overrun.report("maxima", ["lock hold 101.0 ms"])
    assert capsys.readouterr().out.count(overrun.HEADING) == 2
    with pytest.raises(pytest.fail.Exception) as failed:
        overrun.judge()
    assert str(failed.value) == (
        f"2 {overrun.JUDGED}:\nsteps of the job: tasks.counts 120.5 ms\nmaxima: lock hold 101.0 ms"
    )
    assert overrun.FOUND == []
    overrun.judge()


def test_a_slow_step_of_the_follow_job_of_fast_statements_fails_a_measuring_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`workitems.follow`: a step over the maximum whose statements each took 10 ms is an overrun like any other
    (`Steps.over`), reported outside a measuring run and judged in one; steps within the bound are none."""
    slow = Steps(5, seconds=[0.02, 1.5 * maximum.DEFAULT_SECONDS], statements=[3, 3], longest_statement=0.01)
    fast = Steps(5, seconds=[0.02, 0.9 * maximum.DEFAULT_SECONDS], statements=[3, 3], longest_statement=0.01)
    assert (slow.over, fast.over) == (True, False)
    over = [each.line() for each in (slow, fast) if each.over]
    monkeypatch.setattr(statement_budget, "JUDGES", False)
    with overrun.judged():
        follow_judge([], over)
    assert "1 over the maximum" in capsys.readouterr().out
    monkeypatch.setattr(statement_budget, "JUDGES", True)
    named = r"job steps with 5 sub-tasks: 2 steps.*1 over the maximum"
    with pytest.raises(pytest.fail.Exception, match=named), overrun.judged():
        follow_judge([], over)


def test_every_test_of_the_scenes_runs_inside_the_judgement_of_its_overruns(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The autouse fixture of `conftest.py` beside the scenes wraps each of their tests in `overrun.judged`: an overrun
    of an earlier test is forgotten when the next one starts, and a test's own is judged after it."""
    assert "overruns_judged" in request.fixturenames
    assert overrun.FOUND == []
    monkeypatch.setattr(statement_budget, "JUDGES", True)
    overrun.FOUND.append("left by an earlier test")

    def next_test() -> None:
        with overrun.judged():
            assert overrun.FOUND == []
            overrun.report("steps", ["120.0 ms"])

    with pytest.raises(pytest.fail.Exception, match=r"^1 .*\nsteps: 120.0 ms$"):
        next_test()
    assert overrun.FOUND == []
    with overrun.judged():
        pass
