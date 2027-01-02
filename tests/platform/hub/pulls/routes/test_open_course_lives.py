"""U-HUB-pull-lives (ADR-1516 section 17, `agent_hub.pulls.lives`): when the pull requests of the counted repositories
were open, read from GitHub (a double in its current answer forms) and kept current from the hub's own rows. Checked:
the pages and the window of a read, one request per page, a failure kept with its repository and tried again, the budget
the core reader keeps, and each case of `merged` and of GitHub's events."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub import github_access
from agent_hub.db.pool import transaction
from agent_hub.pulls import course, frames, lives, shown
from agent_hub.pulls.covered import reader as covered_reader
from agent_hub.pulls.github_app import GitHubAppError, GraphQLAnswer
from agent_hub.pulls.graphql import AnswerInvalid, lives_repository, parse_lives, with_older
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.course_support import CORE, COVERED, Past, Story, tell
from tests.platform.hub.pulls.routes.covered_support import CoveredSeed

NOON = datetime(2026, 11, 21, 12, tzinfo=UTC)


def at(hours: float) -> datetime:
    return NOON + timedelta(hours=hours)


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def story(desk: Desk, key: rsa.RSAPrivateKey) -> Story:
    found = tell(desk, CoveredSeed(desk.hub.pool, desk.scene.org, desk.hub.clock()), key)
    found.count()
    return found


def state(story: Story, name: str) -> tuple[bool, float, str | None]:
    """Whether the repository was read, the seconds until it is read again and its failure."""
    [(read_at, due_at, failure)] = story.desk.fleet.rows(
        "SELECT read_at, due_at, failure FROM hub.pull_life_repo WHERE repo_id = %s", story.repos[name]
    )
    return read_at is not None, (due_at - story.desk.hub.clock()).total_seconds(), failure


def numbers(story: Story, name: str) -> set[int]:
    rows = story.desk.fleet.rows("SELECT number FROM hub.pull_life WHERE repo_id = %s", story.repos[name])
    return {row[0] for row in rows}


# --- a read


def test_a_read_takes_every_page_of_the_window_and_nothing_older(story: Story) -> None:
    story.github.page = 2
    assert story.read() == 2
    day = lives.AGAIN.total_seconds()
    assert (state(story, CORE), state(story, COVERED)) == ((True, day, None), (True, day, None))
    since = story.start - lives.WINDOW
    for name in (CORE, COVERED):
        assert numbers(story, name) == {
            past.number for past in story.pasts if past.repo == name and past.updated >= since
        }
        asked = [given["cursor"] for _, given in story.github.queries if given["name"] == name.partition("/")[2]]
        # each page once, and the first one again for what changed meanwhile
        assert (asked[0], asked[-1], len(set(asked))) == (None, None, len(asked) - 1)
    # nothing is due before the next day
    assert story.read() == 0
    assert story.github.queries == []
    story.later(day)
    story.count()
    assert story.read() == 2


def often(story: Story, *, first: float, step: float) -> Past:
    """A pull request closed and reopened 130 times from `first` hours before the story on."""
    opened = tuple(first - step * index for index in range(131))
    return story.add(CORE, opened, tuple(at - step / 2 for at in opened[:-1]))


def stored(story: Story, past: Past) -> tuple[tuple[datetime, ...], tuple[datetime, ...]]:
    kept = "SELECT opened, closed FROM hub.pull_life WHERE repo_id = %s AND number = %s"
    [(opened, closed)] = story.desk.fleet.rows(kept, story.repos[past.repo], past.number)
    return tuple(opened), tuple(closed)


def test_every_event_of_the_window_is_read_however_many_there_are(story: Story) -> None:
    past = often(story, first=700, step=5)
    assert story.read() == 2
    assert stored(story, past) == (past.opened, past.closed)
    # 260 events: the newest 100 with the list, the others in two requests
    assert [asked["number"] for operation, asked in story.github.queries if operation == "life"] == [past.number] * 2


def test_events_before_the_window_are_not_asked_for(story: Story) -> None:
    past = often(story, first=2000, step=14)
    assert story.read() == 2
    assert [operation for operation, _asked in story.github.queries if operation == "life"] == []
    since = story.start - lives.WINDOW
    opened, closed = stored(story, past)
    assert [time for time in opened if time >= since] == [time for time in past.opened if time >= since]
    assert [time for time in closed if time >= since] == [time for time in past.closed if time >= since]


def test_the_budget_and_the_end_hold_for_the_events_as_well(story: Story, monkeypatch: pytest.MonkeyPatch) -> None:
    often(story, first=700, step=5)
    story.github.repos[COVERED].pulls.clear()
    left = iter((True,))
    with monkeypatch.context() as patch:
        patch.setattr(covered_reader.Budget, "admits", lambda *_asked: next(left, False))
        assert story.read() == 0
    assert state(story, CORE) == (False, 0, None)
    monkeypatch.setattr(lives, "PAGES_MAX", 1)
    assert story.read() == 1
    assert state(story, CORE)[2] == "invalid_answer"
    with pytest.raises(AnswerInvalid):
        with_older(parse_lives(answer())[0][0], GraphQLAnswer({"repository": {"pullRequest": None}}, ()))


def test_a_repository_without_a_pull_request_is_read_with_one_request(story: Story) -> None:
    story.github.repos[CORE].pulls.clear()
    story.github.repos[COVERED].pulls.clear()
    assert story.read() == 2
    assert len(story.github.queries) == 2


def test_a_failed_read_is_kept_and_tried_again_and_holds_no_other(
    story: Story, caplog: pytest.LogCaptureFixture
) -> None:
    story.github.errors[CORE] = "FORBIDDEN"
    with caplog.at_level(logging.WARNING, "agent_hub.pulls"):
        assert story.read() == 1
    retry = lives.RETRY.total_seconds()
    assert state(story, CORE) == (False, retry, "forbidden")
    assert state(story, COVERED)[0]
    assert "failed: forbidden" in caplog.text
    story.github.errors.clear()
    story.later(retry)
    assert story.read() == 1
    assert state(story, CORE)[0::2] == (True, None)


def overtaken(
    story: Story, monkeypatch: pytest.MonkeyPatch, meanwhile: Callable[[lives.Reader], Awaitable[None]], ends: Any
) -> None:
    """The next read of the core repository has its answer, `meanwhile` happens with the reader of another hub, which
    asks later, and only then the first one ends: with its answer, or with `ends`. The other repository is not due."""
    later = {"at": story.desk.hub.clock() + lives.AGAIN, "repo": story.repos[COVERED]}
    story.seed.run("UPDATE hub.pull_life_repo SET due_at = %(at)s WHERE repo_id = %(repo)s", later)
    ask, other = story.reader._page, lives.Reader(story.app, story.scope)

    async def page(*asked: Any) -> Any:
        answered = await ask(*asked)
        story.reader.__dict__.pop("_page")  # the first page alone
        story.desk.hub.clock.advance(5)
        await meanwhile(other)
        if ends is not None:
            raise ends
        return answered

    monkeypatch.setitem(story.reader.__dict__, "_page", page)


@pytest.mark.parametrize(
    "ends", [None, covered_reader.Refused("forbidden"), GitHubAppError("throttled")], ids=["answer", "failure", "hold"]
)
def test_a_read_that_ends_after_one_that_asked_later_changes_nothing(
    story: Story, monkeypatch: pytest.MonkeyPatch, ends: Any
) -> None:
    """Two hubs of a deployment: the older answer, failure or hold neither replaces the newer answer nor tells it."""
    since = story.start - lives.WINDOW  # the older answer names it, as open
    past = next(past for past in story.pasts if past.repo == CORE and past.is_open and past.updated > since)
    told: list[Any] = []
    found: list[Any] = []
    rows = "SELECT * FROM hub.pull_life_repo ORDER BY repo_id"

    async def meanwhile(other: lives.Reader) -> None:
        after = story.change(past, opened=False)
        assert await other.run(story.context) == 1
        assert stored(story, after) == (after.opened, after.closed)
        assert len(told) == 1
        found[:] = after, story.desk.fleet.rows(rows)

    monkeypatch.setattr(frames, "tell", lambda *asked: told.append(asked))
    monkeypatch.setattr(frames, "send", told.append)
    overtaken(story, monkeypatch, meanwhile, ends)
    assert story.read() == 0
    after, kept = found
    assert stored(story, after) == (after.opened, after.closed)
    assert story.desk.fleet.rows(rows) == kept
    assert len(told) == 1


def test_an_answer_after_a_failure_that_asked_later_is_kept_and_so_is_the_failure(
    story: Story, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def meanwhile(other: lives.Reader) -> None:
        story.github.errors[CORE] = "FORBIDDEN"
        assert await other.run(story.context) == 0
        story.github.errors.clear()

    overtaken(story, monkeypatch, meanwhile, None)
    assert story.read() == 1
    assert state(story, CORE) == (True, lives.RETRY.total_seconds(), "forbidden")
    assert numbers(story, CORE) != set()
    story.later(lives.RETRY.total_seconds())
    assert story.read() == 1
    assert state(story, CORE) == (True, lives.AGAIN.total_seconds(), None)


@pytest.mark.parametrize(
    "ends",
    [covered_reader.Refused("not_installed"), GitHubAppError("throttled")],
    ids=["failure", "hold"],
)
def test_a_failure_or_a_hold_after_a_failure_that_asked_later_changes_nothing(
    story: Story, monkeypatch: pytest.MonkeyPatch, ends: Exception
) -> None:
    """The reason and the next try stay those of the newest try, and the pages are told of it once."""
    told: list[Any] = []
    kept: list[Any] = []
    rows = "SELECT * FROM hub.pull_life_repo ORDER BY repo_id"

    async def meanwhile(other: lives.Reader) -> None:
        story.github.errors[CORE] = "FORBIDDEN"
        assert await other.run(story.context) == 0
        kept[:] = story.desk.fleet.rows(rows)

    monkeypatch.setattr(frames, "send", told.append)
    overtaken(story, monkeypatch, meanwhile, ends)
    assert story.read() == 0
    assert state(story, CORE) == (False, lives.RETRY.total_seconds(), "forbidden")
    assert (story.desk.fleet.rows(rows), len(told)) == (kept, 1)
    # a later try that fails replaces it
    story.github.errors[CORE] = "NOT_FOUND"
    story.later(lives.RETRY.total_seconds())
    assert story.read() == 0
    assert (state(story, CORE)[2], len(told)) == ("not_installed", 2)


DAY, RETRY = lives.AGAIN.total_seconds(), lives.RETRY.total_seconds()


@pytest.mark.parametrize(
    ("failed", "ends", "kept", "held", "tells"),
    [
        (True, None, (True, DAY, None), (False, False), 2),
        (True, covered_reader.Refused("forbidden"), (False, RETRY, "forbidden"), (True, False), 2),
        (True, GitHubAppError("throttled"), (False, RETRY - 5, "not_installed"), (True, False), 1),
        (False, None, (True, DAY, None), (False, False), 0),
        (False, covered_reader.Refused("forbidden"), (True, RETRY, "forbidden"), (True, False), 1),
        (False, GitHubAppError("throttled"), (True, DAY - 5, None), (False, False), 0),
    ],
    ids=[
        "answer after a failure",
        "failure after a failure",
        "hold after a failure",
        "answer after an answer",
        "failure after an answer",
        "hold after an answer",
    ],
)
def test_a_read_that_asked_later_counts_after_the_one_before(
    story: Story,
    monkeypatch: pytest.MonkeyPatch,
    *,
    failed: bool,
    ends: Exception | None,
    kept: tuple[bool, float, str | None],
    held: tuple[bool, bool],
    tells: int,
) -> None:
    """The two hubs end in the order they asked: the later answer ends a failure, and the later failure is kept. After
    an answer and in the pause after a failure no read waits, so nothing is said of a hold."""
    later = {"at": story.desk.hub.clock() + lives.AGAIN, "repo": story.repos[COVERED]}
    story.seed.run("UPDATE hub.pull_life_repo SET due_at = %(at)s WHERE repo_id = %(repo)s", later)
    other, ask = lives.Reader(story.app, story.scope), story.reader._page
    told: list[Any] = []
    monkeypatch.setattr(frames, "send", told.append)

    async def both() -> list[int]:
        begun, overtaking, ended = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def first(*asked: Any) -> Any:
            begun.set()
            await overtaking.wait()
            if failed:
                raise covered_reader.Refused("not_installed")
            return await ask(*asked)

        async def second(*asked: Any) -> Any:
            overtaking.set()
            await ended.wait()
            if ends is not None:
                raise ends
            return await ask(*asked)

        async def before() -> int:
            done = await other.run(story.context)
            ended.set()
            return done

        async def after() -> int:
            await begun.wait()
            story.desk.hub.clock.advance(5)
            return await story.reader.run(story.context)

        monkeypatch.setattr(other, "_page", first)
        monkeypatch.setattr(story.reader, "_page", second)
        return list(await asyncio.gather(before(), after()))

    assert asyncio.run(both()) == [int(not failed), int(ends is None)]
    assert state(story, CORE) == kept
    since = "SELECT failed_at IS NOT NULL, held_since IS NOT NULL FROM hub.pull_life_repo WHERE repo_id = %s"
    assert story.desk.fleet.rows(since, story.repos[CORE]) == [held]
    assert len(told) == tells


@pytest.mark.parametrize("known", [True, False], ids=["a failure before", "no failure"])
@pytest.mark.parametrize(
    "ends", [covered_reader.Refused("not_installed"), GitHubAppError("throttled")], ids=["failure", "hold"]
)
def test_a_repository_due_again_while_a_read_waits_for_the_organization_is_read_at_once(
    story: Story, monkeypatch: pytest.MonkeyPatch, ends: Exception, known: bool
) -> None:
    """The course holds the organization when the read ends and makes the repository due again: later than the read
    ended, and before its failure or hold can be stored."""
    if known:
        story.github.errors[CORE] = "FORBIDDEN"
        assert story.read() == 1
        story.github.errors.clear()
        story.due(CORE)
    lock, kept = lives.lock, list[Any]()
    rows = "SELECT * FROM hub.pull_life_repo ORDER BY repo_id"

    async def nothing(_other: lives.Reader) -> None:
        pass

    def counted(_connection: Any, org_id: UUID) -> None:
        monkeypatch.setattr(lives, "lock", lock)  # the first try alone
        story.desk.hub.clock.advance(1)
        story.due(CORE)
        kept[:] = story.desk.fleet.rows(rows)
        raise shown.Contended(str(org_id))

    overtaken(story, monkeypatch, nothing, ends)
    monkeypatch.setattr(lives, "lock", counted)
    assert story.read() == 0
    assert story.desk.fleet.rows(rows) == kept
    assert state(story, CORE) == (False, 0, "forbidden" if known else None)
    assert story.read() == 1
    assert state(story, CORE) == (True, DAY, None)


def counts_again(story: Story) -> None:
    """The core repository counts after it did not for `lives.AWAY`, so its past is not known."""
    now, repo = story.desk.hub.clock(), story.repos[CORE]
    before = {"at": now - lives.AWAY - timedelta(seconds=1), "repo": repo}
    story.seed.run("UPDATE hub.pull_life_repo SET counted_at = %(at)s WHERE repo_id = %(repo)s", before)
    with transaction(story.context.pool) as connection:
        assert lives.note(connection, UUID(str(story.seed.org)), [UUID(repo)], now) == {}


def test_an_answer_keeps_the_hold_of_the_next_read(story: Story, monkeypatch: pytest.MonkeyPatch) -> None:
    """The repository counts again during a read, the budget holds the next one, and then the first is answered."""
    assert story.read() == 2
    story.due(CORE)
    held: list[datetime] = []
    since = "SELECT held_since FROM hub.pull_life_repo WHERE repo_id = %s"

    async def meanwhile(other: lives.Reader) -> None:
        counts_again(story)
        story.desk.hub.clock.advance(1)
        with monkeypatch.context() as patch:
            patch.setattr(covered_reader.Budget, "admits", lambda *_asked: False)
            assert await other.run(story.context) == 0
        held.append(story.desk.hub.clock())

    overtaken(story, monkeypatch, meanwhile, None)
    assert story.read() == 1
    assert state(story, CORE) == (True, -1, None)
    assert story.desk.fleet.rows(since, story.repos[CORE]) == [(held[0],)]
    assert story.read() == 1
    assert state(story, CORE) == (True, DAY, None)
    assert story.desk.fleet.rows(since, story.repos[CORE]) == [(None,)]


def test_the_try_after_a_failure_stays_the_newest_where_the_repository_counts_again(
    story: Story, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is under way then and fails too: the next one comes after the same pause."""
    story.github.errors[CORE] = "FORBIDDEN"
    assert story.read() == 1
    story.github.errors.clear()
    story.later(RETRY)

    async def meanwhile(_other: lives.Reader) -> None:
        counts_again(story)

    overtaken(story, monkeypatch, meanwhile, covered_reader.Refused("not_installed"))
    assert story.read() == 0
    assert state(story, CORE) == (False, RETRY - 5, "not_installed")


def test_an_answer_ends_an_older_failure_whose_next_try_came_due_meanwhile(
    story: Story, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read of the other hub asked a second earlier and failed, and this one took longer than the pause."""
    asked = story.desk.hub.clock()
    failure = {"at": asked, "due": asked + lives.RETRY - timedelta(seconds=1), "repo": story.repos[CORE]}

    async def meanwhile(_other: lives.Reader) -> None:
        story.seed.run(
            "UPDATE hub.pull_life_repo SET failure = 'forbidden', failed_at = %(at)s, due_at = %(due)s"
            " WHERE repo_id = %(repo)s",
            failure,
        )
        story.desk.hub.clock.advance(RETRY)

    overtaken(story, monkeypatch, meanwhile, None)
    assert story.read() == 1
    assert state(story, CORE) == (True, -6, None)
    assert story.read() == 1
    assert state(story, CORE) == (True, DAY, None)


@pytest.mark.parametrize("failed", [True, False], ids=["a later failure", "no failure"])
@pytest.mark.parametrize("taken", [True, False], ids=["another repository took the name", "counts again"])
def test_an_answer_from_before_the_repository_became_due_again_delays_no_read(
    story: Story, monkeypatch: pytest.MonkeyPatch, taken: bool, failed: bool
) -> None:
    """The answer is kept, and the next read comes as it would without it: at once, or with the next try of a failure
    that asked later. Only another repository under the name moves that try. The failure stays said until then."""
    assert story.read() == 2
    story.due(CORE)
    if taken:
        story.github.repos[CORE].github_id = 9999
    repo = story.repos[CORE]

    async def meanwhile(other: lives.Reader) -> None:
        if failed:
            story.github.errors[CORE] = "FORBIDDEN"
            assert await other.run(story.context) == 0
            story.github.errors.clear()
        story.desk.hub.clock.advance(1)
        if not taken:
            counts_again(story)
            return
        story.seed.run("UPDATE hub.core_repo SET github_id = 9999 WHERE id = %(repo)s", {"repo": repo})
        with transaction(story.context.pool) as connection:
            assert lives.note(connection, UUID(str(story.seed.org)), [UUID(repo)], story.desk.hub.clock()) == {}

    overtaken(story, monkeypatch, meanwhile, None)
    assert story.read() == 1
    wait = RETRY - 1 if failed and not taken else 0.0
    assert state(story, CORE) == (True, wait, "forbidden" if failed else None)
    story.later(wait)
    assert story.read() == 1
    assert state(story, CORE) == (True, DAY, None)


@pytest.mark.parametrize("failed", [True, False], ids=["a later failure", "no failure"])
@pytest.mark.parametrize(
    "ends",
    [None, covered_reader.Refused("not_installed"), GitHubAppError("throttled")],
    ids=["answer of the former one", "failure", "hold"],
)
def test_a_read_from_before_another_repository_took_the_name_delays_no_read(
    story: Story, monkeypatch: pytest.MonkeyPatch, ends: Any, failed: bool
) -> None:
    """The new repository is read at once, and a later failure stays said until then."""
    assert story.read() == 2
    story.due(CORE)
    repo, kept = story.repos[CORE], list[Any]()
    rows = "SELECT * FROM hub.pull_life_repo ORDER BY repo_id"

    async def meanwhile(other: lives.Reader) -> None:
        if failed:
            story.github.errors[CORE] = "FORBIDDEN"
            assert await other.run(story.context) == 0
            story.github.errors.clear()
        story.desk.hub.clock.advance(1)
        story.github.repos[CORE].github_id = 9999
        story.seed.run("UPDATE hub.core_repo SET github_id = 9999 WHERE id = %(repo)s", {"repo": repo})
        with transaction(story.context.pool) as connection:
            lives.note(connection, UUID(str(story.seed.org)), [UUID(repo)], story.desk.hub.clock())
        kept[:] = story.desk.fleet.rows(rows)

    overtaken(story, monkeypatch, meanwhile, ends)
    assert story.read() == 0
    assert story.desk.fleet.rows(rows) == kept
    assert state(story, CORE) == (False, 0, "forbidden" if failed else None)
    assert story.read() == 1
    assert state(story, CORE) == (True, lives.AGAIN.total_seconds(), None)


@pytest.mark.parametrize(
    ("ends", "code", "wait"),
    [
        (covered_reader.Refused("forbidden"), "forbidden", lives.RETRY.total_seconds()),
        (GitHubAppError("throttled"), None, 0.0),
    ],
    ids=["failure", "hold"],
)
def test_a_reopening_noted_during_a_read_that_does_not_succeed_is_found_by_the_next_try(
    story: Story, monkeypatch: pytest.MonkeyPatch, ends: Exception, code: str | None, wait: float
) -> None:
    """The failure keeps its pause, and until the next try the hub's own row says since when it is open again."""
    story.complete()
    story.later(60)
    story.due(CORE)
    began = story.desk.hub.clock()
    past = next(past for past in story.pasts if past.kept and not past.is_open and past.repo == CORE)
    found: list[Past] = []

    async def meanwhile(_other: lives.Reader) -> None:
        found.append(story.change(past, opened=True))
        course.run_job(story.context)
        assert stored(story, found[0]) == (found[0].opened, found[0].closed)

    overtaken(story, monkeypatch, meanwhile, ends)
    assert story.read() == 0
    passed = (story.desk.hub.clock() - began).total_seconds()
    assert state(story, CORE) == (True, wait - passed, code)
    story.later(max(wait - passed, 0.0))
    assert story.read() == 1
    assert state(story, CORE) == (True, lives.AGAIN.total_seconds(), None)
    assert stored(story, found[0]) == (found[0].opened, found[0].closed)


def test_an_answer_without_an_end_is_refused(story: Story, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lives, "PAGES_MAX", 1)
    story.github.page = 1
    assert story.read() == 0
    assert state(story, CORE)[2] == "invalid_answer"


def test_the_reader_leaves_the_core_reader_its_budget(story: Story) -> None:
    story.github.remaining = covered_reader.FLOOR - 1
    # the first answer says how little is left, so nothing more is asked
    assert story.read() == 1
    assert len(story.github.queries) <= 2
    assert story.read() == 0
    assert story.github.queries == []


def test_a_hold_of_the_budget_leaves_the_repository_due(story: Story, monkeypatch: pytest.MonkeyPatch) -> None:
    async def held(*_args: Any) -> Any:
        raise GitHubAppError("throttled")

    monkeypatch.setattr(story.reader, "_page", held)
    assert story.read() == 0
    assert state(story, CORE) == (False, 0, None)


def test_the_budget_is_asked_before_every_page(story: Story, monkeypatch: pytest.MonkeyPatch) -> None:
    """A repository of many pages stops where the installation has no point left for it, and is due again."""
    left = iter((True, True))
    monkeypatch.setattr(covered_reader.Budget, "admits", lambda *_asked: next(left, False))
    story.github.page = 1
    assert story.read() == 0
    assert len(story.github.queries) == 2
    [asked] = {name for name in (CORE, COVERED) if name.endswith(f"/{story.github.queries[0][1]['name']}")}
    assert (state(story, asked), numbers(story, asked)) == ((False, 0, None), set())


def test_an_answer_of_another_repository_than_the_hub_s_is_refused(story: Story) -> None:
    story.github.repos[COVERED].github_id = 9999
    assert story.read() == 1
    assert state(story, COVERED) == (False, lives.RETRY.total_seconds(), lives.OTHER)
    assert numbers(story, COVERED) == set()
    # the hub's row names it now, as after the next list of the repositories
    story.seed.run("UPDATE hub.covered_repo SET github_id = 9999 WHERE full_name = %(name)s", {"name": COVERED})
    story.later(lives.RETRY.total_seconds())
    assert story.read() == 1
    assert state(story, COVERED)[0]


def _link(story: Story, past: Past, wg: str, task: str) -> None:
    """A link of the task that names the pull request now."""
    key = {"wg_id": wg, "epoch": 1, "tag": "B" * 42 + "A"}
    now = story.desk.hub.clock()
    story.seed.insert("pr_link", {**key, "task_id": task, "session_id": story.seed.id(), "created_at": now})
    named = {"org_id": story.seed.org, "repo": past.repo, "number": past.number, "source": "device", "named_at": now}
    story.seed.insert("pr_link_pull", {**key, **named})


@pytest.mark.parametrize("source", ["record", "link"])
def test_a_task_of_the_repository_that_had_the_name_before_is_not_taken(story: Story, source: str) -> None:
    """A record or a link names a pull request by the repository's name: one from before the repository took it is of
    the pull request with that number in the repository before (`agent_hub.pulls.covered.store.SINCE`)."""
    linked = source == "link"  # one without a record, of which the story has one
    past = next(past for past in story.pasts if past.repo == COVERED and (past.wg is None) == linked and not past.kept)
    wg = past.wg or str(story.desk.scene.wg)
    task = story.task(wg, past.person or str(story.desk.scene.writer.id))
    if linked:
        _link(story, past, wg, task)

    def owner(taken: timedelta) -> str | None:
        """The stored task when the repository took its name this long after the record or the link."""
        values = {"at": story.desk.hub.clock() + taken, "repo": story.repos[COVERED], "number": past.number}
        story.seed.run("UPDATE hub.covered_repo SET name_taken_at = %(at)s WHERE id = %(repo)s", values)
        story.seed.run("DELETE FROM hub.pull_life WHERE repo_id = %(repo)s", values)
        story.due(COVERED)
        story.read()
        [(found,)] = story.desk.fleet.rows(
            "SELECT task_id::text FROM hub.pull_life WHERE repo_id = %s AND number = %s", values["repo"], past.number
        )
        return None if found is None else str(found)

    assert owner(timedelta(seconds=1)) is None
    assert owner(-timedelta(hours=1)) == task


def test_a_name_taken_between_two_pages_is_refused(story: Story, monkeypatch: pytest.MonkeyPatch) -> None:
    ask, answered = story.reader._page, iter(range(9000, 9100))

    async def page(*asked: Any) -> Any:
        _github_id, *rest = await ask(*asked)
        return next(answered), *rest

    monkeypatch.setattr(story.reader, "_page", page)
    story.github.page = 2
    assert story.read() == 0
    assert state(story, CORE)[2] == lives.OTHER


def test_a_pass_ends_after_its_time(story: Story) -> None:
    times = iter((0.0, 0.0, lives.PASS_LIMIT_SECONDS))
    story.reader.monotonic = lambda: next(times)
    assert story.read() == 1


def test_the_job_makes_one_reader_once_there_is_a_client(story: Story, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lives, "STATE", lives._State())
    client: list[Any] = [None]
    monkeypatch.setattr(github_access, "covered_client_for", lambda _config: client[0])
    monkeypatch.setattr(github_access, "scope_of", lambda _context: story.scope)
    context = SimpleNamespace(config=None, pool=story.context.pool, clock=story.context.clock)
    assert lives.run_job(context) == 0
    client[0] = story.app
    assert lives.run_job(context) == 2
    first = lives.STATE.reader
    assert lives.run_job(context) == 0
    assert lives.STATE.reader is first
    lives.STATE.loop.close()


# --- what the hub's own row adds


KNOWN = lives.Times(at(-50), (at(-50),), ())
ENDED = lives.Times(at(-50), (at(-50),), (at(-20),))
AGAIN = lives.Times(at(-50), (at(-50), at(-5)), (at(-20),))
AT_ONCE = lives.Times(at(-50), (at(-50), at(-20)), (at(-20),))
"""Closed and reopened within one second."""
ENDED_NOW = lives.Times(at(-50), (at(-50),), (at(0),))
"""Closed in the second GitHub was asked in."""
AT_ONCE_NOW = lives.Times(at(-50), (at(-50), at(0)), (at(0),))


@pytest.mark.parametrize(
    ("times", "kept", "found", "again"),
    [
        # a new one, open or ended since
        (None, (at(1), at(1), None), ((at(1),), ()), False),
        (None, (at(1), at(3), at(2)), ((at(1),), (at(2),)), False),
        # an old one nobody touched since before the window
        (None, (at(-900), at(-900), None), ((at(-900),), ()), False),
        # one that had ended before the window: open again, or open again and ended
        (None, (at(-900), at(1), None), ((at(1),), ()), True),
        (None, (at(-900), at(3), at(2)), ((at(2),), (at(2),)), True),
        # a known one stays open, ends, stays ended, opens again and opens and ends again
        (KNOWN, (at(-50), at(1), None), (KNOWN.opened, ()), False),
        (KNOWN, (at(-50), at(1), at(1)), (KNOWN.opened, (at(1),)), False),
        (ENDED, (at(-50), at(-20), at(-20)), (ENDED.opened, ENDED.closed), False),
        (ENDED, (at(-50), at(1), None), ((at(-50), at(1)), ENDED.closed), True),
        (ENDED, (at(-50), at(-10), None), ((at(-50), at(-10)), ENDED.closed), False),
        (ENDED, (at(-50), at(2), at(2)), (ENDED.opened, ENDED.closed), True),
        # one the platform created was known with the time of its registration, and GitHub names the earlier creation
        (KNOWN, (at(-60), at(1), None), ((at(-60),), ()), False),
        (ENDED, (at(-60), at(-20), at(-20)), ((at(-60),), ENDED.closed), False),
        # reopened as GitHub says: the row still names the end before it, hears of it, and ends it
        (AGAIN, (at(-50), at(-20), at(-20)), (AGAIN.opened, AGAIN.closed), False),
        (AGAIN, (at(-50), at(1), None), (AGAIN.opened, AGAIN.closed), False),
        (AGAIN, (at(-50), at(1), at(1)), (AGAIN.opened, (at(-20), at(1))), False),
        # the row is older than GitHub's answer: it had not heard of the end yet
        (ENDED, (at(-50), at(-30), None), (ENDED.opened, ENDED.closed), False),
        # closed and reopened within one second, GitHub first: the row still names the end, and then hears of the other
        (AT_ONCE, (at(-50), at(-20), at(-20)), (AT_ONCE.opened, AT_ONCE.closed), False),
        (AT_ONCE, (at(-50), at(-20), None), (AT_ONCE.opened, AT_ONCE.closed), False),
        # the same, the row first: GitHub was asked in that second, and is asked again
        (ENDED_NOW, (at(-50), at(0), None), (AT_ONCE_NOW.opened, AT_ONCE_NOW.closed), True),
        (AT_ONCE_NOW, (at(-50), at(0), at(0)), (AT_ONCE_NOW.opened, AT_ONCE_NOW.closed), True),
        # asked later GitHub knows more: the row had not heard of the end in the second of its last change
        (ENDED, (at(-50), at(-20), None), (ENDED.opened, ENDED.closed), False),
        # an event in the second of the read may be missing in the answer
        (None, (at(-900), at(0), None), ((at(0),), ()), True),
        (None, (at(0), at(0), None), ((at(0),), ()), False),
        (ENDED, (at(-50), at(0), at(0)), (ENDED.opened, ENDED.closed), True),
    ],
)
def test_the_times_with_what_the_row_says(
    times: lives.Times | None, kept: tuple[datetime, datetime, datetime | None], found: Any, again: bool
) -> None:
    created, updated, ended = kept
    merged, asks = lives.merged(times, lives.Kept(created, updated, ended, None), NOON)
    assert ((merged.opened, merged.closed), asks) == (found, again)
    assert merged.created_at == created


@pytest.mark.parametrize(
    ("times", "kept", "found"),
    [
        (None, (at(-900), at(0), None), ((at(-900),), ())),
        (None, (at(-900), at(0), at(0)), ((at(-900),), (at(0),))),
        (KNOWN, (at(-50), at(0), None), (KNOWN.opened, ())),
        (KNOWN, (at(-60), at(0), at(0)), ((at(-60),), (at(0),))),
        (ENDED, (at(-50), at(-20), at(-20)), (ENDED.opened, ENDED.closed)),
        (ENDED, (at(-50), at(-5), None), (AGAIN.opened, AGAIN.closed)),
        # ended and reopened within one second, with a count of the course between, and ended once more in it
        (ENDED, (at(-50), at(-20), None), (AT_ONCE.opened, AT_ONCE.closed)),
        (AT_ONCE, (at(-50), at(-20), None), (AT_ONCE.opened, AT_ONCE.closed)),
        (AT_ONCE, (at(-50), at(-20), at(-20)), (AT_ONCE.opened, (at(-20), at(-20)))),
        # the times GitHub named while the repository counted as a whole, before the row heard of the last one
        (ENDED, (at(-50), at(-30), None), (AT_ONCE.opened, AT_ONCE.closed)),
        (AGAIN, (at(-50), at(-20), at(-20)), (AGAIN.opened, (at(-20), at(-5)))),
    ],
)
def test_without_github_a_pull_request_is_open_exactly_when_its_row_is(
    times: lives.Times | None, kept: tuple[datetime, datetime, datetime | None], found: Any
) -> None:
    created, updated, ended = kept
    merged, asks = lives.merged(times, lives.Kept(created, updated, ended, None), None)
    assert (merged, asks) == (lives.Times(created, *found), False)
    assert (merged.ended_at is None) == (ended is None)


# --- GitHub's answer


def answer(*events: tuple[str, float], state: str = "OPEN", closed: float | None = None, more: bool = False) -> Any:
    node = {
        "number": 7,
        "title": "Add the export",
        "state": state,
        "createdAt": at(-50).isoformat(),
        "updatedAt": at(0).isoformat(),
        "closedAt": None if closed is None else at(closed).isoformat(),
        "baseRefName": "staging",
        "headRefName": "develop",
        "timelineItems": {
            "pageInfo": {"hasPreviousPage": False, "startCursor": None},
            "nodes": [{"__typename": kind, "createdAt": at(when).isoformat()} for kind, when in events],
        },
    }
    info = {"hasNextPage": more, "endCursor": "next" if more else None}
    data = {"repository": {"databaseId": 4242, "pullRequests": {"pageInfo": info, "nodes": [node]}}}
    return GraphQLAnswer(data, ())


CLOSED, MERGED, REOPENED = "ClosedEvent", "MergedEvent", "ReopenedEvent"


@pytest.mark.parametrize(
    ("events", "present", "closed", "times"),
    [
        ((), "OPEN", None, ((-50,), ())),
        (((MERGED, -5), (CLOSED, -5)), "MERGED", -5, ((-50,), (-5,))),
        # in any order
        (((REOPENED, -10), (CLOSED, -20)), "OPEN", None, ((-50, -10), (-20,))),
        (((CLOSED, -20), (REOPENED, -10), (CLOSED, -5)), "CLOSED", -5, ((-50, -10), (-20, -5))),
        # events cut off or late: the present state decides
        (((REOPENED, -30), (CLOSED, -20)), "OPEN", None, ((-50,), ())),
        (((CLOSED, -20), (REOPENED, -10)), "CLOSED", -5, ((-50, -10), (-20, -5))),
        ((), "CLOSED", -5, ((-50,), (-5,))),
        # the end of one that is not open is the time the hub's own row has as well
        (((CLOSED, -20), (REOPENED, -10), (CLOSED, -7)), "CLOSED", -5, ((-50, -10), (-20, -5))),
    ],
)
def test_the_times_of_githubs_events(events: Any, present: str, closed: float | None, times: Any) -> None:
    [life], cursor = parse_lives(answer(*events, state=present, closed=closed))
    opened, ended = times
    assert life.spans == (tuple(map(at, opened)), tuple(map(at, ended)))
    assert (life.base, life.head) == ("staging", "develop")
    assert (life.number, life.title, life.created_at, life.updated_at, cursor) == (
        *(7, "Add the export", at(-50), at(0)),
        None,
    )


def test_a_page_names_the_next_one_and_a_broken_one_is_refused() -> None:
    assert parse_lives(answer(more=True))[1] == "next"
    assert lives_repository(answer()) == 4242
    with pytest.raises(AnswerInvalid):
        lives_repository(GraphQLAnswer({"repository": {}}, ()))
    with pytest.raises(AnswerInvalid):
        parse_lives(answer(state="CLOSED"))  # ended, and GitHub names no time
