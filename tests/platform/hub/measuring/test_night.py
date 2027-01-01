"""The nightly start of the measuring runs (ADR-2852 point 2): once a night and repository from 02:00 in Zurich, also
when the clocks change, only in production, and only at a head whose lists the hub holds."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.features import environment_of
from agent_hub.measuring import jobs, night, plan, repositories
from agent_hub.pulls.lists import mark
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.measuring.test_routes import CORE, LISTS, REFUSED, ended, listed, lists, seed, start, stop
from tests.platform.hub.pulls.routes.support import SHA_B, Seed

__all__ = ["seed"]
NIGHT = datetime(2027, 1, 14, 1, 0, tzinfo=UTC)
"""02:00 in Zurich."""


def begun(desk: Desk, now: datetime = NIGHT, environment: str = night.ENVIRONMENT) -> int:
    config = SimpleNamespace(features=SimpleNamespace(environment=environment))
    context: Any = SimpleNamespace(pool=desk.hub.pool, clock=lambda: now, config=config)
    return night.start_waiting(context)


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        ("2027-01-14T00:59:59", None),
        ("2027-01-14T01:00:00", date(2027, 1, 14)),
        ("2027-01-14T03:59:59", date(2027, 1, 14)),
        ("2027-01-14T04:00:00", None),
        ("2027-07-14T00:00:00", date(2027, 7, 14)),
        ("2027-03-28T00:59:59", None),  # 01:59, and the next second is 03:00
        ("2027-03-28T01:00:00", date(2027, 3, 28)),
        ("2027-10-31T00:00:00", date(2027, 10, 31)),  # 02:00 the first time
        ("2027-10-31T01:00:00", date(2027, 10, 31)),  # and the second time, the same night
    ],
)
def test_the_window_of_a_night(moment: str, expected: date | None) -> None:
    assert night.night(datetime.fromisoformat(moment).replace(tzinfo=UTC)) == expected


def test_a_night_starts_one_planned_run(desk: Desk, seed: Seed) -> None:
    assert begun(desk) == 1  # the other repository is not read yet
    [run] = listed(desk)["runs"]
    assert (run["night"], run["started_by"], run["state"]) == ("2027-01-14", None, "measuring")
    assert run["vms"]["waiting"] == 4
    assert begun(desk) == 0
    stop(desk, run["id"])
    assert begun(desk, NIGHT.replace(hour=3)) == 0  # stopped by hand: not in this night again
    assert begun(desk, NIGHT.replace(day=15)) == 1


def test_a_run_by_hand_holds_the_night_back_until_it_ended(desk: Desk, seed: Seed) -> None:
    [run] = start(desk, CORE)["runs"]
    assert begun(desk) == 0
    stop(desk, run["id"])
    assert begun(desk) == 1


@pytest.mark.parametrize("environment", ["dev", "stg", "local"])
def test_no_other_environment_has_a_night(desk: Desk, seed: Seed, environment: str) -> None:
    assert begun(desk, environment=environment) == 0
    assert listed(desk)["runs"] == []


def test_the_environment_is_the_one_of_production() -> None:
    assert environment_of("https://agent.dfx.swiss") == night.ENVIRONMENT


def test_lists_the_hub_does_not_hold_cost_no_night(desk: Desk, seed: Seed) -> None:
    """A push at that hour: no run starts and fails, the next pass starts it."""
    seed.run("UPDATE hub.core_list SET seen_sha = repeat('f', 40) WHERE list = 'test-results'", {})
    assert begun(desk) == 0
    assert listed(desk)["runs"] == []
    read = "UPDATE hub.core_list SET blob_sha = %(mark)s WHERE list = 'test-results'"
    seed.run(read, {"mark": mark("f" * 40)})
    assert begun(desk) == 1
    assert ended(desk) == ("measuring", None)


def test_every_repository_has_its_own_night(desk: Desk, seed: Seed) -> None:
    [found] = desk.fleet.rows("SELECT id FROM hub.core_repo WHERE alias = 'back'")
    assert begun(desk) == 1
    seed.run("UPDATE hub.core_branch SET head_sha = %(h)s, lists_sha = %(h)s WHERE head_sha IS NULL", {"h": SHA_B})
    for name in LISTS:
        lists(seed, str(found[0]), name)
    assert begun(desk) == 1
    assert {run["alias"] for run in listed(desk)["runs"]} == {None, "back"}


def test_without_a_task_no_night_starts(desk: Desk, seed: Seed) -> None:
    seed.run("UPDATE hub.measuring_setting SET org_id = gen_random_uuid()", {})  # another organization's
    assert begun(desk) == 0


def test_a_repository_beside_it_that_is_not_read_holds_it_back(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    measured = (repositories.Repository(CORE, 2, 30, beside=("alias:back",)),)
    monkeypatch.setattr(repositories, "measured", lambda: measured)
    assert begun(desk) == 0
    seed.run("UPDATE hub.core_branch SET head_sha = %(h)s, lists_sha = %(h)s WHERE head_sha IS NULL", {"h": SHA_B})
    assert begun(desk) == 1


def test_the_hub_runs_it_every_minute() -> None:
    assert [job.interval_seconds for job in jobs.JOBS if job.name == "measuring.night"] == [60.0]


def test_from_a_quarter_to_five_a_run_starts_without_its_lists(desk: Desk, seed: Seed) -> None:
    """So the page shows why that night has no values: the job of the plan ends the run with the reason."""
    seed.run("UPDATE hub.core_list SET seen_sha = repeat('f', 40) WHERE list = 'test-results'", {})
    assert begun(desk, datetime(2027, 1, 14, 3, 44, tzinfo=UTC)) == 0
    assert begun(desk, datetime(2027, 1, 14, 3, 45, tzinfo=UTC)) == 1
    [run] = listed(desk)["runs"]
    assert (run["night"], run["started_by"]) == ("2027-01-14", None)


def test_a_refused_list_holds_the_night_back_and_ends_its_run_at_once(
    desk: Desk, seed: Seed, caplog: pytest.LogCaptureFixture
) -> None:
    """Until then a push may repair the file."""
    seed.run(REFUSED, {})
    with caplog.at_level("INFO", logger="agent_hub.measuring"):
        assert begun(desk, datetime(2027, 1, 14, 3, 44, tzinfo=UTC)) == 0
    assert f"waits: {plan.LISTS_REFUSED}" in caplog.text
    assert listed(desk)["runs"] == []
    assert begun(desk, datetime(2027, 1, 14, 3, 45, tzinfo=UTC)) == 1
    assert ended(desk) == ("failed", plan.LISTS_REFUSED)


@pytest.mark.parametrize(
    ("unread", "beside"),
    [
        ("UPDATE hub.core_branch SET lists_sha = NULL", ()),  # a push the reader has not followed
        ("UPDATE hub.core_list SET failed_at = seen_at", ()),  # lists it could not read
        ("SELECT 1", ("alias:back",)),  # a repository beside it whose develop it never read
    ],
)
def test_a_night_that_cannot_even_start_is_kept_with_its_reason(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch, unread: str, beside: tuple[str, ...]
) -> None:
    monkeypatch.setattr(repositories, "measured", lambda: (repositories.Repository(CORE, 2, 30, beside=beside),))
    seed.run(unread, {})
    late = datetime(2027, 1, 14, 3, 45, tzinfo=UTC)
    assert begun(desk, late.replace(minute=44)) == 0
    assert listed(desk)["runs"] == []
    assert begun(desk, late) == 1
    [run] = listed(desk)["runs"]
    assert (run["night"], run["state"], run["reason"]) == ("2027-01-14", "failed", plan.LISTS_NOT_READ)
    assert begun(desk, late.replace(minute=46)) == 0


def test_a_night_without_any_known_commit_is_named_in_the_log(
    desk: Desk, seed: Seed, caplog: pytest.LogCaptureFixture
) -> None:
    seed.run("UPDATE hub.core_branch SET head_sha = NULL, lists_sha = NULL", {})
    with caplog.at_level("INFO", logger="agent_hub.measuring"):
        assert begun(desk, datetime(2027, 1, 14, 3, 45, tzinfo=UTC)) == 0
    assert listed(desk)["runs"] == []
    [found] = desk.fleet.rows("SELECT id FROM hub.core_repo WHERE alias = 'back'")
    assert f"the night's run of repository {found[0]} waits: {plan.NOT_READ}" in caplog.text


def test_a_run_by_hand_that_came_first_is_joined(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    def held(*_: Any) -> None:
        start(desk, CORE)

    monkeypatch.setattr(plan, "held", held)
    assert begun(desk) == 0
    [run] = listed(desk)["runs"]
    assert run["night"] is None


def test_a_failure_of_one_repository_leaves_the_others_their_night(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    [found] = desk.fleet.rows("SELECT id FROM hub.core_repo WHERE alias = 'back'")
    whole = night._start

    def broken(connection: Any, org_id: Any, repo_id: Any, *rest: Any, **named: Any) -> tuple[bool, str | None]:
        if repo_id == found[0]:
            raise RuntimeError("invented")
        return whole(connection, org_id, repo_id, *rest, **named)

    monkeypatch.setattr(night, "_start", broken)
    assert begun(desk) == 1
