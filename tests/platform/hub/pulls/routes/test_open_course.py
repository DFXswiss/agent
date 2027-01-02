"""U-HUB-open-course (ADR-1516 section 17, contracts/changes/PULLS-COURSE.md): the course of the open pull requests over
time, `GET /v1/orgs/{org}/pulls/open-history` with `form=3`.

Checked here against two other counts, one over the invented pull requests (`Story.expected`), which knows neither the
stored times nor the stored lines, and one over the stored times, tasks and repositories (`Stored`): every point of
every combination of person (the caller, everyone, another one, `none` and `hidden`), age and period, for two callers
who read different workgroups; the last point is the total of `open-counts` for the same filter. A repository that
begins to count, or stops, changes the whole past and leaves no step, and until its past is known the answer is
`building` without a point."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.coordinator import nextstore
from agent_hub.http import limits, timing
from agent_hub.pulls import course, frames, history, lives, persons, shown, signals
from agent_hub.pulls.covered import store as covered_store
from agent_hub.pulls.covered.reader import Budget
from agent_hub.pulls.jobs import JOBS
from agent_hub.sessions.taskstate import LINKS_SIGNAL
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.github_double import FakeRepo
from tests.platform.hub.pulls.routes.bars_support import bar as ask
from tests.platform.hub.pulls.routes.course_support import (
    CORE,
    COVERED,
    FREE,
    HOURS,
    LATER,
    Past,
    Stored,
    Story,
    tell,
)
from tests.platform.hub.pulls.routes.covered_support import CoveredSeed
from tests.platform.hub.pulls.routes.test_pull_overview import count, put

Json = dict[str, Any]
SLOT = timedelta(seconds=history.SLOT_SECONDS)


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def story(desk: Desk, key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch) -> Story:
    monkeypatch.setitem(limits.PER_MINUTE, "session", 100_000)
    return tell(desk, CoveredSeed(desk.hub.pool, desk.scene.org, desk.hub.clock()), key)


def read(story: Story, actor: Any = None, who: str | None = None, days: int = 30, age: str | None = None) -> Json:
    return ask(story.desk, "open-history", actor, person=who, days=str(days), age=age)


def reads(story: Story, actor: Any) -> list[str]:
    """The workgroups the member reads."""
    rows = story.desk.fleet.rows(
        "SELECT wg_id::text FROM hub.wg_access WHERE user_id = %s AND revoked_seq IS NULL", actor.id
    )
    return [row[0] for row in rows]


def points(answer: Json) -> list[tuple[datetime, int]]:
    return [(datetime.fromisoformat(point["at"]), point["open"]) for point in answer["points"]]


def check(
    story: Story, actor: Any, who: str | None, days: int, *, age: str | None, wgs: list[str], stored: Stored
) -> None:
    """The answer, point for point."""
    said = (who, days, age)
    answer = read(story, actor, who, days, age)
    person = str(actor.id) if who == history.MINE else who
    assert answer["counts"] == {"wg": None, "person": person, "age": age}, said
    assert (answer["state"], answer["days"], answer["slot_seconds"]) == ("ready", days, history.SLOT_SECONDS), said
    *before, last = points(answer)
    size = days * 24 * 2
    assert len(before) in (size - 1, size), said
    assert all(later - at == SLOT for (at, _), (later, _) in pairwise(before)), said
    assert timedelta() < last[0] - before[-1][0] <= SLOT, said
    assert [(at, value) for at, value in before if value != story.expected(at, person, age, wgs)] == [], said
    assert [(at, value) for at, value in before if value != stored.count(at, person, age, wgs)] == [], said
    total = ask(story.desk, "open-counts", actor, person=person, age=age)["total"]
    assert last == (datetime.fromisoformat(answer["counted_at"]), total), said
    assert total == story.expected(last[0], person, age, wgs) == stored.count(last[0], person, age, wgs), said


def check_all(story: Story, *actors: Any) -> None:
    """Every combination of person, age and period for each of these callers."""
    scene, stored = story.desk.scene, Stored(story)
    for actor in actors:
        wgs = reads(story, actor)
        [other] = {str(scene.writer.id), str(scene.admin.id)} - {str(actor.id)}
        for who in (None, history.MINE, other, persons.NOBODY, persons.HIDDEN):
            for age in HOURS:
                for days in history.DAYS:
                    check(story, actor, who, days, age=age, wgs=wgs, stored=stored)


def test_every_point_of_every_filter_is_the_count_of_the_pull_requests_open_then(story: Story) -> None:
    story.complete()
    story.later(300)
    story.count()
    check_all(story, story.desk.scene.writer, story.desk.scene.admin)
    # both callers see the same course of everyone, and another one of the same person
    member, admin = story.desk.scene.writer, story.desk.scene.admin
    writer = str(member.id)
    assert read(story, member)["points"] == read(story, admin)["points"]
    assert read(story, member, writer)["points"] != read(story, admin, writer)["points"]
    # one who has no pull request has a line of zeros, not a missing one
    nobody = read(story, admin, str(story.desk.scene.reader.id))
    assert (nobody["state"], {point["open"] for point in nobody["points"]}) == ("ready", {0})


def test_a_new_an_ended_and_a_reopened_one_follow_without_a_request_to_github(story: Story) -> None:
    story.complete()
    story.later(7000)
    story.change(story.pasts[0], opened=False)
    hour_ago = (story.start - story.desk.hub.clock()).total_seconds() / 3600 + 1
    story.add(COVERED, (hour_ago,), whose=(str(story.desk.scene.wg), str(story.desk.scene.writer.id)))
    story.github.queries.clear()
    assert story.count() == 1
    check_all(story, story.desk.scene.writer)
    # reopened: the hub's own row says since when, and GitHub is asked for its times again
    ended = next(past for past in story.pasts if past.kept and not past.is_open and past.repo == CORE)
    story.later(7200)
    story.change(ended, opened=True)
    story.count()
    assert story.github.queries == []
    check_all(story, story.desk.scene.writer)
    assert story.read() == 1
    assert [asked["name"] for _operation, asked in story.github.queries] == ["app"]
    story.count()
    check_all(story, story.desk.scene.writer)


def test_a_reopening_asks_github_at_once(story: Story, monkeypatch: pytest.MonkeyPatch) -> None:
    """KONZEPT E-105: the exact time of the reopening does not wait for the next look of the reader."""
    story.complete()
    woken: list[str] = []
    monkeypatch.setattr(course, "wake", woken.append)
    story.later(60)
    story.change(ended_of(story, CORE), opened=True)
    story.count()
    assert woken == [lives.JOB]


def test_a_release_an_older_hub_stored_without_the_word_is_read_again_at_once(
    story: Story, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hub from before ADR-1516 section 18 stores the times of a pull request GitHub alone names without saying
    whether it is a release: the next pass asks GitHub again, and then no past point counts one. One GitHub names no
    more is asked for once and never again."""
    story.complete()
    story.seed.run("UPDATE hub.pull_life SET release = NULL", {})
    gone = next(past for past in story.pasts if past.flow is None and not past.kept and past.repo == CORE)
    del story.github.repos[CORE].pulls[gone.number]
    woken: list[str] = []
    monkeypatch.setattr(course, "wake", woken.append)
    story.later(60)
    story.count()
    assert woken == [lives.JOB]
    assert story.read() == 2
    story.count()
    check_all(story, story.desk.scene.writer)
    unsaid = "SELECT number FROM hub.pull_life WHERE release IS NULL AND ended_at IS NOT NULL"
    assert story.desk.fleet.rows(unsaid) == []
    woken.clear()
    story.later(60)
    story.count()
    assert (woken, story.read()) == ([], 0)


def ended_of(story: Story, repo: str) -> Past:
    """An ended pull request the hub keeps itself."""
    return next(past for past in story.pasts if past.kept and not past.is_open and past.repo == repo)


def test_a_finished_read_counts_at_once_also_after_a_count_while_github_was_asked(
    story: Story, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read names the time it asked; a count between that and its last page must not hide what it found."""
    story.complete()
    story.later(600)
    past = next(past for past in story.pasts if past.repo == CORE and len(past.closed) == 2)
    found = replace(past, closed=(past.closed[0], past.closed[1] - timedelta(hours=30)))
    story.pasts[story.pasts.index(past)] = found
    story.github.repos[CORE].pulls[past.number] = found.at_github()
    story.due(CORE)
    ask_github = story.reader._page

    async def page(*asked: Any) -> Any:
        answered = await ask_github(*asked)
        story.desk.hub.clock.advance(1)
        course.run_job(story.context)
        return answered

    monkeypatch.setattr(story.reader, "_page", page)
    assert story.read() == 1
    assert course.run_job(story.context) == 1
    check_all(story, story.desk.scene.writer)


def test_another_person_of_a_task_whose_pull_requests_all_ended_counts_with_the_event(
    story: Story, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No figure of the page names these pull requests, so the signal of the task begins the count."""
    scene = story.desk.scene
    wg, reader, admin = str(scene.wg), str(scene.reader.id), str(scene.admin.id)
    story.add(CORE, (200,), (100,), whose=(wg, reader))
    story.add(COVERED, (150,), (50,), whose=(wg, reader), kept=False)
    story.complete()
    task = story.tasks[wg, reader]
    story.assign(task, admin)
    story.pasts = [replace(past, person=admin) if past.person == reader else past for past in story.pasts]
    signals.on_task_links(LINKS_SIGNAL, {"task_id": task})
    assert course.run_job(story.context) == 1
    check_all(story, scene.admin)
    assert "event lost" not in caplog.text
    # without the event the safety net counts it and says so
    story.assign(task, reader)
    assert course.run_job(story.context) == 0
    story.later(course.COUNT_SECONDS)
    assert course.run_job(story.context) == 1
    assert "event lost" not in caplog.text  # the event may still be on its way
    monkeypatch.setattr(course, "TELL_SECONDS", 0.0)
    course.run_job(story.context)
    assert "event lost: the course of organization" in caplog.text


def lost(caplog: pytest.LogCaptureFixture) -> set[str]:
    """The sources of which the log names a lost event."""
    return {source for source in course.SOURCES if f"changed without an event of {source}" in caplog.text}


@pytest.mark.parametrize(
    "told",
    [(), (frames.PAGE,), (course.TASK,), (frames.READ,), (frames.PAGE, course.TASK)],
    ids=["none", "page", "task", "read", "both"],
)
def test_a_change_a_pass_finds_by_itself_is_a_lost_event_unless_one_of_its_source_still_comes(
    story: Story, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, told: tuple[str, ...]
) -> None:
    """The bars and the ended pull requests name another person, and the wakes for both are missing: the pass counts it
    all the same, and says which one is missing, whatever another source told meanwhile."""
    scene, tell_it = story.desk.scene, frames.tell
    wg, writer, admin = str(scene.wg), str(scene.writer.id), str(scene.admin.id)
    story.complete()
    monkeypatch.setattr(frames, "tell", lambda *_asked: None)
    task = story.tasks[wg, writer]
    story.assign(task, admin)
    count(story.desk)
    assert course.run_job(story.context) == 1
    assert "event lost" not in caplog.text
    for source in told:
        if source == course.TASK:
            course.ask(UUID(task))
        else:
            tell_it([UUID(str(story.seed.org))], source)
    course.run_job(story.context)
    monkeypatch.setattr(course, "TELL_SECONDS", 0.0)
    course.run_job(story.context)
    assert lost(caplog) == {frames.PAGE, course.TASK} - set(told)


def test_a_lost_event_is_named_also_where_a_new_slot_begins_with_its_change(
    story: Story, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The time alone changes every line then, and the pass still sees that an ended pull request is another one's."""
    scene = story.desk.scene
    wg, reader, admin = str(scene.wg), str(scene.reader.id), str(scene.admin.id)
    story.add(CORE, (200,), (100,), whose=(wg, reader))
    story.add(COVERED, (150,), (50,), whose=(wg, reader), kept=False)
    story.complete()
    monkeypatch.setattr(course, "TELL_SECONDS", 0.0)
    story.later(history.SLOT_SECONDS)
    assert story.count() == 1
    course.run_job(story.context)
    assert "event lost" not in caplog.text  # a new slot alone is nobody's event
    story.later(history.SLOT_SECONDS)
    story.assign(story.tasks[wg, reader], admin)
    assert story.count() == 1
    course.run_job(story.context)
    assert lost(caplog) == {course.TASK}


@pytest.mark.parametrize("access", ["the same", "another one"])
def test_a_workgroup_that_leaves_the_window_hides_no_changed_access(
    story: Story, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, access: str
) -> None:
    """Its last pull request ended as long ago as the window is, which is the time's doing and nobody's event. An access
    to another workgroup that changed with it and was not told is one."""
    scene = story.desk.scene
    leaving, reader = story.seed.id(), str(scene.reader.id)
    add = "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%(id)s, %(org)s, false, 0)"
    story.seed.run(add, {"id": leaving, "org": story.seed.org})
    grant = (
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq, inherited)"
        " VALUES (%(wg)s, %(user)s, 'read', 0, true)"
    )
    story.seed.run(grant, {"wg": leaving, "user": str(scene.admin.id)})
    window = max(history.DAYS) * 24
    story.add(CORE, (window + 10,), (window - 1,), whose=(leaving, str(scene.writer.id)), kept=False)
    story.complete()
    wgs = "SELECT wgs::text[] FROM hub.pull_course"
    assert leaving in story.desk.fleet.rows(wgs)[0][0]
    monkeypatch.setattr(course, "TELL_SECONDS", 0.0)
    monkeypatch.setattr(frames, "tell", lambda *_asked: None)
    if access == "another one":
        revoke = "UPDATE hub.wg_access SET revoked_seq = granted_seq + 1 WHERE wg_id = %(wg)s AND user_id = %(user)s"
        story.seed.run(revoke, {"wg": str(scene.wg), "user": reader})
    story.later(2 * 3600)
    assert story.count() == 1
    assert leaving not in story.desk.fleet.rows(wgs)[0][0]
    course.run_job(story.context)
    assert lost(caplog) == ({frames.PAGE} if access == "another one" else set())


@pytest.mark.parametrize("held", ["the organization", "a row, by a hub of the release before"])
@pytest.mark.parametrize("job", ["course", "reader"])
def test_the_course_and_the_reader_wait_for_each_other_in_no_statement(
    story: Story, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, job: str, held: str
) -> None:
    """A count holds its rows for seconds: whoever meets it gives its transaction back and tries again."""
    story.complete()
    story.later(60)
    story.change(ended_of(story, CORE), opened=True)
    story.later(history.SLOT_SECONDS)  # a slot holds the reopened one
    count(story.desk)
    story.due(CORE)
    org, tried, take = UUID(str(story.seed.org)), list[int](), lives.lock

    def lock(connection: Any, org_id: UUID) -> None:
        tried.append(1)
        take(connection, org_id)

    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    monkeypatch.setattr(lives, "WAIT_SECONDS", 0.01)
    with story.desk.hub.pool.connection() as other, ThreadPoolExecutor(1) as threads:
        with other.transaction():
            if held == "the organization":
                take(other, org)
            else:
                other.execute(lives.HOLD, (story.repos[CORE],))
            monkeypatch.setattr(lives, "lock", lock)
            if job == "course":
                assert course.run_job(story.context) == 0
                running = None
            else:
                running = threads.submit(timing.owned("job", lives.JOB, story.read))
                wait_until(lambda: len(tried) >= 3)
        assert running is None or running.result(30) == 1
    assert course.run_job(story.context) == 1
    assert "failed" not in caplog.text
    kept = [one.largest for one in figures.snapshot().statements if one.owner == f"job {lives.JOB}"]
    assert bool(kept) is (job == "reader")
    assert all(largest < 0.5 for largest in kept)
    check_all(story, story.desk.scene.writer)


def test_a_read_whose_organization_is_held_all_the_time_stays_due(
    story: Story, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    story.count()
    monkeypatch.setattr(lives, "WAIT_SECONDS", 0.0)
    monkeypatch.setattr(lives, "STORE_TRIES", 2)
    with story.desk.hub.pool.connection() as other, other.transaction():
        lives.lock(other, UUID(str(story.seed.org)))
        assert story.read() == 0
        monkeypatch.setattr(Budget, "admits", lambda *_asked: False)
        assert story.read() == 0
    assert "waits: its organization is being counted" in caplog.text
    assert set(story.desk.fleet.rows("SELECT failure, read_at FROM hub.pull_life_repo")) == {(None, None)}
    monkeypatch.undo()
    assert story.read() == 2


def test_an_end_the_hub_s_row_still_names_after_github_named_the_reopening_ends_nothing(story: Story) -> None:
    """GitHub is read before the hub heard of the reopening: its row names the end before it."""
    story.complete()
    story.later(600)
    ended = ended_of(story, CORE)
    after = story.change(ended, opened=True)
    row = {"repo": story.repos[CORE], "number": after.number, "at": ended.closed[-1], "now": after.updated}
    where = " WHERE repo_id = %(repo)s AND number = %(number)s"
    story.seed.run("UPDATE hub.core_pull SET state = 'closed', closed_at = %(at)s, updated_at = %(at)s" + where, row)
    story.due(CORE)
    assert story.read() == 1
    course.run_job(story.context)
    kept = "SELECT opened, closed FROM hub.pull_life WHERE repo_id = %s AND number = %s"
    [(opened, closed)] = story.desk.fleet.rows(kept, row["repo"], after.number)
    assert (tuple(opened), tuple(closed)) == (after.opened, after.closed)
    story.seed.run("UPDATE hub.core_pull SET state = 'open', closed_at = NULL, updated_at = %(now)s" + where, row)
    story.count()
    check_all(story, story.desk.scene.writer)


def test_the_course_ends_at_the_total_s_own_time_also_across_a_slot(story: Story) -> None:
    """The total is counted before a slot begins and the course after it: no point is newer than the total."""
    story.complete()
    before = read(story)["counted_at"]
    story.later(history.SLOT_SECONDS)
    course.run_job(story.context)
    assert read(story)["counted_at"] == before
    check_all(story, story.desk.scene.writer)
    story.count()
    assert read(story)["counted_at"] != before
    check_all(story, story.desk.scene.writer)
    # a hub of the release before counted a newer slot than the total is of
    story.seed.run("UPDATE hub.pull_course SET ends_at = ends_at + interval '30 minutes'", {})
    assert (read(story)["state"], read(story)["points"]) == ("building", [])
    story.count()
    check_all(story, story.desk.scene.writer)


def test_the_last_point_has_the_time_of_its_total_while_a_repository_is_behind(
    story: Story, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The core repository keeps its count, and the total follows the other one: the last complete check stays named
    beside the figures, and the line ends at the time the total is of."""
    story.complete()
    before = ask(story.desk, "open-counts")["counted_at"]
    monkeypatch.setattr(shown, "_whole", lambda *_asked, **_more: False)
    monkeypatch.setattr(shown, "STALE_SECONDS", 2 * history.SLOT_SECONDS)
    story.later(history.SLOT_SECONDS)
    story.add(COVERED, (-0.25,), whose=(str(story.desk.scene.wg), str(story.desk.scene.writer.id)))
    story.count()
    assert ask(story.desk, "open-counts")["counted_at"] == before
    assert datetime.fromisoformat(read(story)["counted_at"]) - datetime.fromisoformat(before) == SLOT
    check_all(story, story.desk.scene.writer)


def test_the_pass_that_moves_the_total_into_another_slot_begins_its_count(
    story: Story, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Until the slot of the total is counted there is no line, so none has a hole before its last point."""
    story.complete()
    woken: list[str] = []
    monkeypatch.setattr(nextstore, "wake", woken.append)
    count(story.desk)
    assert woken == []
    story.later(history.SLOT_SECONDS)
    count(story.desk)
    assert woken == [frames.COURSE]
    assert (read(story)["state"], read(story)["points"]) == ("building", [])
    course.run_job(story.context)
    check_all(story, story.desk.scene.writer)


def test_a_slot_that_begins_after_the_settlement_is_counted_with_the_next_pass(
    story: Story, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The total is of the slot its settlement was in, not of the one the pass ended in: the pass that moves it begins
    the count."""
    story.complete()
    woken: list[str] = []
    monkeypatch.setattr(nextstore, "wake", woken.append)
    settle = nextstore._settle

    def late(*asked: Any) -> None:
        settle(*asked)
        story.later(history.SLOT_SECONDS)

    with monkeypatch.context() as patch:
        patch.setattr(nextstore, "_settle", late)
        count(story.desk)
    assert (woken, read(story)["state"]) == ([], "ready")
    count(story.desk)
    assert (woken, read(story)["state"]) == ([frames.COURSE], "building")
    course.run_job(story.context)
    check_all(story, story.desk.scene.writer)


def wait_until(reached: Callable[[], bool]) -> None:
    ends = time.monotonic() + 10
    while not reached():
        assert time.monotonic() < ends, "nothing waits"
        time.sleep(0.01)


def test_another_repository_under_the_name_starts_the_past_anew(story: Story) -> None:
    """Nothing of the repository that had the name before counts, neither its stored times nor the hub's rows of it."""
    story.complete()
    story.pasts = [past for past in story.pasts if past.repo == CORE]
    story.github.repos[COVERED] = FakeRepo(github_id=9999)
    new = story.add(COVERED, (200,), (30,), kept=False)
    now = story.desk.hub.clock()
    story.seed.run(covered_store.OTHER, {"org": story.seed.org, "names": [COVERED], "now": now})
    story.seed.run("UPDATE hub.covered_repo SET github_id = 9999 WHERE full_name = %(name)s", {"name": COVERED})
    story.later(shown.AGE_SECONDS + 1)
    story.count()
    assert read(story)["state"] == "building"
    assert story.read() == 1
    story.count()
    check_all(story, story.desk.scene.writer)
    kept = story.desk.fleet.rows("SELECT number FROM hub.pull_life WHERE repo_id = %s", story.repos[COVERED])
    assert kept == [(new.number,)]


def test_a_past_github_does_not_answer_for_is_said_with_its_time(story: Story, sent: list[list[Any]]) -> None:
    story.count()
    assert (read(story)["state"], read(story)["failed_since"]) == ("building", None)
    story.github.errors[CORE] = "FORBIDDEN"
    first = story.desk.hub.clock()
    assert story.read() == 1  # the other repository
    assert sent[-1] == [str(story.seed.org)]  # a page that waits is told
    for _again in range(2):
        story.count()
        answer = read(story)
        assert (answer["state"], answer["points"]) == ("building", [])
        assert timedelta() <= first - datetime.fromisoformat(answer["failed_since"]) < timedelta(milliseconds=1)
        story.later(lives.RETRY.total_seconds())
        story.read()
    story.github.errors.clear()
    story.later(lives.RETRY.total_seconds())
    assert story.read() == 1
    story.count()
    assert (read(story)["state"], read(story)["failed_since"]) == ("ready", None)


@pytest.mark.parametrize("cause", ["failed", "held"])
def test_what_keeps_a_refresh_away_is_said_beside_the_line_until_one_succeeds(
    story: Story, sent: list[list[Any]], monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    """KONZEPT E-101 point 3: the past is known and shown, and its newest read did not succeed."""
    story.complete()
    story.later(60)
    story.count()
    for name in (CORE, COVERED):
        story.due(name)
    other = {"failed": "held", "held": "failed"}[cause]
    assert (read(story)["state"], read(story)[f"{cause}_since"]) == ("ready", None)
    admits, first = Budget.admits, story.desk.hub.clock()
    if cause == "failed":
        story.github.errors |= {CORE: "FORBIDDEN", COVERED: "FORBIDDEN"}
    else:
        monkeypatch.setattr(Budget, "admits", lambda *_asked: False)
    for _again in range(2):
        sent.clear()
        assert story.read() == 0
        answer = read(story)
        assert (answer["state"], answer[f"{other}_since"]) == ("ready", None)
        assert len(answer["points"]) > 1
        assert timedelta() <= first - datetime.fromisoformat(answer[f"{cause}_since"]) < timedelta(milliseconds=1)
        assert bool(sent) is (cause == "failed" or _again == 0)
        story.later(lives.RETRY.total_seconds())
        story.count()
    story.github.errors.clear()
    monkeypatch.setattr(Budget, "admits", admits)
    sent.clear()
    assert story.read() == 2
    assert sent == [[str(story.seed.org)]] * 2  # the pages are told, though their line is the same
    assert (read(story)["state"], read(story)[f"{cause}_since"]) == ("ready", None)


@pytest.mark.parametrize("within", [False, True])
def test_a_past_the_budget_of_github_holds_is_said_with_its_time(
    story: Story, sent: list[list[Any]], monkeypatch: pytest.MonkeyPatch, within: bool
) -> None:
    """Before the first request for a repository, and between two pages of it."""
    story.count()
    assert (read(story)["state"], read(story)["held_since"]) == ("building", None)
    admits = Budget.admits
    left = iter((True,) if within else ())
    monkeypatch.setattr(Budget, "admits", lambda *_asked: next(left, False))
    story.github.page = 1
    first = story.desk.hub.clock()
    sent.clear()
    assert story.read() == 0
    assert sent
    assert all(orgs == [str(story.seed.org)] for orgs in sent)  # a page that waits is told
    sent.clear()
    for _again in range(2):
        answer = read(story)
        assert (answer["state"], answer["points"], answer["failed_since"]) == ("building", [], None)
        assert timedelta() <= first - datetime.fromisoformat(answer["held_since"]) < timedelta(milliseconds=1)
        story.later(lives.PASS_SECONDS)
        assert story.read() == 0
    assert sent == []  # once
    monkeypatch.setattr(Budget, "admits", admits)
    assert story.read() == 2
    story.count()
    assert (read(story)["state"], read(story)["held_since"]) == ("ready", None)
    assert story.desk.fleet.rows("SELECT 1 FROM hub.pull_life_repo WHERE held_since IS NOT NULL") == []


def test_the_past_of_a_pull_request_counts_for_the_person_responsible_today(story: Story) -> None:
    story.complete()
    writer, admin = str(story.desk.scene.writer.id), str(story.desk.scene.admin.id)
    for task in story.tasks.values():
        story.assign(task, admin)
    assert story.count() == 1  # with the figures, and not only once the count is `COUNT_SECONDS` old
    story.later(shown.AGE_SECONDS + 1)
    story.count()  # the covered ones, whose rows are worked out again after `shown.AGE_SECONDS`
    everyone, theirs = (points(read(story, story.desk.scene.admin, who)) for who in (None, admin))
    nobody = points(read(story, story.desk.scene.admin, persons.NOBODY))
    assert [value for _, value in everyone] == [
        mine + none for (_, mine), (_, none) in zip(theirs, nobody, strict=True)
    ]
    assert {value for _, value in points(read(story, story.desk.scene.admin, writer))} == {0}


def test_a_new_repository_counts_in_the_whole_past_and_until_then_there_is_no_line(story: Story) -> None:
    story.complete()
    before = points(read(story))
    story.add_repo(LATER, covered=True)
    story.add(LATER, (640,), (4,), kept=False)
    story.add(LATER, (320,))
    # the page counts it at once, so the line of before is not the page's any more
    count(story.desk)
    building = read(story)
    assert (building["state"], building["points"]) == ("building", [])
    assert course.run_job(story.context) == 1
    assert course.run_job(story.context) == 0  # said once
    assert read(story)["state"] == "building"
    assert story.read() == 1
    assert story.count() == 1
    check_all(story, story.desk.scene.writer)
    # the new repository's pull requests stand in the past as well: no step where it began to count
    after = points(read(story))
    assert sum(value for _, value in after) > sum(value for _, value in before)
    last, now = after[-2][1], after[-1][1]
    assert now - last == story.expected(after[-1][0], None, None, ()) - story.expected(after[-2][0], None, None, ())


def test_a_repository_that_stops_counting_leaves_the_past_and_is_read_again_when_it_returns(story: Story) -> None:
    story.complete()
    kept = list(story.pasts)
    change = "UPDATE hub.covered_repo SET state = %(state)s WHERE full_name = %(name)s"
    story.seed.run(change, {"state": "archived", "name": COVERED})
    story.pasts = [past for past in kept if past.repo == CORE]
    story.later(30)
    story.count()  # its past is known, so nothing has to be read for the smaller set
    check_all(story, story.desk.scene.writer)
    story.later(lives.AWAY.total_seconds() + lives.NOTE_SECONDS)
    story.count()
    story.seed.run(change, {"state": "covered", "name": COVERED})
    story.pasts = kept
    story.count()
    assert read(story)["state"] == "building"
    assert story.read() == 1
    story.count()
    check_all(story, story.desk.scene.writer)


def test_what_the_platform_created_elsewhere_counts_in_the_whole_past(story: Story) -> None:
    """In a repository the hub does not list (ADR-4675): its own pull requests alone, in the past and in the total, with
    no request to GitHub and no line that waits for one; also once the last of them ended."""
    story.complete()
    story.repos[FREE] = story.seed.covered(
        FREE, only_created=True, state="not_installed", read_at=None, reconciled_at=None
    )
    story.github.repos[FREE] = FakeRepo()
    whose = (str(story.desk.scene.wg), str(story.desk.scene.writer.id))
    past = story.add(FREE, (200,), whose=whose)
    story.add(FREE, (300,), (90,))
    story.seed.covered_pull(story.repos[FREE], 99, created_at=story.start - timedelta(hours=400))  # not the platform's
    story.later(course.COUNT_SECONDS)
    assert story.count() == 1
    check_all(story, story.desk.scene.writer)
    story.later(7200)
    past = story.change(past, opened=False)
    story.count()
    check_all(story, story.desk.scene.writer)
    # reopened in the second it ended in, after a count between the two: open again like its row
    story.change(past, opened=True)
    story.later(shown.AGE_SECONDS + 1)
    story.count()
    check_all(story, story.desk.scene.writer)
    assert story.read() == 0
    assert story.github.queries == []


@pytest.mark.parametrize("coordinated", [True, False])
def test_a_core_repository_s_pull_request_counts_once_beside_a_row_of_the_platform(
    story: Story, coordinated: bool
) -> None:
    """Its core rows hold it, also where the hub reads the repository only for the page (ADR-1516 section 2)."""
    change = "UPDATE hub.core_repo SET coordinated = %(coordinated)s WHERE full_name = %(name)s"
    story.seed.run(change, {"coordinated": coordinated, "name": CORE})
    twice = story.seed.covered(CORE, only_created=True, state="not_installed", read_at=None, reconciled_at=None)
    story.seed.covered_pull(twice, 99, platform=True, created_at=story.start - timedelta(hours=400))
    story.complete()
    check_all(story, story.desk.scene.writer)


def test_a_changed_access_shows_no_line_of_the_access_before(story: Story) -> None:
    story.complete()
    kept = "SELECT DISTINCT reach FROM hub.pull_course_line ORDER BY reach"
    before = story.desk.fleet.rows(kept)
    reader, wg = story.desk.scene.reader, str(story.desk.scene.wg)
    writer = str(story.desk.scene.writer.id)
    revoke = "UPDATE hub.wg_access SET revoked_seq = granted_seq + 1 WHERE wg_id = %(wg)s AND user_id = %(user)s"
    story.seed.run(revoke, {"wg": wg, "user": str(reader.id)})
    assert read(story, reader)["state"] == "ready"  # everyone's line names nobody
    for who in (writer, persons.HIDDEN):
        assert (read(story, reader, who)["state"], read(story, reader, who)["points"]) == ("building", [])
    assert story.count() == 1
    wgs = reads(story, reader)
    for who in (writer, persons.HIDDEN):
        check(story, reader, who, 30, age=None, wgs=wgs, stored=Stored(story))
    # the lines of an access nobody has any more go with it
    assert len(story.desk.fleet.rows(kept)) == len(before) + 1
    grant = "UPDATE hub.wg_access SET revoked_seq = NULL WHERE wg_id = %(wg)s AND user_id = %(user)s"
    story.seed.run(grant, {"wg": wg, "user": str(reader.id)})
    assert story.count() == 1
    assert story.desk.fleet.rows(kept) == before


def test_a_course_that_stands_still_or_was_never_counted_is_no_line(story: Story, desk: Desk) -> None:
    assert read(story)["state"] == "building"
    story.complete()
    assert read(story)["state"] == "ready"
    story.later((3 * SLOT).total_seconds())
    count(desk)
    assert (read(story)["state"], read(story)["points"]) == ("building", [])
    story.count()
    assert read(story)["state"] == "ready"


def test_after_a_longer_standstill_of_the_hub_every_past_is_read_again(story: Story, desk: Desk) -> None:
    """Nobody noted that the repositories count for longer than `lives.AWAY`, so the hub may have missed an end."""
    story.complete()
    noted = "SELECT max(counted_at) FROM hub.pull_life_repo"
    [(before,)] = desk.fleet.rows(noted)
    story.later(lives.AWAY.total_seconds() + lives.NOTE_SECONDS)
    story.seed.run("UPDATE hub.pull_life_repo SET counted_at = %(before)s", {"before": before})
    story.count()
    assert read(story)["state"] == "building"
    assert story.read() == 2
    story.count()
    assert read(story)["state"] == "ready"


def test_a_page_without_a_repository_and_a_refused_query(desk: Desk) -> None:
    answer = ask(desk, "open-history", days="7")
    assert answer == {
        "slot_seconds": 1800,
        "days": 7,
        "counts": {"wg": None, "person": None, "age": None},
        "state": "none",
        "counted_at": answer["counted_at"],
        "failed_since": None,
        "held_since": None,
        "points": [],
    }
    for name, value in (("wg", str(desk.scene.wg)), ("person", "nobody"), ("days", "90"), ("form", "4")):
        refused = {"error": "request_invalid", "detail": {"pointers": [f"/{name}"]}}
        assert ask(desk, "open-history", status=400, **{name: value}) == refused


# --- the job


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[list[UUID]]:
    found: list[list[UUID]] = []

    def send(orgs: Iterable[UUID]) -> None:
        found.append(list(orgs))

    monkeypatch.setattr(frames, "send", send)
    return found


def test_a_changed_count_tells_the_course_whatever_the_frame_answers(
    sent: list[list[UUID]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5221. Red before: the organizations told were those `send` answered, so a `send` without an answer
    ended the writer's pass with a `TypeError`. Here they come from an iterator, as text and twice."""
    woken: list[str] = []
    monkeypatch.setattr(frames, "wake", woken.append)
    frames.take()
    org = UUID(int=5221)
    named: list[UUID | str] = [org, str(org)]
    frames.counted(iter(named))
    assert sent == [named]
    assert set(frames.take()) == {(org, frames.PAGE)}
    frames.counted([])
    assert (woken, frames.take()) == ([frames.COURSE], {})


def test_a_pass_tells_the_pages_only_of_another_course(story: Story, sent: list[list[UUID]]) -> None:
    story.complete()
    org = UUID(str(story.seed.org))
    sent.clear()
    assert course.run_job(story.context) == 0
    story.later(course.COUNT_SECONDS)
    assert course.run_job(story.context) == 0  # counted again, and nothing is another
    assert sent == [[], []]
    story.later(history.SLOT_SECONDS)
    assert story.count() == 1  # the next slot
    assert sent[-1] == [org]


def test_an_event_begins_each_pass_and_not_only_the_interval(story: Story, monkeypatch: pytest.MonkeyPatch) -> None:
    """KONZEPT E-105: what the page counts, the past the course lacks and the read of it each wake the next job."""
    woken: list[str] = []
    for module in (course, frames):
        monkeypatch.setattr(module, "wake", woken.append)
    story.add(CORE, (2,))
    count(story.desk)
    assert set(woken) == {frames.COURSE}
    woken.clear()
    course.run_job(story.context)
    assert woken == [lives.JOB]
    woken.clear()
    assert story.read() == 2
    assert woken == [frames.COURSE] * 2
    woken.clear()
    course.run_job(story.context)
    assert (read(story)["state"], woken) == ("ready", [])
    # a pass that changed no figure wakes nothing
    count(story.desk)
    assert woken == []
    # a saved setting changes what the page counts before the next pass
    nextstore.SAVED.take()
    put(story.desk, [CORE, LATER], counted=False)
    woken.clear()
    assert nextstore.settle_saved(story.context) == 1
    assert woken == [frames.COURSE]
    # and so does a next step stored between two passes, which the next pass finds unchanged
    story.add(CORE, (1,))
    woken.clear()
    rows = story.desk.fleet.rows("SELECT id, org_id FROM hub.core_pull WHERE state = 'open'")
    nextstore.store_now(story.context, {row[0]: row[1] for row in rows})
    assert set(woken) == {frames.COURSE}
    assert {job.name for job in JOBS if job.wakeable} >= {lives.JOB, frames.COURSE}


def test_a_pass_leaves_the_course_to_the_hub_that_counts_it(story: Story) -> None:
    story.complete()
    story.later(history.SLOT_SECONDS)
    count(story.desk)
    with story.desk.hub.pool.connection() as other, other.transaction():
        lives.lock(other, UUID(str(story.seed.org)))
        assert course.run_job(story.context) == 0
    assert course.run_job(story.context) == 1


def test_a_pass_that_fails_holds_back_nothing_else(
    story: Story, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(*_args: Any, **_asked: Any) -> course.Built:
        raise ValueError("invented")

    monkeypatch.setattr(course, "build", fail)
    assert course.run_job(story.context) == 0
    assert "pulls.course: the pass of organization" in caplog.text


def test_a_page_whose_repositories_have_no_current_count_has_nothing_to_count(story: Story) -> None:
    story.desk.hub.clock.advance(100_000)
    assert story.count() == 0
    assert story.desk.fleet.rows("SELECT count(*) FROM hub.pull_course") == [(0,)]
