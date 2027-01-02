"""The reader of the covered repositories (ADR-4518, `agent_hub.pulls.covered.reader` and what `store` keeps of a read),
on a real PostgreSQL with GitHub as a double in its current answer forms: the full state of every open pull request, the
lanes, one read per pull request and minute, and the budget that never holds the core reader back."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from psycopg.types.json import Jsonb

from agent_doubles.github import webhooks
from agent_doubles.github.repos import Pull, Repo
from agent_hub import features, github_access
from agent_hub.pulls import review_source, shown
from agent_hub.pulls import store as core_store
from agent_hub.pulls.covered import created, delivery, reader, repos, store
from agent_hub.pulls.github_app import AppCredentials, GitHubApp, GitHubAppError, RateGuard
from agent_hub.records import outside
from tests.platform.fixtures.a38_review_comments import generate as comments
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.pulls.covered.support import HOME, ORG, World, fact
from tests.platform.hub.pulls.github_double import FakePull, FakeRepo, GitHub, check_run, comment, status

NAME = "second-org/app"
QUIET = "second-org/quiet"
REVIEWED = comments.HEAD
STATE = (
    "state, draft, ci, mergeable, mergeable_current, merge_ready, review1_result, review1_on_head, review2_result,"
    " review2_on_head"
)


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(autouse=True)
def no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(core_store, "review2_model", lambda repo, base: None)


def reviewed(run: int, head: str = REVIEWED, at: str = "2026-11-21T11:10:00Z", ident: int | None = None) -> Any:
    body = comments.comment(comments.payload(comments.SECOND if run == 2 else comments.FIRST, head=head))
    return comment(ident or 100 + run, body, at=at)


def ready(number: int = 11, **change: Any) -> FakePull:
    values: dict[str, Any] = {
        "base": "main",
        "contexts": [check_run("test", 2), status("lint")],
        "comments": [reviewed(1), reviewed(2), comment(109, "Looks fine.")],
    }
    return FakePull(number, REVIEWED, **{**values, **change})


class Scene:
    """The covered world with the reader of this process and its GitHub double."""

    def __init__(self, world: World, key: rsa.RSAPrivateKey) -> None:
        self.world = world
        self.github = GitHub()
        self.github.repos = {
            NAME: FakeRepo(github_id=71, private=True, pulls={11: ready()}),
            QUIET: FakeRepo(github_id=72),
        }
        world.hook("second-org")
        world.reach(NAME, QUIET)
        world.pass_()
        world.writer.execute(  # the first one a pass asks for
            "UPDATE hub.covered_repo SET due_at = due_at - interval '1 second' WHERE full_name = %s", (NAME,)
        )
        self.credentials = AppCredentials(app_id=42, installation_id=77, key=key)
        assert world.scope is not None
        self.reader = reader.Reader(self.app(self.github.transport()), world.scope)

    def app(self, transport: httpx.MockTransport) -> GitHubApp:
        """A read client of the installation with the clock of the world."""
        now, url = (lambda: self.world.clock().timestamp()), "https://api.github.test"
        return GitHubApp(self.credentials, transport=transport, clock=now, api_url=url)

    def run(self, seconds: float = 0) -> int:
        self.world.clock.advance(seconds)
        self.github.queries.clear()
        return asyncio.run(self.reader.run(self.world.context))

    def asked(self) -> list[tuple[str, str, int | None]]:
        """What the last pass asked GitHub for: the operation, the repository's name and the number."""
        return [(operation, given["name"], given.get("number")) for operation, given in self.github.queries]

    def lane(self, name: str = NAME) -> tuple[int, float, bool]:
        """The interval, the seconds to the next reconciliation and whether one is complete."""
        interval, due, done = self.world.one(
            "SELECT interval_seconds, due_at, reconciled_at IS NOT NULL FROM hub.covered_repo WHERE full_name = %s",
            name,
        )
        return interval, (due - self.world.clock()).total_seconds(), done

    def failure(self, name: str = NAME) -> Any:
        return self.world.one("SELECT state, read_error, read_failure FROM hub.covered_repo WHERE full_name = %s", name)

    def due(self, number: int = 11) -> float | None:
        (at,) = self.world.pull(number, "due_at")
        return None if at is None else (at - self.world.clock()).total_seconds()


@pytest.fixture
def scene(world: World, key: rsa.RSAPrivateKey) -> Scene:
    return Scene(world, key)


# --- the full state


def test_a_first_pass_stores_every_open_pull_request_with_its_full_state(scene: Scene) -> None:
    assert dict(scene.world.countable()) == {NAME: False, QUIET: False}
    assert scene.run() == 3
    assert scene.asked() == [("reconcile", "app", None), ("reconcile", "quiet", None), ("pull", "app", 11)]
    assert scene.world.pull(11, STATE) == (
        *("open", False, "success", "clean", True, True),
        *("no_defect", True, "no_defect", True),
    )
    assert scene.world.pull(11, "rollup, comments, read_at, asked_at, due_at") == (
        "SUCCESS",
        3,
        scene.world.clock(),
        scene.world.clock(),
        None,
    )
    assert dict(scene.world.countable()) == {NAME: True, QUIET: True}
    facts = "SELECT github_id, private, default_branch FROM hub.covered_repo WHERE full_name = %s"
    assert scene.world.one(facts, NAME) == (71, True, "main")
    assert (scene.lane(), scene.lane(QUIET)) == ((300, 300, True), (1800, 1800, True))
    assert scene.world.one("SELECT count(*) FROM hub.core_pull") == (0,)
    # nothing is due: a pass asks GitHub nothing
    assert scene.run(5) == 0
    assert scene.asked() == []


def test_the_rows_read_like_those_of_the_core_repositories(scene: Scene) -> None:
    """`store.facts` has the column order of `shown.FACTS`: the same function reads both."""
    task = scene.world.task(0x01A273CF)  # the task the title of the pull request names
    scene.run()
    ident = scene.world.pull(11, "id")[0]
    (row,) = store.facts(scene.world.writer, [ident])
    found = shown.facts_of(row)
    assert (found.id, str(found.org), found.number, found.task) == (ident, ORG, 11, task)
    # the hub decides no merge here, so nothing of it holds a clean one
    assert (found.state, found.hold) == ("ready", None)
    assert (found.repo, found.release, found.blockers, found.finished) == (
        scene.world.repo(NAME).id,
        False,
        (),
        True,
    )
    named = [item.name for item in scene.world.writer.execute(shown.FACTS, core_params(ident)).description or []]
    ours = [item.name for item in scene.world.writer.execute(store.FACTS, {"ids": [ident]}).description or []]
    assert ours == named


def core_params(ident: UUID) -> dict[str, Any]:
    return {"ids": [ident], **review_source.params(False)}


def test_a_pull_request_of_several_pages_is_read_whole(scene: Scene) -> None:
    scene.github.page = 1
    scene.github.repos[NAME].pulls |= {12: ready(12, contexts=[], rollup=None, draft=True), 13: ready(13)}
    scene.github.repos[NAME].pulls[13].contexts = [check_run("test", 2), check_run("lint", 3, conclusion="FAILURE")]
    scene.run()
    assert [asked[0] for asked in scene.asked()].count("reconcile") == 4
    assert scene.world.pull(11, "ci, review1_result, review2_result") == ("success", "no_defect", "no_defect")
    assert scene.world.pull(12, "ci, rollup, draft, merge_ready") == ("none", None, True, False)
    assert scene.world.pull(13, "ci") == ("failure",)
    assert scene.lane()[2]


def test_the_count_waits_until_every_new_pull_request_is_read(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reader, "NEW_MAX", 1)
    scene.github.repos[NAME].pulls[12] = ready(12)
    scene.run()
    assert not dict(scene.world.countable())[NAME]
    assert [ident.numbers for ident in scene.reader.waiting.values()] == [{12}]
    scene.run(5)
    assert scene.asked() == [("pull", "app", 12)]  # the pages are not asked again
    assert scene.reader.waiting == {}
    assert dict(scene.world.countable())[NAME]


def test_the_reader_stores_what_is_outside_the_figures_in_the_pass_that_changed_it(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #4615: only the job `pulls.covered_repos` stored that row, every 60 s, so an answer named a repository
    pending that the same answer counted. Red before: both still pending after the pass that read them completely."""
    org = UUID(ORG)
    assert shown.outside(scene.world.writer, org, True)["pending_total"] == 2  # as the other job stored it
    scene.run()
    assert dict(scene.world.countable()) == {NAME: True, QUIET: True}
    found = shown.outside(scene.world.writer, org, True)
    assert (found["pending_total"], found["pending"]) == (0, [])
    # a pass that changes no such state runs no statement for the row, and the next reconciliation stores it again
    stored: list[UUID] = []
    keep = shown.keep_outside

    def counted(connection: Any, ident: UUID) -> None:
        stored.append(ident)
        keep(connection, ident)

    monkeypatch.setattr(shown, "keep_outside", counted)
    assert scene.run(5) == 0
    assert stored == []
    scene.run(300)
    assert stored == [org]


# --- what a reconciliation finds


def test_the_reconciliation_finds_what_no_delivery_told(scene: Scene) -> None:
    pulls = scene.github.repos[NAME].pulls
    pulls[12] = ready(12)
    scene.run()
    assert scene.run(300) == 1  # nothing changed: the page alone
    assert scene.asked() == [("reconcile", "app", None)]
    pulls[11].rollup, pulls[11].contexts = "FAILURE", [check_run("test", 4, conclusion="FAILURE")]
    pulls[12].state, pulls[12].merged, pulls[12].merged_at = "MERGED", True, "2026-11-21T12:04:00Z"
    pulls[12].closed_at = pulls[12].merged_at
    scene.run(300)
    assert sorted(scene.asked(), key=str) == [("pull", "app", 11), ("pull", "app", 12), ("reconcile", "app", None)]
    assert scene.world.pull(11, "ci, merge_ready") == ("failure", False)
    assert scene.world.pull(12, "state, due_at") == ("merged", None)
    # one that GitHub has no more
    del pulls[11]
    scene.run(300)
    assert scene.world.pull(11, "state, closed_at, merge_ready, due_at") == ("closed", scene.world.clock(), False, None)
    assert scene.lane()[0] == 1800


def test_a_merge_state_github_still_works_out_keeps_the_last_one(scene: Scene) -> None:
    scene.run()
    pull = scene.github.repos[NAME].pulls[11]
    pull.mergeable = "UNKNOWN"
    scene.run(300)  # says nothing, so it alone asks for no read
    assert scene.asked() == [("reconcile", "app", None)]
    store.mark(scene.world.writer, scene.world.repo(NAME), [11], scene.world.clock())
    scene.run()
    assert scene.world.pull(11, "mergeable, mergeable_current, merge_ready") == ("clean", False, False)
    assert scene.due() == 60
    scene.run(60)
    assert scene.asked() == [("pull", "app", 11)]
    assert scene.due() == 300
    pull.mergeable = "CONFLICTING"
    scene.run(300)
    assert scene.world.pull(11, "mergeable, mergeable_current, due_at") == ("conflict", True, None)


def test_a_delivery_during_a_read_makes_it_due_again(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    scene.run()
    repo, asks = scene.world.repo(NAME), scene.reader._pull

    async def meanwhile(asked: store.Repo, number: int) -> Any:
        store.mark(scene.world.writer, repo, [number], scene.world.clock())
        return await asks(asked, number)

    monkeypatch.setattr(scene.reader, "_pull", meanwhile)
    scene.world.clock.advance(100)
    store.mark(scene.world.writer, repo, [11], scene.world.clock())
    scene.run()
    assert scene.due() == 60


def delivered(
    scene: Scene,
    action: str,
    *,
    head: str = REVIEWED,
    number: int = 11,
    at: int | None = None,
    connection: Any = None,
    **change: Any,
) -> None:
    """GitHub delivers a `pull_request` event of `number` now, as the double sends it; `at` is the second it names as
    `updated_at`, the present one without it. In a transaction of its own, or in the one of `connection`."""
    github = Repo("Second-Org", "App", 71, 71, "Organization", True, "main", None, 0)  # 71: as the row keeps it
    github.refs |= {"refs/heads/feat/invented": head, "refs/heads/main": "d" * 40}
    values: dict[str, Any] = {
        "number": number,
        "id": 1200 + number,
        "title": scene.github.repos[NAME].pulls[number].title,
        "body": None,
        "head": "feat/invented",
        "base": "main",
        "draft": False,
        "state": "open",
        "user": "dev-one",
        "created": 1000,
    }
    at = int(scene.world.clock().timestamp()) if at is None else at
    payload = webhooks.pull_request(github, Pull(**{**values, **change}), action, at)
    if connection is not None:
        delivery.from_delivery(connection, "pull_request", payload, scene.world.clock())
        return
    with scene.world.writer.transaction():
        delivery.from_delivery(scene.world.writer, "pull_request", payload, scene.world.clock())


def during_the_read(scene: Scene, monkeypatch: pytest.MonkeyPatch, arrives: Any, *, gone: bool = False) -> None:
    """GitHub answers the next full read of number 11 as it was asked, and `arrives` happens before the answer is
    stored; with `gone` the answer is that GitHub has no such pull request. Every later read is as before."""
    asks = scene.reader._pull

    async def meanwhile(asked: store.Repo, number: int) -> Any:
        monkeypatch.setattr(scene.reader, "_pull", asks)
        answer = await asks(asked, number)
        arrives()
        return None if gone else answer

    monkeypatch.setattr(scene.reader, "_pull", meanwhile)
    store.mark(scene.world.writer, scene.world.repo(NAME), [11], scene.world.clock())
    scene.run(60)


def test_a_read_does_not_reopen_what_a_delivery_closed_meanwhile(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of #4518: the answer of a full read was written over whatever the row held. Red before: `open` again."""
    scene.run()
    scene.world.clock.advance(60)
    at = int((scene.world.clock() + timedelta(seconds=60)).timestamp())
    during_the_read(scene, monkeypatch, lambda: delivered(scene, "closed", state="closed", closed=at))
    assert scene.world.pull(11, "state, due_at, merge_ready") == ("closed", None, False)
    assert scene.failure() == ("covered", None, None)
    # the next reconciliation lists it as GitHub has it by then
    del scene.github.repos[NAME].pulls[11]
    scene.run(300)
    assert scene.world.pull(11, "state") == ("closed",)
    assert dict(scene.world.countable())[NAME]


def test_a_read_does_not_take_back_a_head_a_delivery_brought_meanwhile(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the old head with its checks and reviews, shown as ready, until the next read."""
    scene.run()
    scene.world.clock.advance(60)
    newer = comments.OTHER
    during_the_read(scene, monkeypatch, lambda: delivered(scene, "synchronize", head=newer))
    assert scene.world.pull(11, "head_sha, ci, mergeable, mergeable_current, merge_ready") == (
        *(newer, "none", None),
        *(False, False),
    )
    assert scene.due() == 60  # the read the delivery asked for
    assert scene.world.pull(11, "asked_at") == (scene.world.clock(),)
    # GitHub answers the new head
    pull = scene.github.repos[NAME].pulls[11]
    pull.head_sha, pull.updated = newer, "2026-11-21T12:30:00Z"
    scene.run(60)
    assert scene.asked() == [("pull", "app", 11)]
    assert scene.world.pull(11, "head_sha, ci, mergeable_current, review1_on_head") == (newer, "success", True, False)


def test_a_pull_request_github_no_longer_finds_stays_when_a_delivery_came_meanwhile(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard of the stale write holds for the answer "no such pull request" as well."""
    scene.run()
    scene.world.clock.advance(60)
    during_the_read(scene, monkeypatch, lambda: delivered(scene, "synchronize", head=comments.OTHER), gone=True)
    assert scene.world.pull(11, "state, head_sha") == ("open", comments.OTHER)
    assert scene.due() == 60
    # nothing came during the next read, which GitHub answers the same way: it is closed
    del scene.github.repos[NAME].pulls[11]
    scene.run(60)
    assert scene.world.pull(11, "state, due_at") == ("closed", None)


def answered_second(scene: Scene, number: int = 11) -> int:
    """The second GitHub's answers name as `updated_at` of the pull request: a delivery of that second is neither older
    nor newer than the answer by it, as GitHub's times have the precision of a second."""
    return int(datetime.fromisoformat(scene.github.repos[NAME].pulls[number].updated).timestamp())


def test_a_close_of_the_same_second_as_the_answer_is_not_reopened(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4615: an answer with the `updated_at` of the stored row counted as no older, so a close delivered
    while GitHub answered, in the second the answer names, was written over. Red before: `open` again and no read due,
    until the next reconciliation."""
    scene.run()
    scene.world.clock.advance(60)
    at = answered_second(scene)
    assert scene.world.pull(11, "updated_at, generation") == (datetime.fromtimestamp(at, UTC), 0)
    during_the_read(scene, monkeypatch, lambda: delivered(scene, "closed", at=at, state="closed", closed=at))
    assert scene.world.pull(11, "state, due_at, merge_ready") == ("closed", None, False)
    assert scene.world.pull(11, "generation") > (0,)  # the delivery's turn
    assert scene.world.pull(11, "updated_at") == (datetime.fromtimestamp(at, UTC),)
    assert scene.failure() == ("covered", None, None)


def test_a_head_of_the_same_second_as_the_answer_is_not_taken_back(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same for a new head a delivery brought in the second the answer names. Red before: the old head with its
    checks and reviews, shown as ready."""
    scene.run()
    scene.world.clock.advance(60)
    at, newer = answered_second(scene), comments.OTHER
    during_the_read(scene, monkeypatch, lambda: delivered(scene, "synchronize", at=at, head=newer))
    assert scene.world.pull(11, "head_sha, ci, mergeable, mergeable_current, merge_ready") == (
        *(newer, "none", None),
        *(False, False),
    )
    (turn,) = scene.world.pull(11, "generation")
    assert turn > 0  # the delivery's turn
    assert scene.due() == 60  # the read is tried again, a minute after GitHub was asked
    # GitHub answers the new head, still in that second: nothing came since this read was claimed, so it is written
    scene.github.repos[NAME].pulls[11].head_sha = newer
    scene.run(60)
    assert scene.asked() == [("pull", "app", 11)]
    assert scene.world.pull(11, "head_sha, ci, mergeable_current, generation") == (newer, "success", True, turn)
    assert scene.world.pull(11, "updated_at") == (datetime.fromtimestamp(at, UTC),)


def test_a_close_during_the_first_read_of_a_pull_request_stays(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub does not hold the pull request yet when its first full read is asked for, and the close comes while
    GitHub answers. Red before: the delivery of a pull request without a row was dropped, and the older answer stored
    it as open, with no read due."""
    scene.run()
    scene.github.repos[NAME].pulls[12] = ready(12)
    asks, at = scene.reader._pull, answered_second(scene, 12)

    async def meanwhile(asked: store.Repo, number: int) -> Any:
        answer = await asks(asked, number)
        if number == 12:
            assert scene.world.one("SELECT count(*) FROM hub.covered_pull WHERE number = 12") == (0,)
            delivered(scene, "closed", number=12, at=at, state="closed", closed=at)
        return answer

    monkeypatch.setattr(scene.reader, "_pull", meanwhile)
    scene.run(300)
    assert ("pull", "app", 12) in scene.asked()
    assert scene.world.pull(12, "state, due_at, read_at") == ("closed", None, None)
    assert scene.world.pull(12, "generation") > (0,)
    assert scene.reader.waiting == {}  # the reconciliation lacks nothing: the pull request is stored, as ended
    assert scene.reader.claims == {}


def test_a_list_does_not_reopen_what_a_delivery_closed_during_the_failed_read(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed read stores what GitHub's list said of a pull request the hub holds as ended (reopened). Not when a
    delivery wrote the row since that read was claimed, also at the same `updated_at`: the list is the older word."""
    world = scene.world
    scene.run()
    repo, at = world.repo(NAME), answered_second(scene)
    delivered(scene, "closed", at=at, state="closed", closed=at)
    listed = reader.from_list(scene.github.repos[NAME].pulls[11].listed())
    assert listed is not None
    with world.writer.transaction():
        claim = store.claim(world.writer, repo, 11, world.clock())
    assert (claim.generation,) == world.pull(11, "generation") > (0,)
    delivered(scene, "closed", at=at, state="closed", closed=at)  # once more, while the read runs and fails
    with world.writer.transaction():
        kept = store.write_unread(world.writer, repo, 11, listed, asked=world.clock(), now=world.clock(), claim=claim)
    assert kept is store.Unread.OVERTAKEN
    assert world.pull(11, "state") == ("closed",)
    assert world.pull(11, "generation") > (claim.generation,)  # a later turn than the claim's
    # nothing came since the claim: the list reopens it, as before
    with world.writer.transaction():
        claim = store.claim(world.writer, repo, 11, world.clock())
        assert store.write_unread(world.writer, repo, 11, listed, asked=world.clock(), now=world.clock(), claim=claim)
    assert world.pull(11, "state") == ("open",)


def test_a_list_does_not_reopen_what_a_delivery_closed_before_the_failed_read_was_claimed(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4657: the list names a new pull request as open, the budget holds its installation before the full
    read is claimed, and the close comes meanwhile, in the very second the list's node names. The claim of the later
    read holds that delivery's `generation` already, so it does not tell that the list is the older word. Red before:
    the failed read stored the list's state, `open` again at the same `updated_at`, and the repository counted it."""
    scene.run()
    scene.github.repos[NAME].pulls[12] = ready(12)
    held, lists = [False], scene.reader._page

    async def then_held(repo: store.Repo, cursor: str | None) -> Any:
        answer = await lists(repo, cursor)
        held[0] = True  # the installation's budget is used up with the list
        return answer

    monkeypatch.setattr(scene.reader, "_page", then_held)
    monkeypatch.setattr(reader.Budget, "admits", lambda self, repo, now: not (held[0] and repo == NAME))
    scene.run(300)
    assert scene.asked() == [("reconcile", "app", None)]
    waiting = scene.reader.waiting[scene.world.repo(NAME).id]
    assert (waiting.numbers, waiting.again) == ({12}, False)
    assert waiting.mark is not None
    assert scene.world.one("SELECT count(*) FROM hub.covered_pull WHERE number = 12") == (0,)
    # GitHub's delivery of the close, with exactly the `updated_at` of the list's node
    at = answered_second(scene, 12)
    node = reader.from_list(waiting.nodes[12])
    assert node is not None
    assert (node.state, node.updated_at) == ("open", datetime.fromtimestamp(at, UTC))
    delivered(scene, "closed", number=12, at=at, state="closed", closed=at)
    (turn,) = scene.world.pull(12, "generation")
    assert turn > waiting.mark  # written after the list was asked for
    # the budget admits the installation again, and the full read fails
    held[0] = False
    broken_reads(scene, 12)
    scene.run(5)
    assert scene.asked() == []  # the double keeps no read it answers broken
    assert scene.world.pull(12, "state, generation, due_at, updated_at") == (
        *("closed", turn),
        *(None, datetime.fromtimestamp(at, UTC)),
    )
    assert scene.world.one("SELECT count(*) FROM hub.covered_pull WHERE state = 'open'") == (1,)  # number 11 alone
    assert (scene.reader.waiting, scene.reader.claims) == ({}, {})
    assert dict(scene.world.countable())[NAME]  # complete: every pull request of the list is stored
    # a fresh comparison is arranged: the repository is due at once, whatever its lane
    assert scene.lane()[1] <= 0
    scene.reader.app = scene.app(scene.github.transport())
    del scene.github.repos[NAME].pulls[12]  # as GitHub has it since the close
    scene.run(5)
    assert scene.asked() == [("reconcile", "app", None)]
    assert scene.world.pull(12, "state, generation") == ("closed", turn)
    assert scene.lane()[1] > 0
    assert scene.reader.waiting == {}


def raced(scene: Scene, monkeypatch: pytest.MonkeyPatch, first: Any, second: Any) -> None:
    """Two first writers of one pull request, each in a transaction of a connection of its own. `first` is stopped right
    after its lookup found no row; `second` then begins and is seen waiting in the database for the first writer's
    place (`store._FIRST`); then `first` goes on, and both end. Synchronized by events and by the database's own list
    of the locks that wait, with no sleep; the bound of 30 seconds only ends a failing test."""
    world, look = scene.world, store.found
    stopped, resume, guard = threading.Event(), threading.Event(), threading.Lock()
    looked: list[int] = []
    errors: list[BaseException] = []

    def stopping(connection: Any, repo: store.Repo, number: int) -> Any:
        before = look(connection, repo, number)
        with guard:
            mine = len(looked)
            looked.append(number)
        if mine == 0:
            assert before is None  # the first writer found nothing
            stopped.set()
            assert resume.wait(30)
        return before

    def own(work: Any) -> threading.Thread:
        def run() -> None:
            try:
                with world.pool.connection() as connection, connection.transaction():
                    work(connection)
            except BaseException as error:
                errors.append(error)
                resume.set()

        return threading.Thread(target=run)

    monkeypatch.setattr(store, "found", stopping)
    one, two = own(first), own(second)
    one.start()
    assert stopped.wait(30)
    two.start()
    waits = "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND NOT granted"
    ends = time.monotonic() + 30
    while world.one(waits) != (1,):  # the second writer has not reached the first one's place yet
        assert time.monotonic() < ends, "the second writer never waited for the first"
        assert two.is_alive(), errors
    resume.set()
    one.join(30)
    two.join(30)
    monkeypatch.setattr(store, "found", look)
    assert not one.is_alive()
    assert not two.is_alive()
    assert errors == []


def first_read(scene: Scene) -> tuple[store.Repo, Any, store.Claim, int]:
    """Number 12, a pull request the hub does not hold yet, of which GitHub answered the first full read: its
    repository, the answer, the read's claim and the second the answer names as `updated_at`."""
    scene.run()
    scene.github.repos[NAME].pulls[12] = ready(12)
    world = scene.world
    repo = world.repo(NAME)
    with world.writer.transaction():
        claim = store.claim(world.writer, repo, 12, world.clock())
    answer = asyncio.run(scene.reader._pull(repo, 12))
    assert answer is not None
    assert world.one("SELECT count(*) FROM hub.covered_pull WHERE number = 12") == (0,)
    return repo, answer, claim, answered_second(scene, 12)


def test_a_first_read_and_a_close_that_both_find_no_row_leave_the_close(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4657 (to-do 01a2c99f-9327-7b03-96c2-28d1f0409a12): a pull request the hub does not hold has no row
    a lookup could hold, so a first full read and the delivery of its close both found nothing, and the read's insert
    then replaced the delivery's row at the unique key with the stale open state and generation 0. A first writer now
    holds the pull request's place, so the two write one after the other. Here the read is first: it is stopped right
    after its lookup found nothing, the close of the very second its answer names waits for it, and then writes over
    the read's row. Red before: the delivery did not wait and wrote first, and the read reopened the row."""
    repo, answer, claim, at = first_read(scene)
    world, now = scene.world, scene.world.clock()
    raced(
        scene,
        monkeypatch,
        lambda connection: store.write_read(connection, repo, answer, asked=now, claim=claim, now=now),
        lambda connection: delivered(
            scene, "closed", number=12, at=at, state="closed", closed=at, connection=connection
        ),
    )
    assert world.pull(12, "state, due_at, updated_at") == ("closed", None, datetime.fromtimestamp(at, UTC))
    assert world.pull(12, "generation") > (0,)  # the delivery's turn, never 0 again
    assert world.one("SELECT count(*) FROM hub.covered_pull WHERE state = 'open'") == (1,)  # number 11 alone


def test_an_older_first_read_does_not_take_back_the_head_of_a_delivery_that_found_no_row_either(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other order, with a new head: the delivery is first and is stopped right after its lookup found nothing; the
    older answer of the first full read waits for it, then finds the delivery's row with its generation and writes
    nothing of itself. The read stays scheduled. Red before: the read did not wait, and its insert took the head
    back with generation 0."""
    repo, answer, claim, at = first_read(scene)
    world, now, newer = scene.world, scene.world.clock(), comments.OTHER
    raced(
        scene,
        monkeypatch,
        lambda connection: delivered(scene, "synchronize", number=12, at=at, head=newer, connection=connection),
        lambda connection: store.write_read(connection, repo, answer, asked=now, claim=claim, now=now),
    )
    assert world.pull(12, "state, head_sha, ci, mergeable_current") == ("open", newer, "none", False)
    assert world.pull(12, "generation") > (0,)
    due = scene.due(12)
    assert due is not None  # the read of the new head stays due
    assert due <= store.READ_SECONDS


def test_a_failed_first_read_does_not_store_its_list_over_a_close_that_found_no_row_either(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same for a first read that failed and stores what the list said (`store.write_unread`): the close is first
    and is stopped right after its lookup found nothing, the fallback waits for it and then finds the closed row with
    a generation above the mark of its list. Red before: the fallback did not wait and stored the list's open state
    over the close."""
    repo, _answer, claim, at = first_read(scene)
    world, now = scene.world, scene.world.clock()
    listed = reader.from_list(scene.github.repos[NAME].pulls[12].listed())
    assert listed is not None
    with world.writer.transaction():
        mark = store.turn(world.writer)  # the reconciliation drew it before it asked for the list
    kept: list[store.Unread] = []

    def fallback(connection: Any) -> None:
        kept.append(store.write_unread(connection, repo, 12, listed, asked=now, now=now, claim=claim, mark=mark))

    raced(
        scene,
        monkeypatch,
        lambda connection: delivered(
            scene, "closed", number=12, at=at, state="closed", closed=at, connection=connection
        ),
        fallback,
    )
    assert kept == [store.Unread.OVERTAKEN]  # a fresh comparison is arranged by the reader (`write_again`)
    assert world.pull(12, "state, due_at, updated_at") == ("closed", None, datetime.fromtimestamp(at, UTC))
    assert world.pull(12, "generation") > (mark,)
    assert world.one("SELECT count(*) FROM hub.covered_pull WHERE state = 'open'") == (1,)


def test_a_pull_request_with_the_number_of_one_of_the_repository_that_had_the_name_is_read(scene: Scene) -> None:
    """Review 2 of #4657 at `d568f9a9`: the reconciliation compared GitHub's list with the stored pull requests before
    it learned from that very answer that another repository has the name. The write then ended the stored ones, and a
    listed pull request with the number of one of them was neither new nor marked: it stayed ended, in a repository
    that counted as read completely. Every listed one is new then, and nothing of the old one's reviews and checks
    stays. Red before: `closed`."""
    scene.run()
    assert scene.world.pull(11, "state, review1_result, ci") == ("open", "no_defect", "success")
    scene.github.repos[NAME].github_id = 75  # another repository has the name now, with a pull request 11 of its own
    scene.github.repos[NAME].pulls = {11: ready(contexts=[], comments=[], rollup=None)}
    scene.run(300)
    assert scene.asked() == [("reconcile", "app", None), ("pull", "app", 11)]
    assert scene.world.one("SELECT github_id FROM hub.covered_repo WHERE full_name = %s", NAME) == (75,)
    assert scene.world.pull(11, "state, review1_result, review2_result, ci, comments, updated_at > 'epoch'") == (
        *("open", None, None),
        *("none", 0, True),
    )
    assert dict(scene.world.countable())[NAME]


# --- a read is of one repository, and its rows are taken in one order


def taken(scene: Scene, github_id: int = 75) -> None:
    """Another repository has the name `NAME` now, and the job `pulls.covered_repos` learns it: from a list of the
    installations GitHub was asked for a second after the reader last wrote the row."""
    world = scene.world
    scene.github.repos[NAME].github_id = github_id
    world.facts = {NAME: fact(github_id=github_id, asked_at=world.clock.advance(1))}
    world.reach(NAME, QUIET)
    world.pass_()
    assert world.one("SELECT github_id FROM hub.covered_repo WHERE full_name = %s", NAME) == (github_id,)


def test_a_read_and_the_job_that_learns_of_another_repository_take_the_rows_in_one_order(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #4657 (to-do 01a2cd7a-b3ba-7e63-8fd8-093ecf7740d7): a full read took the row of its pull request and
    then the row of the repository, and the job `pulls.covered_repos` took the repository's row and then, for a name
    another repository has, the rows of its pull requests. Every writer takes the repository's row first now. Two real
    connections: the read is stopped right after it looked at its pull request, the job is seen waiting in the
    database's list of the locks, and the read goes on. Red before: the job held the repository's row and waited for
    the pull request, the read then waited for the repository's row, and the database ended one of them as a
    deadlock."""
    scene.run()
    world, look = scene.world, store.found
    world.clock.advance(60)
    repo, now = world.repo(NAME), world.clock()
    with world.writer.transaction():
        claim = store.claim(world.writer, repo, 11, now)
    answer = asyncio.run(scene.reader._pull(repo, 11))
    assert answer is not None
    world.facts = {NAME: fact(github_id=75, asked_at=world.clock.advance(1))}
    world.reach(NAME, QUIET)
    stopped, resume = threading.Event(), threading.Event()
    errors: list[BaseException] = []

    def stopping(connection: Any, asked: store.Repo, number: int) -> Any:
        before = look(connection, asked, number)
        if not stopped.is_set():
            stopped.set()
            assert resume.wait(30)
        return before

    def read() -> None:
        with world.pool.connection() as connection, connection.transaction():
            assert store.write_read(connection, repo, answer, asked=now, claim=claim, now=now)

    def own(work: Any) -> threading.Thread:
        def run() -> None:
            try:
                work()
            except BaseException as error:
                errors.append(error)
                resume.set()

        return threading.Thread(target=run)

    monkeypatch.setattr(store, "found", stopping)
    one, two = own(read), own(world.pass_)
    one.start()
    assert stopped.wait(30)
    two.start()
    waits = "SELECT count(*) FROM pg_catalog.pg_locks WHERE NOT granted"
    ends = time.monotonic() + 30
    while world.one(waits) == (0,):  # the job has not reached a row the read holds yet
        assert time.monotonic() < ends, "the job never waited for the read"
        assert two.is_alive(), errors
    resume.set()
    one.join(30)
    two.join(30)
    monkeypatch.setattr(store, "found", look)
    assert not one.is_alive()
    assert not two.is_alive()
    assert errors == []
    # the read of the repository before was written first, then the job ended what was held under the name
    kept = "SELECT github_id, name_taken_at, read_at FROM hub.covered_repo WHERE full_name = %s"
    assert world.one(kept, NAME) == (75, world.clock(), now)
    assert world.pull(11, "state, updated_at = 'epoch', generation, review1_result") == ("closed", True, 0, None)


def test_the_job_and_a_batch_of_created_pull_requests_take_the_rows_of_the_repositories_in_one_order(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4914 (to-do 01a2d03b-ae3f-7df0-865b-9c71cb7cafcc): the job `pulls.covered_repos` held the row of a
    name another repository took before it wrote the row of an earlier name, while a batch of the job
    `pulls.covered_created` takes the rows of its repositories in the order of their names, also of one that is not
    retired. The job holds every row it goes on to write in that order now. Two real connections: the job is stopped
    right after it took its rows, the batch is seen waiting in the database's list of the locks, and the job goes on.
    Red before: the job held the later name and waited for the earlier one, which the batch held while it waited for
    the later one, and the database ended one of them as a deadlock."""
    scene.run()
    world, look = scene.world, repos._others
    assert NAME < QUIET
    (quiet_id,) = world.one("SELECT github_id FROM hub.covered_repo WHERE full_name = %s", QUIET)
    asked = world.clock.advance(1)
    # the earlier name changes without another ID, the later one was taken by another repository
    world.facts = {
        NAME: fact(github_id=71, archived=True, asked_at=asked),
        QUIET: fact(github_id=quiet_id + 1, asked_at=asked),
    }
    world.reach(NAME, QUIET)
    stopped, resume = threading.Event(), threading.Event()
    errors: list[BaseException] = []

    def stopping(*given: Any) -> Any:
        found = look(*given)
        stopped.set()
        assert resume.wait(30)
        return found

    def batch() -> None:
        now = world.clock()
        rows = [
            {"id": str(uuid4()), "org_id": ORG, "repo": name, "name": name, "number": 1, "at": now.isoformat()}
            for name in (QUIET, NAME)
        ]
        with world.pool.connection() as connection, connection.transaction():
            connection.execute(created.KEEP_REPO, {"rows": Jsonb(rows), "now": now, "home": ORG})

    def own(work: Any) -> threading.Thread:
        def run() -> None:
            try:
                work()
            except BaseException as error:
                errors.append(error)
                resume.set()

        return threading.Thread(target=run)

    monkeypatch.setattr(repos, "_others", stopping)
    one, two = own(world.pass_), own(batch)
    one.start()
    assert stopped.wait(30), errors
    two.start()
    waits = "SELECT count(*) FROM pg_catalog.pg_locks WHERE NOT granted"
    ends = time.monotonic() + 30
    while world.one(waits) == (0,):  # the batch has not reached a row the job holds yet
        assert time.monotonic() < ends, "the batch never waited for the job"
        assert two.is_alive(), errors
    resume.set()
    one.join(30)
    two.join(30)
    monkeypatch.setattr(repos, "_others", look)
    assert not one.is_alive()
    assert not two.is_alive()
    assert errors == []
    kept = "SELECT full_name, state, github_id FROM hub.covered_repo WHERE full_name = ANY(%s) ORDER BY full_name"
    rows = world.writer.execute(kept, ([NAME, QUIET],)).fetchall()
    assert rows == [(NAME, "archived", 71), (QUIET, "covered", quiet_id + 1)]


EARLY = "second-org/aaa"
"""A name before the two of the scene, which the hub has no row of."""


def pass_beside_a_batch(scene: Scene, monkeypatch: pytest.MonkeyPatch, stop: tuple[Any, str], names: list[str]) -> None:
    """One pass of the job `pulls.covered_repos` beside a batch of the job `pulls.covered_created` with the
    repositories `names`, on two real connections: the pass is stopped right after its step `stop` (a module and the
    name of a function of it), the batch is seen waiting in the database's list of the locks, and the pass goes on.
    Both end without an error; a deadlock the database ended is one."""
    world, (module, attribute) = scene.world, stop
    step = getattr(module, attribute)
    stopped, resume = threading.Event(), threading.Event()
    errors: list[BaseException] = []

    def stopping(*given: Any) -> Any:
        found = step(*given)
        stopped.set()
        assert resume.wait(30)
        return found

    def batch() -> None:
        now = world.clock()
        rows = [
            {"id": str(uuid4()), "org_id": ORG, "repo": name, "name": name, "number": 1, "at": now.isoformat()}
            for name in names
        ]
        with world.pool.connection() as connection, connection.transaction():
            connection.execute(created.KEEP_REPO, {"rows": Jsonb(rows), "now": now, "home": ORG})

    def own(work: Any) -> threading.Thread:
        def run() -> None:
            try:
                work()
            except BaseException as error:
                errors.append(error)
                resume.set()

        return threading.Thread(target=run)

    monkeypatch.setattr(module, attribute, stopping)
    one, two = own(world.pass_), own(batch)
    one.start()
    assert stopped.wait(30), errors
    two.start()
    waits = "SELECT count(*) FROM pg_catalog.pg_locks WHERE NOT granted"
    ends = time.monotonic() + 30
    while world.one(waits) == (0,):  # the batch has not reached a row the job holds yet
        assert time.monotonic() < ends, "the batch never waited for the job"
        assert two.is_alive(), errors
    resume.set()
    one.join(30)
    two.join(30)
    monkeypatch.setattr(module, attribute, step)
    assert not one.is_alive()
    assert not two.is_alive()
    assert errors == []


def test_the_job_takes_the_row_whose_flag_follows_the_webhooks_with_the_rows_of_the_set(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #5261 (to-do 01a2d341-eb88-7f64-ae76-a826ad4ea1c4): the job `pulls.covered_repos` wrote the rows of
    the set in the order of their names and then let `only_created` follow the webhooks in every row of the
    organization, in no order (`created.FLAG`), also in rows it had not taken. Here it writes the later name for the
    set and the flag of the earlier one, beside a batch of the job `pulls.covered_created` with both. The job takes the
    row of the flag with the rows of the set now, in the order of the names, and writes no other. Red before: the job
    held the later name and waited for the earlier one, which the batch held while it waited for the later one, and
    the database ended one of them as a deadlock."""
    scene.run()
    world = scene.world
    assert NAME < QUIET
    (quiet_id,) = world.one("SELECT github_id FROM hub.covered_repo WHERE full_name = %s", QUIET)
    # a webhook of the owner is active, so the earlier name keeps every pull request from now on; the later one is
    # archived by the list of the installations
    world.writer.execute("UPDATE hub.covered_repo SET only_created = true WHERE full_name = %s", (NAME,))
    world.facts = {QUIET: fact(github_id=quiet_id, archived=True, asked_at=world.clock.advance(1))}
    world.reach(NAME, QUIET)
    # stopped after the rows of the set are written and before the flag is
    pass_beside_a_batch(scene, monkeypatch, (repos, "_corrected"), [QUIET, NAME])
    kept = "SELECT full_name, state, only_created FROM hub.covered_repo WHERE full_name = ANY(%s) ORDER BY full_name"
    rows = world.writer.execute(kept, ([NAME, QUIET],)).fetchall()
    assert rows == [(NAME, "covered", False), (QUIET, "archived", False)]


def test_the_job_adds_the_row_of_a_new_name_in_the_order_of_the_names(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same to-do: a new name had no row the job could take before it wrote, so the job held the rows that exist
    and added the new one afterwards, whatever its place among the names. Here an installation reaches a new
    repository whose name comes first, and another repository took a later name; the batch of the job
    `pulls.covered_created` names both. The job adds the row of a new name in a transaction of its own before it takes
    a row (`repos.add`, to-do 01a2d40d-5ea0-71b7-a2e6-7aef4a94a589), so it holds no row while that name is added. Red
    before: the job held the later name and waited for the batch's new row of the earlier one, while the batch waited
    for the later name, and the database ended one of them as a deadlock."""
    scene.run()
    world = scene.world
    assert EARLY < NAME < QUIET
    (quiet_id,) = world.one("SELECT github_id FROM hub.covered_repo WHERE full_name = %s", QUIET)
    world.facts = {QUIET: fact(github_id=quiet_id + 1, asked_at=world.clock.advance(1))}
    world.reach(EARLY, NAME, QUIET)
    pass_beside_a_batch(scene, monkeypatch, (repos, "_others"), [QUIET, EARLY])
    kept = "SELECT full_name, state, github_id FROM hub.covered_repo WHERE full_name = ANY(%s) ORDER BY full_name"
    rows = world.writer.execute(kept, ([EARLY, QUIET],)).fetchall()
    assert rows == [(EARLY, "covered", None), (QUIET, "covered", quiet_id + 1)]
    assert world.pass_(60) == 0  # the row the job added is the one it decided: nothing is left to write


def test_a_reconciliation_of_the_repository_that_had_the_name_is_dropped(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #4657 (to-do 01a2cdd1-a118-7433-be75-4066081f555c): a reconciliation waited for a pull request it
    lacked while the job wrote another GitHub ID for the name. It stayed, so no list of the repository that has the
    name was asked for, and its last read completed that repository with the start of the list of the one before. Red
    before: the pull request alone was asked for, and the repository counted as read completely."""
    scene.run()
    monkeypatch.setattr(reader, "NEW_MAX", 0)
    scene.github.repos[NAME].pulls[12] = ready(12)
    scene.run(300)
    world = scene.world
    waiting = scene.reader.waiting[world.repo(NAME).id]
    assert (waiting.numbers, waiting.github_id) == ({12}, 71)
    taken(scene)
    scene.github.repos[NAME].pulls = {12: ready(12, contexts=[], comments=[], rollup=None)}
    lane = "SELECT reconciled_at, incomplete_since FROM hub.covered_repo WHERE full_name = %s"
    assert world.one(lane, NAME) == (None, None)
    monkeypatch.setattr(reader, "NEW_MAX", 30)
    scene.run()
    assert scene.asked() == [("reconcile", "app", None), ("pull", "app", 12)]  # the list of the one that has the name
    assert world.one(lane, NAME) == (world.clock(), None)
    assert world.pull(11, "state") == ("closed",)
    assert world.pull(12, "state, review1_result, ci") == ("open", None, "none")
    assert scene.reader.waiting == {}


def test_the_last_read_of_a_list_of_the_repository_before_completes_nothing(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same within one pass, which began before the job wrote the new ID: the read that ends what the
    reconciliation waited for completes nothing where the row keeps another ID than the list named. Red before:
    `reconciled_at` was the start of the list of the repository before."""
    scene.run()
    monkeypatch.setattr(reader, "NEW_MAX", 0)
    scene.github.repos[NAME].pulls[12] = ready(12)
    scene.run(300)
    world = scene.world
    before = world.repo(NAME)
    started = scene.reader.waiting[before.id].started
    taken(scene)
    lane = "SELECT reconciled_at, incomplete_since, due_at <= %s FROM hub.covered_repo WHERE full_name = %s"
    with world.writer.transaction():
        store.hold(world.writer, before)
        scene.reader._written(world.writer, before, 12)
    assert scene.reader.waiting == {}
    assert world.one(lane, world.clock(), NAME) == (None, None, True)  # due and not complete, as the job left it
    with world.writer.transaction():
        assert not store.write_reconciled(world.writer, before, started, 300, github_id=71)
        assert world.one(lane, world.clock(), NAME) == (None, None, True)
        assert store.write_reconciled(world.writer, before, started, 300, github_id=75)  # a list of this repository
    assert world.one(lane, world.clock(), NAME) == (started, None, False)


def test_a_due_read_of_the_repository_that_had_the_name_stores_nothing(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #4657 (to-do 01a2cddf-c9ff-75c7-831e-dd578a756ab3): a due full read, with no reconciliation that
    waits, was claimed at the turn 0 of a row no delivery wrote. While GitHub answered, the job learned that another
    repository has the name and set the row back, to the turn 0 again: the answer of the repository before matched and
    was stored. The claim keeps GitHub's ID of the repository now. Red before: `open` again, with the reviews and the
    checks of the repository before, in a repository that has no such pull request."""
    scene.run()
    scene.world.clock.advance(60)
    assert scene.world.pull(11, "generation, review1_result") == (0, "no_defect")

    def another() -> None:
        taken(scene)
        scene.github.repos[NAME].pulls = {}

    during_the_read(scene, monkeypatch, another)
    assert ("pull", "app", 11) in scene.asked()
    assert scene.world.pull(11, "state, updated_at = 'epoch', generation, review1_result, ci") == (
        *("closed", True, 0),
        *(None, "none"),
    )
    assert (scene.reader.waiting, scene.reader.claims) == ({}, {})
    # the repository that has the name is compared with the next pass and has no pull request
    scene.run(5)
    assert scene.asked() == [("reconcile", "app", None)]
    assert scene.world.pull(11, "state") == ("closed",)
    assert dict(scene.world.countable())[NAME]


def test_a_list_of_the_repository_before_opens_nothing_under_the_one_the_failed_read_was_claimed_for(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4914 (to-do 01a2d03b-ae3f-7133-b39d-61f4422e5a0c): a reconciliation waited for a pull request, and
    the job wrote another GitHub ID for the name after the pass had looked at what waits and before the read was
    claimed. The claim then kept the ID of the repository that has the name now, the read failed, and the word of the
    list, which was of the repository before, was stored under that claim. The list's ID is compared with the claim's
    before its node and its mark are used. Red before: the pull request of the repository before was open in the one
    that has the name now."""
    scene.run()
    monkeypatch.setattr(reader, "NEW_MAX", 0)
    scene.github.repos[NAME].pulls[12] = ready(12)
    scene.run(300)
    world, claims = scene.world, store.claim
    assert scene.reader.waiting[world.repo(NAME).id].github_id == 71

    claimed: list[int | None] = []

    def after_the_look(connection: Any, repo: store.Repo, number: int, now: Any) -> store.Claim:
        if number != 12:
            return claims(connection, repo, number, now)
        monkeypatch.setattr(store, "claim", claims)
        taken(scene)  # the pass read the row and kept the reconciliation before this
        scene.github.repos[NAME].pulls = {}
        claim = claims(connection, repo, number, now)
        claimed.append(claim.github_id)
        return claim

    monkeypatch.setattr(store, "claim", after_the_look)
    monkeypatch.setattr(reader, "NEW_MAX", 30)
    broken_reads(scene, 12)
    scene.run()
    assert claimed == [75]  # the failed read was claimed for the repository that has the name now
    assert world.one("SELECT count(*) FROM hub.covered_pull WHERE number = 12") == (0,)
    assert scene.reader.claims == {}
    # the next pass drops the reconciliation of the repository before and asks for the list of the one with the name
    scene.run(5)
    assert scene.reader.waiting == {}
    assert world.one("SELECT count(*) FROM hub.covered_pull WHERE state = 'open' AND number IN (11, 12)") == (0,)


def test_a_refusal_of_the_repository_before_refuses_not_the_one_that_has_the_name(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4914 (to-do 01a2d03b-ae3f-7218-bdfe-5aa89b333006): GitHub refused the repository a full read was
    claimed for, and while it answered the job learned that another repository has the name. The refusal was written
    on the row all the same, and the repository that has the name now was shown as not readable for half an hour. The
    refusal is written only where the row still keeps the ID the read asked. Red before: `forbidden`."""
    scene.run()
    scene.world.clock.advance(60)
    asks = scene.reader._pull

    async def refused(_asked: store.Repo, _number: int) -> Any:
        monkeypatch.setattr(scene.reader, "_pull", asks)
        taken(scene)  # while GitHub answers
        raise reader.Refused("forbidden")

    monkeypatch.setattr(scene.reader, "_pull", refused)
    store.mark(scene.world.writer, scene.world.repo(NAME), [11], scene.world.clock())
    scene.run(60)
    assert scene.failure() == ("covered", None, None)
    assert scene.reader.claims == {}
    # a refusal of the repository the read asked is written as ever
    present = scene.world.repo(NAME)
    assert present.github_id == 75
    with scene.world.writer.transaction():
        now = scene.world.clock()
        assert not store.write_refused(scene.world.writer, present, "forbidden", now, github_id=71)
        assert store.write_refused(scene.world.writer, present, "forbidden", now, github_id=75)
    assert scene.failure() == ("forbidden", "forbidden", None)


def test_no_answer_of_the_repository_before_is_stored_whatever_it_says(scene: Scene) -> None:
    """The same for the two other answers of a read: GitHub has no such pull request (`store.write_gone`), and the read
    failed and the list's word is stored instead (`store.write_unread`), with the claim of the read or, for a read
    that failed before its claim, with the ID the pass read with the row. Red before: the list reopened the row the
    job had ended."""
    scene.run()
    world = scene.world
    before, now = world.repo(NAME), world.clock()
    with world.writer.transaction():
        claim = store.claim(world.writer, before, 11, now)
    assert (claim.github_id, before.github_id) == (71, 71)
    listed = reader.from_list(scene.github.repos[NAME].pulls[11].listed())
    assert listed is not None
    taken(scene)
    row = "SELECT to_jsonb(p) FROM hub.covered_pull p WHERE p.number = 11"
    kept = world.one(row)
    now = world.clock()
    with world.writer.transaction():
        assert not store.write_gone(world.writer, before, 11, claim=claim, now=now)
        found = store.write_unread(world.writer, before, 11, listed, asked=now, now=now, claim=claim)
        assert found is store.Unread.OTHER
        assert store.write_unread(world.writer, before, 11, listed, asked=now, now=now) is store.Unread.OTHER
    assert world.one(row) == kept
    assert world.pull(11, "state") == ("closed",)
    # a read of the repository that has the name is stored as ever
    present = world.repo(NAME)
    with world.writer.transaction():
        claim = store.claim(world.writer, present, 11, now)
        assert claim.github_id == 75
        found = store.write_unread(world.writer, present, 11, listed, asked=now, now=now, claim=claim)
    assert found is store.Unread.STORED
    assert world.pull(11, "state") == ("open",)


def test_a_reopened_pull_request_whose_read_fails_is_open_again(scene: Scene) -> None:
    """Review of #4518: the hub held it as closed, GitHub's list named it open, the full read failed, and the stored
    state stayed. Red before: `closed`, in a repository that counted as read completely."""
    scene.run()
    scene.world.clock.advance(60)
    closed = int(scene.world.clock().timestamp())
    delivered(scene, "closed", state="closed", closed=closed)
    assert scene.world.pull(11, "state") == ("closed",)
    pull = scene.github.repos[NAME].pulls[11]
    pull.updated = (scene.world.clock() + timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%SZ")
    broken_reads(scene, 11)
    scene.run(240)
    assert scene.asked() == [("reconcile", "app", None)]  # the double keeps no read it answers broken
    assert scene.world.pull(11, "state, closed_at, mergeable, mergeable_current, merge_ready, ci") == (
        *("open", None, "clean"),
        *(False, False, "success"),
    )
    assert scene.due() == store.CLAIM_SECONDS
    assert scene.reader.waiting == {}
    assert dict(scene.world.countable())[NAME]
    # GitHub answers it again
    scene.reader.app = scene.app(scene.github.transport())
    scene.run(300)
    assert scene.world.pull(11, "state, mergeable_current, merge_ready") == ("open", True, True)


def test_a_list_older_than_the_stored_end_reopens_nothing(scene: Scene) -> None:
    scene.run()
    scene.world.clock.advance(300)
    delivered(scene, "closed", state="closed", closed=int(scene.world.clock().timestamp()))
    broken_reads(scene, 11)  # GitHub's list still names it open, as it was before the delivery
    scene.run()
    assert scene.world.pull(11, "state") == ("closed",)


def test_a_reopened_pull_request_with_a_new_head_has_no_check_yet(scene: Scene) -> None:
    world = scene.world
    repo = world.repo(NAME)
    before = {"state": "closed", "head_sha": comments.OTHER, "ci": "success", "mergeable": "clean"}
    listed = reader.from_list(scene.github.repos[NAME].pulls[11].listed())
    assert listed is not None
    stored: dict[str, Any] = {
        "title": listed.title,
        "author": listed.author,
        "draft": False,
        "labels": [],
        "base": listed.base,
        "head": listed.head,
        "created_at": listed.created_at,
        "updated_at": listed.updated_at,
        "merged_at": None,
        "closed_at": listed.updated_at,
        "mergeable_current": True,
        "rollup": "SUCCESS",
        **before,
    }
    with world.writer.transaction():
        store.put(world.writer, repo, 11, stored, before=None, now=world.clock())
        assert store.write_unread(world.writer, repo, 11, listed, asked=world.clock(), now=world.clock())
    assert world.pull(11, "state, head_sha, ci, rollup, mergeable, mergeable_current") == (
        *("open", REVIEWED, "none"),
        *(None, None, False),
    )


# --- what waits for a pass


def test_a_held_installation_takes_no_place_of_the_new_pull_requests(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #4518: the first 30 new pull requests were taken before the budget was asked, so those of a paused
    installation held every other one. Red before: nothing is read, and `quiet` stays without a count."""
    scene.github.repos[NAME].pulls |= {12: ready(12), 13: ready(13)}
    scene.github.repos[QUIET].pulls[21] = ready(21)
    monkeypatch.setattr(reader, "NEW_MAX", 0)
    scene.run()  # both lists are answered, and no new pull request is read yet
    assert [found.numbers for found in scene.reader.waiting.values()] == [{11, 12, 13}, {21}]
    # the installation of the first one is paused after its list was read
    monkeypatch.setattr(reader, "NEW_MAX", 2)
    held = [True]
    monkeypatch.setattr(reader.Budget, "admits", lambda self, repo, now: not (held[0] and repo == NAME))
    assert scene.run(5) == 1
    assert scene.asked() == [("pull", "quiet", 21)]
    assert dict(scene.world.countable()) == {NAME: False, QUIET: True}
    assert scene.world.pending() == [(NAME, "budget_pause")]
    # the pause ends: its own follow, two a pass
    held[0] = False
    assert scene.run(5) == 2
    assert scene.run(5) == 1
    assert dict(scene.world.countable()) == {NAME: True, QUIET: True}


def test_pull_requests_still_to_store_take_the_count_back_and_a_restart_keeps_that(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #4518: the count stayed current by the reading before while a later list named pull requests the hub
    did not hold, and what waited was only in the memory of the process."""
    scene.run()
    assert dict(scene.world.countable())[NAME]
    mark = "SELECT incomplete_since, reconciled_at FROM hub.covered_repo WHERE full_name = %s"
    whole = scene.world.one(mark, NAME)[1]
    monkeypatch.setattr(reader, "NEW_MAX", 0)
    scene.github.repos[NAME].pulls[12] = ready(12)
    scene.run(300)  # the list names number 12, which no pass reads
    since = scene.world.clock()
    assert scene.world.one(mark, NAME) == (since, whole)
    assert not dict(scene.world.countable())[NAME]
    scene.run(5)
    assert scene.world.one(mark, NAME) == (since, whole)  # the time of the first such reconciliation stays
    # a restart forgets what waits; the row does not, and the repository is still due
    scene.reader.waiting.clear()
    assert not dict(scene.world.countable())[NAME]
    monkeypatch.setattr(reader, "NEW_MAX", 30)
    scene.run(5)
    assert scene.asked() == [("reconcile", "app", None), ("pull", "app", 12)]
    assert scene.world.one(mark, NAME) == (None, scene.world.clock())
    assert dict(scene.world.countable())[NAME]


# --- the lanes


def test_the_lanes() -> None:
    recent, old = FIXED_NOW - timedelta(minutes=59), FIXED_NOW - timedelta(minutes=60)
    assert reader.lane(None, fast=True, now=FIXED_NOW) == 1800
    assert reader.lane(recent, fast=True, now=FIXED_NOW) == 60
    assert reader.lane(recent, fast=False, now=FIXED_NOW) == 300
    assert reader.lane(old, fast=True, now=FIXED_NOW) == 300


def test_a_changed_pull_request_puts_its_repository_in_the_fast_lane(scene: Scene) -> None:
    scene.github.repos[NAME].pulls[11].updated = "2026-11-21T11:30:00Z"
    scene.run()
    assert scene.lane() == (60, 60, True)
    # an installation without core repositories leaves the fast lane before its points run out
    scene.github.remaining = 1999
    scene.run(60)
    assert scene.lane() == (300, 300, True)


# --- the budget


def test_the_reader_stops_below_the_floor_beside_the_core_repositories(scene: Scene) -> None:
    """GitHub counts per installation: with a core repository on it, this reader leaves it 2,000 points, which is more
    than where the core reader slows down (1,000) or stops (200)."""
    scene.world.core(HOME)
    scene.github.remaining = 1999
    assert scene.run() == 1  # the first answer names the budget; nothing more is asked
    assert scene.run(5) == 0
    assert scene.asked() == []
    assert scene.reader.app.guard.admits(scene.world.clock().timestamp())  # the core reader goes on
    assert scene.failure() == ("covered", None, "rate_limited")
    assert scene.world.pending() == [(NAME, "budget_pause"), (QUIET, "budget_pause")]
    # GitHub's next window
    scene.world.clock.advance(3600)
    scene.github.remaining, scene.github.reset_at = 4990, "2026-11-21T14:00:00Z"
    scene.run()
    assert scene.failure() == ("covered", None, None)
    assert scene.world.pending() == []
    # the list of the first pass is an hour old by now: its pull request is stored, and the count is current only with
    # the reconciliation that is due
    assert dict(scene.world.countable()) == {NAME: False, QUIET: True}
    scene.run(5)
    assert dict(scene.world.countable()) == {NAME: True, QUIET: True}


def test_without_a_core_repository_only_the_guard_holds(scene: Scene) -> None:
    scene.github.remaining = 1999
    assert scene.run() == 3
    scene.github.remaining = 150
    scene.world.clock.advance(1800)
    assert scene.run() == 1
    assert scene.run(5) == 0


def test_the_budget_of_one_installation_holds_no_other(world: World) -> None:
    held, free = RateGuard(), RateGuard()
    now = world.clock()
    app: Any = SimpleNamespace(guard_on=lambda name: held if name.startswith("home-org/") else free)
    budget = reader.Budget.of(app, [HOME, "home-org/other"])
    assert budget.core == (held,)
    assert (budget.serves_core("home-org/tool"), budget.serves_core(NAME)) == (True, False)
    assert budget.admits("home-org/tool", now)
    assert (budget.fast("home-org/tool", now), budget.fast(NAME, now)) == (False, True)
    for guard in (held, free):
        guard.observe(1500, now.timestamp() + 600, "graphql", now=now.timestamp())
    assert (budget.admits("home-org/tool", now), budget.admits(NAME, now)) == (False, True)
    assert not budget.fast(NAME, now)


@pytest.mark.parametrize(
    ("error", "holds"),
    [
        (GitHubAppError("throttled"), True),
        (GitHubAppError("rate_limited", 403), True),
        (GitHubAppError("unavailable", message="dfx_app throttled"), True),
        (GitHubAppError("unavailable", 502), False),
        (GitHubAppError("timeout"), False),
    ],
)
def test_a_hold_is_no_failure_of_the_repository(error: GitHubAppError, holds: bool) -> None:
    assert reader.held(error) is holds


def test_a_rate_limit_leaves_everything_due(scene: Scene) -> None:
    scene.github.answers = [
        httpx.Response(403, json={"message": "You have exceeded a secondary rate limit"}, headers={"retry-after": "60"})
    ]
    assert scene.run() == 0
    assert scene.failure() == ("covered", None, None)
    assert len(scene.asked()) == 1
    assert scene.run(61) == 3


def test_a_pass_ends_after_its_time(scene: Scene) -> None:
    times = iter((0.0, *([25.0] * 50)))
    scene.reader.monotonic = lambda: next(times)
    assert scene.run() == 0
    assert scene.asked() == []


# --- refusals and failures


@pytest.mark.parametrize(("error", "state"), [("NOT_FOUND", "not_installed"), ("FORBIDDEN", "forbidden")])
def test_a_repository_github_does_not_show_is_unreadable(scene: Scene, error: str, state: str) -> None:
    scene.github.errors[NAME] = error
    scene.run()
    assert scene.failure() == (state, state, None)
    assert scene.world.unreadable() == [(NAME, state)]
    assert dict(scene.world.countable()) == {QUIET: True}
    del scene.github.errors[NAME]
    if state == "forbidden":  # asked again in the slow lane
        scene.run(1800)
        scene.run()
    else:  # covered again by GitHub's next answer on the installation
        scene.world.pass_(60)
        assert scene.world.states()[NAME] == "not_installed"
        scene.world.reach(NAME, QUIET)
        scene.world.pass_()
        scene.run()
    assert scene.failure() == ("covered", None, None)
    assert dict(scene.world.countable())[NAME]


def test_a_refusal_of_one_read_is_one_of_the_repository(scene: Scene) -> None:
    scene.run()
    scene.github.errors[NAME] = "FORBIDDEN"
    store.mark(scene.world.writer, scene.world.repo(NAME), [11], scene.world.clock())
    scene.run(60)
    assert scene.failure() == ("forbidden", "forbidden", None)


def test_a_failed_read_makes_the_count_not_current_until_one_succeeds(scene: Scene) -> None:
    scene.github.answers = [httpx.Response(502, json={"message": "Bad gateway"})]
    scene.run()
    assert scene.failure() == ("covered", None, "unavailable")
    assert dict(scene.world.countable()) == {NAME: False, QUIET: True}
    assert scene.lane()[1] == 300
    assert scene.world.pending() == [(NAME, "read_failing")]
    scene.run(300)
    assert scene.failure() == ("covered", None, None)
    assert dict(scene.world.countable())[NAME]
    # an answered read of one pull request says nothing of the list, whose failure stays until it is read
    repo = scene.world.repo(NAME)
    store.write_failed(scene.world.writer, repo, "timeout", scene.world.clock())
    store.mark(scene.world.writer, repo, [11], scene.world.clock())
    scene.run(60)
    assert scene.asked() == [("pull", "app", 11)]
    assert scene.failure() == ("covered", None, "timeout")
    scene.run(240)
    assert scene.failure() == ("covered", None, None)


@pytest.mark.parametrize("code", sorted(core_store.FAILURES - {"rate_limited"}))
def test_every_kind_of_a_failed_read_is_kept(scene: Scene, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    """The row says why its repository is not current, not only that. A rate limit holds the reader and is no failure:
    `write_paused` keeps it."""

    async def refused(query: str, given: Any = None) -> Any:
        raise GitHubAppError(code)

    monkeypatch.setattr(scene.reader.app, "graphql", refused)
    assert scene.run() == 0
    assert scene.failure() == ("covered", None, code)
    assert scene.world.pending() == [(NAME, "read_failing"), (QUIET, "read_failing")]


def test_an_unexpected_error_at_one_repository_does_not_end_the_pass(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    reads = store.open_pulls

    def failing(connection: Any, repo: store.Repo) -> Any:
        if repo.full_name == NAME:
            raise RuntimeError("nobody expected it")
        return reads(connection, repo)

    monkeypatch.setattr(store, "open_pulls", failing)
    assert scene.run() == 1
    assert scene.failure() == ("covered", None, "invalid_answer")
    assert dict(scene.world.countable()) == {NAME: False, QUIET: True}
    assert "failed: invalid_answer (RuntimeError)" in caplog.text


def broken_reads(scene: Scene, *numbers: int) -> None:
    """GitHub answers the full read of these pull requests in no form it documents, and everything else as before."""
    asks = scene.github.handle
    rate = {"remaining": 4990, "resetAt": "2026-11-21T13:00:00Z"}
    broken = {"data": {"rateLimit": rate, "repository": {"pullRequest": {"number": "x"}}}}

    def answered(request: httpx.Request) -> httpx.Response:
        if b"pullRequest(number" in request.content and json.loads(request.content)["variables"]["number"] in numbers:
            return httpx.Response(200, json=broken)
        return asks(request)

    scene.reader.app = scene.app(httpx.MockTransport(answered))


def test_a_failing_pull_request_keeps_its_state_and_leaves_its_repository_current(scene: Scene) -> None:
    scene.github.repos[NAME].pulls[12] = ready(12)
    scene.run()
    store.mark(scene.world.writer, scene.world.repo(NAME), [11, 12], scene.world.clock())
    broken_reads(scene, 11)
    assert scene.run(60) == 1  # the other one is read
    assert scene.failure() == ("covered", None, None)
    assert dict(scene.world.countable())[NAME]
    shown = "title, ci, review1_result, mergeable, mergeable_current, merge_ready"
    title = scene.github.repos[NAME].pulls[11].title
    assert scene.world.pull(11, shown) == (title, "success", "no_defect", "clean", False, False)
    assert scene.world.pull(12, "mergeable_current, merge_ready") == (True, True)
    assert scene.due() == store.CLAIM_SECONDS
    # it fails again: nothing of it changes
    changed = scene.world.pull(11, "changed_at")
    scene.run(300)
    assert scene.world.pull(11, "changed_at") == changed
    assert dict(scene.world.countable())[NAME]
    # GitHub answers it again
    scene.reader.app = scene.app(scene.github.transport())
    scene.run(300)
    assert scene.world.pull(11, shown) == (title, "success", "no_defect", "clean", True, True)


def test_a_new_pull_request_whose_read_fails_is_stored_from_the_list(scene: Scene) -> None:
    broken_reads(scene, 11)
    scene.run()
    assert scene.reader.waiting == {}
    assert scene.failure() == ("covered", None, None)
    assert dict(scene.world.countable())[NAME]  # no pull request is missing in its count
    title = scene.github.repos[NAME].pulls[11].title
    assert scene.world.pull(11, "title, author, state, base, head_sha, ci, mergeable, merge_ready, read_at") == (
        *(title, "dev-one", "open", "main", REVIEWED),
        *("none", None, False, None),
    )
    assert scene.due() == store.CLAIM_SECONDS
    scene.reader.app = scene.app(scene.github.transport())
    scene.run(300)
    assert scene.world.pull(11, "ci, merge_ready") == ("success", True)


def test_a_count_that_would_lack_a_pull_request_is_not_current(scene: Scene) -> None:
    """Neither the read nor the list names a title the hub can store: the hub holds nothing of it, and says so."""
    scene.github.repos[NAME].pulls[12] = ready(12, title="a\x00b")
    scene.run()
    assert scene.world.one("SELECT array_agg(number) FROM hub.covered_pull") == ([11],)
    assert scene.failure() == ("covered", None, "invalid_answer")
    assert scene.world.pending() == [(NAME, "read_failing")]
    assert scene.reader.waiting == {}


def test_a_hold_during_a_read_marks_no_pull_request(scene: Scene) -> None:
    scene.run()
    store.mark(scene.world.writer, scene.world.repo(NAME), [11], scene.world.clock())
    scene.github.answers = [
        httpx.Response(403, json={"message": "You have exceeded a secondary rate limit"}, headers={"retry-after": "60"})
    ]
    assert scene.run(60) == 0
    assert scene.world.pull(11, "mergeable_current, merge_ready") == (True, True)
    assert scene.failure() == ("covered", None, None)


def test_a_code_the_row_does_not_know_is_an_invalid_answer(scene: Scene) -> None:
    store.write_failed(scene.world.writer, scene.world.repo(NAME), "strange", scene.world.clock())
    assert scene.failure() == ("covered", None, "invalid_answer")


def test_a_repository_that_is_no_longer_reached_is_not_asked_for(scene: Scene) -> None:
    scene.world.core(NAME)
    assert scene.world.scope is not None
    scene.world.scope.set_installed(frozenset({NAME}))
    assert scene.run() == 0
    assert scene.asked() == []


# --- reviews


def test_a_review_of_an_older_head_or_of_another_model_does_not_count(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    pull = scene.github.repos[NAME].pulls[11]
    pull.comments = [reviewed(1, head=comments.OTHER)]
    scene.run()
    assert scene.world.pull(11, "review1_result, review1_on_head, review2_result, merge_ready") == (
        "no_defect",
        False,
        None,
        False,
    )
    pull.comments = [reviewed(1, ident=200, at="2026-11-21T11:30:00Z"), *pull.comments, reviewed(2)]
    monkeypatch.setattr(core_store, "review2_model", lambda repo, base: "another-model")
    scene.run(300)
    assert scene.world.pull(11, "review1_result, review1_on_head, review2_result, review2_head_sha, merge_ready") == (
        "no_defect",
        True,
        None,
        None,
        False,
    )


def counted_review() -> Any:
    """A Review 2 comment that counts its merge blockers in place of the flag (the switch `finding_classes`)."""
    block = comments.payload(comments.SECOND, head=REVIEWED, blocks_merge=None, merge_blockers=0)
    return comment(102, comments.comment(block), at="2026-11-21T11:10:00Z")


def classes(scene: Scene, *names: str) -> None:
    scene.world.context.config = SimpleNamespace(features=features.Switches("local", frozenset(names)))


def test_a_review_that_counts_its_merge_blockers_is_read_by_the_switch(scene: Scene) -> None:
    """Red on the old state: the covered reader read every comment as if `finding_classes` were off, so a clean Review 2
    of today stood as `invalid` on the head."""
    shown_ = "review2_result, review2_on_head, merge_ready"
    scene.github.repos[NAME].pulls[11].comments = [reviewed(1), counted_review()]
    classes(scene)
    scene.run()
    assert scene.world.pull(11, shown_)[0] == "invalid"
    classes(scene, features.FINDING_CLASSES)
    store.mark(scene.world.writer, scene.world.repo(NAME), [11], scene.world.clock())
    scene.run(60)
    assert scene.world.pull(11, shown_) == ("no_defect", True, True)


def test_a_row_with_an_invalid_review_is_read_again_once_by_a_new_process(scene: Scene) -> None:
    """An earlier hub stored `invalid`, and nothing of the quiet pull request changes on GitHub."""
    scene.github.repos[NAME].pulls |= {
        11: ready(comments=[reviewed(1), counted_review()]),
        12: ready(12),  # a valid one is not read again
    }
    classes(scene)
    scene.run()
    assert scene.world.pull(11, "review2_result, due_at") == ("invalid", None)
    assert scene.run(60) == 0  # this process asked for it already
    classes(scene, features.FINDING_CLASSES)
    assert scene.world.scope is not None
    scene.reader = reader.Reader(scene.reader.app, scene.world.scope)
    scene.run(60)
    assert scene.asked() == [("pull", "app", 11)]
    assert scene.world.pull(11, "review2_result, merge_ready") == ("no_defect", True)
    # one that stays invalid is not asked for again and again
    broken = comments.comment(comments.payload(comments.SECOND, head=REVIEWED, blocks_merge="true"))
    scene.github.repos[NAME].pulls[11].comments = [reviewed(1), comment(102, broken, at="2026-11-21T11:10:00Z")]
    store.mark(scene.world.writer, scene.world.repo(NAME), [11], scene.world.clock())
    scene.run(60)
    assert scene.world.pull(11, "review2_result") == ("invalid",)
    assert scene.run(60) == 0
    assert scene.asked() == []


def test_a_review_record_of_the_platform_decides_before_the_comments(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The records of a pull request outside the core repositories work as before, and are only read here."""
    world = scene.world
    record = world.recorded_pull(NAME, 11, world.task(), REVIEWED)
    world.review(record, 1, blockers=2, head=REVIEWED)
    scene.run()
    assert world.pull(11, "review1_result, review1_on_head, review2_result") == ("defects", True, "no_defect")
    # a record that comes later makes the pull request due with the job's next pass
    world.clock.advance(120)
    world.review(record, 2, head=REVIEWED, model="model-b")
    scene.run()
    assert world.pull(11, "due_at") == (None,)
    world.pass_()
    assert scene.due() == 0
    monkeypatch.setattr(core_store, "review2_model", lambda repo, base: "model-c")
    scene.run()
    assert world.pull(11, "review1_result, review2_result, review2_head_sha") == ("defects", None, None)
    assert world.one("SELECT count(*) FROM hub.pull_record") == (2,)
    assert world.one("SELECT count(*) FROM hub.core_pull_task") == (0,)


def test_the_records_are_not_read_while_the_hub_keeps_none(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the switches of the records off the comments decide, as for every other reader of the records."""
    world = scene.world
    monkeypatch.setattr(outside, "kept", lambda: False)
    record = world.recorded_pull(NAME, 11, world.task(), REVIEWED)
    world.review(record, 1, blockers=2, head=REVIEWED)
    scene.run()
    assert world.pull(11, "review1_result, review2_result") == ("no_defect", "no_defect")
    world.clock.advance(120)
    world.review(record, 2, blockers=1, head=REVIEWED)
    world.pass_()
    assert world.pull(11, "due_at") == (None,)


# --- the responsible task


def test_the_responsible_task_by_record_link_and_title(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    world = scene.world
    titled, linked, newer, recorded = world.task(0x01A273CF), world.task(2), world.task(3), world.task(4)
    monkeypatch.setattr(store, "PAGE", 1)
    scene.github.repos[NAME].pulls[12] = ready(12, title="Without a task")
    scene.run()
    assert (world.pull(11, "responsible_task"), world.pull(12, "responsible_task")) == ((titled,), (None,))
    world.linked(NAME, 11, linked, "a")
    world.pass_(60)
    assert world.pull(11, "responsible_task") == (linked,)
    world.linked(NAME, 11, newer, "b")
    world.pass_(60)
    assert world.pull(11, "responsible_task") == (newer,)
    world.recorded_pull(NAME, 11, recorded)
    world.pass_(60)
    assert (world.pull(11, "responsible_task"), world.pull(12, "responsible_task")) == ((recorded,), (None,))
    assert world.one("SELECT count(*) FROM hub.core_pull_task") == (0,)


# --- the process's reader and its job


@pytest.fixture
def process(monkeypatch: pytest.MonkeyPatch) -> Iterator[reader._State]:
    state = reader._State()
    monkeypatch.setattr(reader, "STATE", state)
    yield state
    state.loop.close()


def test_the_job_makes_one_reader_and_runs_a_pass(
    scene: Scene, process: reader._State, monkeypatch: pytest.MonkeyPatch
) -> None:
    app: list[Any] = [None]
    monkeypatch.setattr(github_access, "covered_client_for", lambda config: app[0])
    assert reader.run_job(scene.world.context) == 0  # no installation yet
    app[0] = scene.reader.app
    assert reader.run_job(scene.world.context) == 3
    made = process.reader
    assert made is not None
    assert reader.run_job(scene.world.context) == 0
    assert process.reader is made


def test_the_queries_are_the_core_reader_s_own(scene: Scene) -> None:
    """No branch, list or guard file is asked for: the reconciliation costs one page."""
    scene.run()
    given = dict(next(variables for operation, variables in scene.github.queries if operation == "reconcile"))
    assert given["guard"] is False
    assert not [name for name in given if name.startswith(("branch", "entries", "list"))]
