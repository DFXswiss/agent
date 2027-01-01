"""The nights a measured repository got no measuring run (`agent_hub.measuring.nights`, ADR-2852 point 2): each reason
by the path of the code that finds it, the nights the hub was down, and what is no silent night. The answer of the hub
names them page by page."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, NamedTuple
from uuid import UUID

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.measuring import night, nights, observed, plan, repositories
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.measuring.test_night import NIGHT, begun
from tests.platform.hub.measuring.test_routes import CORE, REFUSED, listed, seed, start, stop
from tests.platform.hub.pulls.routes.support import Seed

__all__ = ["seed"]
EVENING = datetime(2027, 1, 13, 19, 0, tzinfo=UTC)
"""The evening before `NIGHT`: the hub opens the night."""
LAST_PASS = datetime(2027, 1, 14, 3, 59, tzinfo=UTC)
"""04:59 in Zurich, the last minute of the window."""
MORNING = datetime(2027, 1, 14, 4, 0, tzinfo=UTC)
"""05:00 in Zurich, when the window has passed."""
DAY = "2027-01-14"
NO_HEAD = "UPDATE hub.core_branch SET head_sha = NULL, lists_sha = NULL"
NO_SETTING = "UPDATE hub.measuring_setting SET org_id = gen_random_uuid()"


@pytest.fixture(autouse=True)
def only_core(seed: Seed, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    measure(monkeypatch, CORE)
    yield
    observed._OF.clear()  # tests share a pool, and one may end with something kept


def measure(monkeypatch: pytest.MonkeyPatch, *keys: str) -> None:
    """These repositories are the measured ones from now on."""
    found = tuple(repositories.Repository(key, 2, 30) for key in keys)
    monkeypatch.setattr(repositories, "measured", lambda: found)


def silent(desk: Desk, **params: Any) -> list[tuple[str, str, str]]:
    return [(row["repo"] or row["alias"], row["night"], row["reason"]) for row in listed(desk, **params)["nights"]]


def kept(desk: Desk) -> list[tuple[Any, ...]]:
    return desk.fleet.rows("SELECT night, waits, reason, closed_at IS NULL FROM hub.measuring_night ORDER BY night")


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        ("2027-01-14T03:59:59", date(2027, 1, 13)),
        ("2027-01-14T04:00:00", date(2027, 1, 14)),
        ("2027-01-14T23:30:00", date(2027, 1, 14)),  # after midnight in Zurich, before the next window
        ("2027-07-14T03:00:00", date(2027, 7, 14)),
    ],
)
def test_a_night_is_over_at_five(moment: str, expected: date) -> None:
    assert night.over(datetime.fromisoformat(moment).replace(tzinfo=UTC)) == expected


@pytest.mark.parametrize(
    ("gap", "reason"),
    [
        (NO_SETTING, plan.NO_TASK),
        (NO_HEAD, plan.NOT_READ),
        ("UPDATE hub.core_list SET blob_sha = NULL, written_at = NULL", plan.LISTS_NOT_READ),
        ("UPDATE hub.core_list SET failed_at = seen_at", plan.LISTS_NOT_READ),
        ("UPDATE hub.core_list SET failed_at = seen_at WHERE list = 'response-times'", plan.LISTS_NOT_READ),
        (REFUSED, plan.LISTS_NOT_READ),  # the table of the nights takes no reason of its own for it
    ],
)
def test_a_night_without_a_run_names_what_the_last_pass_found(desk: Desk, seed: Seed, gap: str, reason: str) -> None:
    begun(desk, EVENING)
    seed.run(gap, {})
    assert begun(desk) == 0
    assert silent(desk) == []  # the window has not passed
    assert begun(desk, MORNING) == 0
    assert silent(desk) == [(CORE, DAY, reason)]


def test_lists_that_change_while_the_pass_reads_them(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pass reads the repository first and then holds its lists: a reader that commits in between moved them."""
    read = plan.repositories

    def before(connection: Any, org_id: UUID, name: str | None = None) -> list[plan.Listed]:
        return [replace(repo, lists=["0" * 40 for _list in repo.lists]) for repo in read(connection, org_id, name)]

    monkeypatch.setattr(plan, "repositories", before)
    assert begun(desk) == 0
    begun(desk, MORNING)
    assert silent(desk) == [(CORE, DAY, plan.LISTS_MOVED)]


def test_a_run_by_hand_that_held_the_whole_night(desk: Desk, seed: Seed) -> None:
    start(desk, CORE)
    assert begun(desk) == 0
    begun(desk, MORNING)
    assert silent(desk) == [(CORE, DAY, nights.RUN_UNDER_WAY)]


def test_a_run_by_hand_that_came_first(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plan, "held", lambda *_: start(desk, CORE) and None)
    assert begun(desk) == 0
    begun(desk, MORNING)
    assert silent(desk) == [(CORE, DAY, nights.RUN_UNDER_WAY)]


def test_a_start_that_failed(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    def held(*_: Any) -> None:
        raise RuntimeError("invented")

    monkeypatch.setattr(plan, "held", held)
    assert begun(desk) == 0
    begun(desk, MORNING)
    assert silent(desk) == [(CORE, DAY, nights.START_FAILED)]


def test_the_last_pass_counts(desk: Desk, seed: Seed) -> None:
    seed.run(NO_HEAD, {})
    begun(desk)
    seed.run(NO_SETTING, {})
    begun(desk, NIGHT.replace(minute=1))
    begun(desk, MORNING)
    assert silent(desk) == [(CORE, DAY, plan.NO_TASK)]


def test_every_night_the_hub_was_down_is_named_when_it_is_back(desk: Desk, seed: Seed) -> None:
    begun(desk, EVENING)
    assert silent(desk) == []
    begun(desk, datetime(2027, 1, 16, 9, 0, tzinfo=UTC))
    days = ["2027-01-16", "2027-01-15", DAY]
    assert silent(desk) == [(CORE, day, nights.NO_PASS) for day in days]
    assert kept(desk)[-1] == (date(2027, 1, 17), None, None, True)


def every(desk: Desk, **order: Any) -> list[tuple[str, str]]:
    """Every night of the answer with its reason, page by page."""
    found: list[tuple[str, str]] = []
    page = listed(desk, **order)
    while True:
        assert len(page["nights"]) <= 10
        found += [(row["night"], row["reason"]) for row in page["nights"]]
        if page["next_nights_before"] is None:
            return found
        page = listed(desk, nights_before=page["next_nights_before"], **order)


def missed(first: int, last: int) -> list[tuple[str, str]]:
    """The nights `first` to `last`, counted from `DAY`, as `every` names missed ones: the newest first."""
    return [((NIGHT.date() + timedelta(days=n)).isoformat(), nights.NO_PASS) for n in range(last, first - 1, -1)]


def noon(after: int, minute: int = 0) -> datetime:
    """The day `after` days after `DAY`, when the window of its night has passed."""
    return datetime(2027, 1, 14, 12, minute, tzinfo=UTC) + timedelta(days=after)


def closed(desk: Desk) -> set[tuple[Any, ...]]:
    """Every closed row as it stands."""
    columns = "id, night, waits, reason, closed_at"
    return set(desk.fleet.rows(f"SELECT {columns} FROM hub.measuring_night WHERE closed_at IS NOT NULL"))


def test_a_closed_night_stays_while_the_nights_before_it_are_added(desk: Desk, seed: Seed) -> None:
    """Two outages: the coming night of the first one closes while its gap is filled, and stays closed."""
    begun(desk, EVENING)
    begun(desk, noon(89))
    assert every(desk) == missed(0, 29)
    assert [row[0] for row in kept(desk) if row[3]] == [noon(30).date(), noon(90).date()]
    before = closed(desk)
    begun(desk, noon(91))
    assert every(desk) == [*missed(90, 90), *missed(0, 59)]
    assert [row[0] for row in kept(desk) if row[3]] == [noon(60).date(), noon(92).date()]
    assert before <= closed(desk)
    before = closed(desk)
    for minute in (1, 2):
        begun(desk, noon(91, minute))
        assert every(desk) == missed(0, 91)
        assert before <= closed(desk)
    assert [row[0] for row in kept(desk) if row[3]] == [noon(92).date()]


def test_an_outage_while_a_gap_is_filled_leaves_no_night_out(desk: Desk, seed: Seed) -> None:
    begun(desk, EVENING)
    begun(desk, noon(89))
    before, counts = closed(desk), []
    for minute in range(5):
        begun(desk, noon(150, minute))
        assert before <= closed(desk)
        before = closed(desk)
        counts.append(len(before))
    assert counts == [61, 91, 121, 151, 151]
    assert every(desk) == missed(0, 150)


def test_a_repository_that_leaves_while_a_gap_is_filled(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The nights added so far stay named, also the marker; back again it goes on with its open night."""
    begun(desk, EVENING)
    begun(desk, noon(89))
    before = closed(desk)
    measure(monkeypatch)
    begun(desk, noon(89, 1))
    assert every(desk) == missed(0, 30)
    assert before <= closed(desk)
    measure(monkeypatch, CORE)
    begun(desk, noon(89, 2))
    begun(desk, noon(90))
    assert every(desk) == [*missed(90, 90), *missed(0, 30)]
    assert kept(desk)[-1] == (noon(91).date(), None, None, True)


def test_the_nights_come_the_oldest_first_on_demand(desk: Desk, seed: Seed) -> None:
    begun(desk, EVENING)
    begun(desk, noon(24))
    assert every(desk, nights_sort="newest") == every(desk) == missed(0, 24)
    assert every(desk, nights_sort="oldest") == missed(0, 24)[::-1]
    assert listed(desk, status=400, nights_sort="reason")["detail"]["pointers"] == ["/nights_sort"]


def test_a_long_outage_is_named_whole_over_bounded_passes(desk: Desk, seed: Seed) -> None:
    begun(desk, EVENING)
    back = datetime(2027, 3, 20, 12, 0, tzinfo=UTC)
    counts = []
    for minute in range(4):
        begun(desk, back.replace(minute=minute))
        counts.append(len(every(desk)))
    assert counts == [nights.PER_PASS, 2 * nights.PER_PASS, 66, 66]
    last = [(date(2027, 3, 20) - timedelta(days=n)).isoformat() for n in range(66)]
    assert last[-1] == DAY
    assert every(desk) == [(day, nights.NO_PASS) for day in last]
    assert [row for row in kept(desk) if row[3]] == [(date(2027, 3, 21), None, None, True)]


def test_a_night_that_passes_while_a_gap_is_filled_keeps_its_own_reason(desk: Desk, seed: Seed) -> None:
    begun(desk, EVENING)
    seed.run(NO_HEAD, {})
    begun(desk, datetime(2027, 3, 20, 3, 30, tzinfo=UTC))  # within the window of the 20th
    for minute in range(3):
        begun(desk, datetime(2027, 3, 20, 4, minute, tzinfo=UTC))
    first, *others = every(desk)
    assert first == ("2027-03-20", plan.NOT_READ)
    assert len(others) == 65
    assert {reason for _day, reason in others} == {nights.NO_PASS}


def test_the_runs_start_though_no_night_can_be_recorded(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    measure(monkeypatch, CORE, "alias:back")  # the lists of the other one are not read yet
    begun(desk, EVENING)

    with unrecorded(monkeypatch):
        assert begun(desk) == 1
    assert caplog.text.count("the nights without a run were not recorded") == 1
    begun(desk, MORNING)  # it writes what the other pass saw
    assert silent(desk) == [("back", DAY, plan.LISTS_NOT_READ)]


@contextmanager
def unrecorded(monkeypatch: pytest.MonkeyPatch, calls: list[str] | None = None) -> Iterator[None]:
    """No pass can record anything meanwhile; `calls` gets a word per attempt."""

    def broken(*_: Any) -> None:
        if calls is not None:
            calls.append("record")
        raise RuntimeError("invented")

    with monkeypatch.context() as patched:
        patched.setattr(nights, "keep", broken)
        yield


def test_the_last_pass_of_a_new_repository_at_a_locked_table_is_not_lost(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(night, "RECORD_WAIT", "10ms")
    seed.run(NO_SETTING, {})
    with transaction(desk.hub.pool) as holder:
        holder.execute("LOCK TABLE hub.measuring_night IN SHARE ROW EXCLUSIVE MODE")
        assert begun(desk, LAST_PASS) == 0
    assert kept(desk) == []
    for minute in (0, 1):
        begun(desk, MORNING.replace(minute=minute))
        assert silent(desk) == [(CORE, DAY, plan.NO_TASK)]
    assert kept(desk)[1:] == [(date(2027, 1, 15), None, None, True)]


def test_a_night_closed_too_early_with_an_unrecorded_run_is_none(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    begun(desk, EVENING)
    seed.run(
        "UPDATE hub.measuring_night SET waits = %(reason)s, reason = %(reason)s, closed_at = %(now)s",
        {"reason": plan.NO_TASK, "now": NIGHT.replace(minute=20)},
    )
    with unrecorded(monkeypatch):
        assert begun(desk, LAST_PASS) == 1
        begun(desk, MORNING)  # nor can the first pass after the window
    assert silent(desk) == [(CORE, DAY, plan.NO_TASK)]
    for minute in (1, 2):
        begun(desk, MORNING.replace(minute=minute))
        assert silent(desk) == []


def test_the_last_reason_counts_though_it_was_not_recorded(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed.run(NO_HEAD, {})
    begun(desk)
    seed.run(NO_SETTING, {})
    with unrecorded(monkeypatch):
        begun(desk, LAST_PASS)
    assert kept(desk) == [(date(2027, 1, 14), plan.NOT_READ, None, True)]
    begun(desk, MORNING)
    assert silent(desk) == [(CORE, DAY, plan.NO_TASK)]


@pytest.mark.parametrize("first", [True, False])
def test_unrecorded_passes_that_saw_a_repository_come_and_leave(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch, first: bool
) -> None:
    seed.run(NO_HEAD, {})
    with unrecorded(monkeypatch):
        for moment, here in ((EVENING, first), (NIGHT, True), (LAST_PASS, False)):
            measure(monkeypatch, *([CORE] if here else []))
            begun(desk, moment)
    begun(desk, MORNING)
    assert silent(desk) == [(CORE, DAY, plan.NOT_READ)]
    assert len(kept(desk)) == 1


@pytest.mark.parametrize(
    ("passes", "since"),
    [
        (((56, True), (57, False), (59, False)), 57),
        (((55, True), (56, False), (57, True), (58, False), (59, False)), 58),  # it was back in between
        (((56, False), (57, False)), 56),  # no kept pass found it
        (((57, False), (58, True)), None),
    ],
)
def test_a_repository_keeps_when_it_left_though_no_pass_could_record_it(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch, passes: tuple[tuple[int, bool], ...], since: int | None
) -> None:
    """The minutes are those before the end of the window; the first pass after it writes what they saw."""
    seed.run(NO_SETTING, {})
    begun(desk, EVENING)
    with unrecorded(monkeypatch):
        for minute, here in passes:
            measure(monkeypatch, *([CORE] if here else []))
            begun(desk, LAST_PASS.replace(minute=minute))
    begun(desk, MORNING)
    left = desk.fleet.rows("SELECT left_at FROM hub.measuring_night WHERE night = %s", PASSED)
    assert left == [(None if since is None else LAST_PASS.replace(minute=since),)]


def written(desk: Desk, seen: observed.Seen) -> list[tuple[Any, ...]]:
    """Every row once this is written, for the first time or again after a commit whose answer was lost."""
    with transaction(desk.hub.pool) as connection:
        seen.write(connection)
    return desk.fleet.rows("SELECT * FROM hub.measuring_night ORDER BY repo_id, night")


def test_a_repeated_record_goes_on_with_a_gap_and_changes_nothing_else(desk: Desk, seed: Seed) -> None:
    begun(desk, EVENING)
    [here] = desk.fleet.rows("SELECT org_id, repo_id FROM hub.measuring_night")
    seen = observed.Seen(noon(89).date())
    seen.add([(here[0], here[1])], [], noon(89))
    before: set[tuple[Any, ...]] = set()
    for reached in (30, 60, None):
        rows = written(desk, seen)
        assert [row[0] for row in kept(desk) if row[3]] == [noon(n).date() for n in (reached, 90) if n is not None]
        assert before <= closed(desk)
        before = closed(desk)
    assert every(desk) == missed(0, 89)
    assert written(desk, seen) == rows


def test_a_repeated_record_of_a_repository_that_left_changes_nothing(desk: Desk, seed: Seed) -> None:
    begun(desk, EVENING)
    [here] = desk.fleet.rows("SELECT org_id, repo_id FROM hub.measuring_night")
    seen = observed.Seen(noon(1).date())
    for minute, found in ((0, [(here[0], here[1])]), (1, []), (2, [])):
        seen.add(found, [], noon(1, minute))
    rows = written(desk, seen)
    left = desk.fleet.rows("SELECT night, left_at FROM hub.measuring_night WHERE closed_at IS NULL")
    assert left == [(noon(2).date(), noon(1, 1))]
    assert written(desk, seen) == rows


def test_the_runs_start_before_what_is_kept_is_written(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    whole, calls = night._start, list[str]()

    def started(*said: Any, **named: Any) -> tuple[bool, str | None]:
        calls.append("start")
        return whole(*said, **named)

    monkeypatch.setattr(night, "_start", started)
    with unrecorded(monkeypatch, calls):
        begun(desk, noon(-2))
        assert begun(desk) == 1
    assert calls == ["record", "start", "record"]  # two nights are kept, and the first that fails ends the pass
    begun(desk, MORNING)
    assert silent(desk) == [(CORE, "2027-01-13", nights.NO_PASS)]


def test_only_so_many_nights_are_kept(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(observed, "KEPT", 2)
    with unrecorded(monkeypatch):
        for day in range(4):
            begun(desk, noon(day))
    dropped = [record.getMessage() for record in caplog.records if "dropped unrecorded" in record.getMessage()]
    assert [DAY in dropped[0], "2027-01-15" in dropped[1], len(dropped)] == [True, True, 2]
    begun(desk, noon(3, 1))
    assert every(desk) == missed(3, 3)  # the passes of the 16th and the 17th were kept
    assert kept(desk)[-1] == (noon(4).date(), None, None, True)


def test_the_runs_start_though_the_table_of_the_nights_is_locked(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(night, "RECORD_WAIT", "10ms")
    with transaction(desk.hub.pool) as holder:
        holder.execute("LOCK TABLE hub.measuring_night IN SHARE ROW EXCLUSIVE MODE")
        assert begun(desk) == 1
    assert kept(desk) == []
    begun(desk, NIGHT.replace(minute=1))
    assert kept(desk) == [(date(2027, 1, 14), None, None, True)]


def test_a_night_with_a_run_is_none_whatever_became_of_it(desk: Desk, seed: Seed) -> None:
    assert begun(desk) == 1
    stop(desk, listed(desk)["runs"][0]["id"])
    begun(desk, MORNING)
    assert silent(desk) == []
    assert kept(desk)[0] == (date(2027, 1, 14), None, None, False)


@pytest.mark.parametrize("here", [True, False])
def test_a_run_that_started_after_all_leaves_no_silent_night(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch, here: bool
) -> None:
    start(desk, CORE)
    assert begun(desk) == 0
    stop(desk, listed(desk)["runs"][0]["id"])
    assert begun(desk, NIGHT.replace(minute=1)) == 1
    if not here:
        measure(monkeypatch)
    begun(desk, MORNING)
    assert silent(desk) == []


@pytest.mark.parametrize("environment", ["dev", "stg", "local"])
def test_an_environment_without_a_night_keeps_none(desk: Desk, seed: Seed, environment: str) -> None:
    for moment in (EVENING, NIGHT, MORNING):
        assert begun(desk, moment, environment) == 0
    assert kept(desk) == []


def test_the_nights_before_the_first_pass_are_not_named(desk: Desk, seed: Seed) -> None:
    begun(desk, MORNING)
    begun(desk, MORNING.replace(minute=1))
    assert silent(desk) == []
    assert kept(desk) == [(date(2027, 1, 15), None, None, True)]


def test_a_repository_that_is_not_measured_has_no_night(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    begun(desk, EVENING)
    measure(monkeypatch)
    begun(desk, EVENING.replace(hour=20))
    begun(desk, MORNING)
    assert kept(desk) == [(date(2027, 1, 14), None, None, False)]
    measure(monkeypatch, CORE)
    begun(desk, MORNING.replace(minute=1))
    assert silent(desk) == []
    assert kept(desk)[1:] == [(date(2027, 1, 15), None, None, True)]


def test_a_repository_that_is_back_before_the_night_has_it(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    begun(desk, EVENING)
    measure(monkeypatch)
    begun(desk, EVENING.replace(hour=20))
    assert kept(desk) == [(date(2027, 1, 14), None, None, True)]
    measure(monkeypatch, CORE)
    begun(desk, EVENING.replace(hour=21))
    assert kept(desk) == [(date(2027, 1, 14), None, None, True)]
    begun(desk, MORNING)
    assert silent(desk) == [(CORE, DAY, nights.NO_PASS)]


@pytest.mark.parametrize(
    ("back", "expected"),
    [
        (EVENING.replace(hour=21), [(CORE, DAY, nights.NO_PASS)]),
        (NIGHT.replace(hour=3, minute=30), [(CORE, DAY, plan.NOT_READ)]),
        (MORNING, []),
        (MORNING.replace(minute=1), []),
    ],
)
def test_only_a_repository_back_before_the_window_ended_has_the_night(
    desk: Desk,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
    back: datetime,
    expected: list[tuple[str, str, str]],
) -> None:
    """It left before the night: whether it was measured in it is kept, not asked when the night closes."""
    seed.run(NO_HEAD, {})
    begun(desk, EVENING)
    measure(monkeypatch)
    begun(desk, EVENING.replace(hour=20))
    if back > NIGHT:
        begun(desk, NIGHT)  # not measured within the window either
    assert silent(desk) == []
    measure(monkeypatch, CORE)
    begun(desk, back)
    assert silent(desk) == []
    for minute in (2, 3):
        begun(desk, MORNING.replace(minute=minute))
        assert silent(desk) == expected
    begun(desk, noon(1))
    assert silent(desk) == [(CORE, "2027-01-15", nights.NO_PASS), *expected]


def test_the_nights_after_a_repository_left_are_not_missed(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It left within the window, after a pass had found a reason, and is back days later without a pass between."""
    seed.run(NO_HEAD, {})
    begun(desk)
    measure(monkeypatch)
    begun(desk, NIGHT.replace(minute=1))
    measure(monkeypatch, CORE)
    for minute in (0, 1):
        begun(desk, noon(3, minute))
        assert silent(desk) == [(CORE, DAY, plan.NOT_READ)]
    assert [row[0] for row in kept(desk) if row[3]] == [noon(4).date()]


def test_a_coming_night_the_hub_before_closed_opens_again(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub before `left_at` closed the coming night of a repository that left, without a reason."""
    begun(desk, EVENING)
    seed.run("UPDATE hub.measuring_night SET closed_at = %(now)s", {"now": EVENING})
    measure(monkeypatch)
    begun(desk, EVENING.replace(hour=20))
    assert kept(desk) == [(date(2027, 1, 14), None, None, False)]
    measure(monkeypatch, CORE)
    begun(desk, EVENING.replace(hour=21))
    assert kept(desk) == [(date(2027, 1, 14), None, None, True)]
    seed.run(NO_SETTING, {})
    begun(desk)
    assert silent(desk) == []
    begun(desk, MORNING)
    assert silent(desk) == [(CORE, DAY, plan.NO_TASK)]


@pytest.mark.parametrize(
    ("setup", "runs", "expected"),
    [
        (None, 1, []),  # it has its run after all
        (NO_HEAD, 0, [(CORE, DAY, plan.NOT_READ)]),  # it waits for something else
    ],
)
def test_a_night_the_hub_before_closed_with_a_reason_within_the_window(
    desk: Desk, seed: Seed, setup: str | None, runs: int, expected: list[tuple[str, str, str]]
) -> None:
    """The hub before `left_at` closed the night of a repository that left at once, with what its last pass found."""
    begun(desk, EVENING)
    seed.run(
        "UPDATE hub.measuring_night SET waits = %(reason)s, reason = %(reason)s, closed_at = %(now)s",
        {"reason": plan.NO_TASK, "now": NIGHT.replace(minute=20)},
    )
    assert silent(desk) == [(CORE, DAY, plan.NO_TASK)]
    if setup is not None:
        seed.run(setup, {})
    assert begun(desk, NIGHT.replace(hour=2)) == runs
    assert silent(desk) == []
    for minute in (0, 1):
        begun(desk, MORNING.replace(minute=minute))
        assert silent(desk) == expected


def test_an_outage_after_a_rollback_leaves_no_night_out(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub before `left_at` closed the row of a repository this one had seen leave, which is back since."""
    begun(desk, EVENING)
    measure(monkeypatch)
    begun(desk, EVENING.replace(hour=20))
    seed.run("UPDATE hub.measuring_night SET closed_at = %(now)s", {"now": EVENING.replace(hour=21)})
    measure(monkeypatch, CORE)
    begun(desk, EVENING.replace(hour=22))
    assert desk.fleet.rows("SELECT closed_at, reason, left_at FROM hub.measuring_night") == [(None, None, None)]
    begun(desk, noon(2))
    assert every(desk) == missed(0, 2)
    assert kept(desk)[-1] == (noon(3).date(), None, None, True)


class Row(NamedTuple):
    """The row of `DAY` as a pass of the job meets it."""

    opened: bool
    waits: str | None = None
    reason: str | None = None
    left: bool = False


AHEAD, PASSED = date(2027, 1, 13), date(2027, 1, 14)
"""The last night whose window has passed, before and after that of `DAY`."""
FOUND = plan.NOT_READ
CLOSED = [
    Row(False, waits, reason, left)
    for waits, reason in ((None, None), (FOUND, None), (FOUND, FOUND), (None, nights.NO_PASS))
    for left in (False, True)
]


def after(desk: Desk, row: Row, over: date, *, here: bool) -> Row:
    """What one pass makes of the row, taken back afterwards."""
    with desk.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        [(org_id, repo_id)] = connection.execute("SELECT org_id, repo_id FROM hub.measuring_night").fetchall()
        connection.execute(
            "UPDATE hub.measuring_night SET waits = %(waits)s, reason = %(reason)s,"
            " closed_at = CASE WHEN %(opened)s THEN NULL ELSE %(now)s::timestamptz END,"
            " left_at = CASE WHEN %(left)s THEN %(now)s::timestamptz END",
            {**row._asdict(), "now": EVENING},
        )
        nights.keep(connection, [(org_id, repo_id)] if here else [], over, MORNING)
        [found] = connection.execute(
            "SELECT closed_at IS NULL, waits, reason, left_at IS NOT NULL FROM hub.measuring_night WHERE night = %s",
            (PASSED,),
        ).fetchall()
    return Row(*found)


def test_a_pass_knows_every_state_of_a_row(desk: Desk, seed: Seed) -> None:
    """The table of ADR-2852, "The rows of the nights", but for the rows about a night without a row, with a run or
    with a later one, which have tests of their own."""
    begun(desk, EVENING)
    for waits in (None, FOUND):
        stays, away = Row(True, waits), Row(True, waits, left=True)
        assert after(desk, stays, AHEAD, here=True) == stays
        assert after(desk, stays, AHEAD, here=False) == away
        assert after(desk, away, AHEAD, here=True) == stays
        assert after(desk, away, AHEAD, here=False) == away
        assert after(desk, stays, PASSED, here=True) == Row(False, waits, waits or nights.NO_PASS)
        assert after(desk, stays, PASSED, here=False) == Row(False, waits, waits)
        for here in (True, False):
            assert after(desk, away, PASSED, here=here) == Row(False, waits, waits, left=True)
    for row in CLOSED:
        assert after(desk, row, AHEAD, here=True) == Row(True, row.waits)
        assert after(desk, row, AHEAD, here=False) == row
        for here in (True, False):
            assert after(desk, row, PASSED, here=here) == row


def test_a_gap_behind_many_nights_that_have_their_row_is_found(desk: Desk, seed: Seed) -> None:
    """The rows after the marker are more than one pass looks for."""
    begun(desk, EVENING)
    seed.run(
        "INSERT INTO hub.measuring_night (id, org_id, repo_id, night, reason, closed_at)"
        " SELECT a.id, org_id, repo_id, night + a.n::integer, 'no_pass', %(now)s"
        " FROM hub.measuring_night, unnest(%(ids)s::uuid[]) WITH ORDINALITY AS a(id, n)",
        {"now": EVENING, "ids": [uuid7() for _night in range(40)]},
    )
    begun(desk, noon(80))
    assert every(desk) == missed(0, 69)
    begun(desk, noon(80, 1))
    assert every(desk) == missed(0, 80)


def test_a_repository_that_left_after_a_pass_of_the_night_keeps_its_reason(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed.run(NO_HEAD, {})
    begun(desk)
    measure(monkeypatch)
    begun(desk, MORNING)
    assert silent(desk) == [(CORE, DAY, plan.NOT_READ)]
    assert len(kept(desk)) == 1


def test_two_repositories_have_their_own_nights(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    measure(monkeypatch, CORE, "alias:back")
    assert begun(desk) == 1  # the lists of the other one are not read yet
    begun(desk, MORNING)
    assert silent(desk) == [("back", DAY, plan.LISTS_NOT_READ)]


def test_the_database_takes_every_reason_and_no_other(desk: Desk, seed: Seed) -> None:
    begun(desk, EVENING)
    for reason in nights.REASONS:
        seed.run("UPDATE hub.measuring_night SET waits = %(reason)s", {"reason": reason})
    begun(desk, MORNING)
    assert silent(desk) == [(CORE, DAY, nights.REASONS[-1])]


def test_an_organization_without_a_setting_is_named(desk: Desk, seed: Seed) -> None:
    seed.run(NO_SETTING, {})
    begun(desk)
    begun(desk, MORNING)
    answer = listed(desk)
    assert answer["setting"] is None
    assert answer["repositories"] == [{"repo": CORE, "alias": None}]
    assert [row["reason"] for row in answer["nights"]] == [plan.NO_TASK]


def test_a_place_that_is_no_id_is_refused_by_its_name(desk: Desk, seed: Seed) -> None:
    assert listed(desk, status=400, nights_before="yesterday")["detail"]["pointers"] == ["/nights_before"]
    assert silent(desk, nights_before="01a2742e-0000-7000-8000-0000000000a1") == []
