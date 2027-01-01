"""U-HUB-automerge (ADR-1153, amendment of 2026-12-30; `agent_hub.merging.executor._follow_gone`): what lets Review 2
follow a merge - the release of the pull request, that of its task, the organization's setting - is asked again right
before every send of the merge. Taken back during the assessment, while the writer fetches its token, before the retry
after a 401 or while GitHub holds the pull request in its merge queue, nothing is merged without Review 2; taken back
after the send, the merge stays.

Red before: the last check asked the owner's exemption alone, so the merge went out after the word was taken back."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import httpx
import pytest

from agent_hub.merging import executor, policy
from agent_hub.merging.github_writer import AppWriter
from agent_hub.merging.policy import Assessment, Pinned
from tests.platform.hub.automerge.support import merge_rule
from tests.platform.hub.automerge.test_hubdecide import hub_pass
from tests.platform.hub.automerge.test_merge_owners import creator, named, unlink
from tests.platform.hub.automerge.test_mergereleases import fresh_unlinked, path_of, save
from tests.platform.hub.automerge.test_mergerules import waiting_for_review_2
from tests.platform.hub.automerge.test_selfmerge import OTHER, fresh_memory
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import Engine, Writer

__all__ = ["fresh_memory", "fresh_unlinked"]  # the fixtures this module takes from its neighbours

LEVELS = ("pull", "task", "org")
TAKEN_BACK = ("queued", executor.REVIEW_CHANGED, False)


@pytest.fixture(autouse=True)
def engine_reset() -> Iterator[None]:
    yield
    policy.configure()


@dataclass
class Follows(Engine):
    """The fake engine, whose passing verdict lets Review 2 follow the merge (`Assessment.follows`)."""

    def assess(self, request: Pinned) -> Assessment:
        return replace(super().assess(request), follows=True)


def word(checkpoints: Checkpoints, level: str, *, given: bool) -> None:
    """An admin gives the word of `level`, or takes it back: `inherit`, for the organization's setting `both`."""
    if level == "org":
        merge_rule(checkpoints.outbox.desk, OTHER, "review1" if given else "both")
    else:
        status, answer = save(checkpoints, path_of(checkpoints, level), "review1" if given else "inherit")
        assert status == 200, answer


def handed(checkpoints: Checkpoints, level: str) -> Callable[[], None]:
    """A pull request without a Review 2 handed to the executor by the word of `level`; what takes that word back."""
    policy.configure(assessor=Engine())
    waiting_for_review_2(checkpoints)
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    word(checkpoints, level, given=True)
    assert hub_pass(checkpoints) == 1
    return lambda: word(checkpoints, level, given=False)


def run(checkpoints: Checkpoints, engine: Engine, writer: Any) -> None:
    hub = checkpoints.outbox.hub
    executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)


def request_row(checkpoints: Checkpoints) -> tuple[Any, ...]:
    [row] = checkpoints.outbox.desk.rows("SELECT state, reason, review2_follows FROM hub.merge_request")
    return tuple(row)


@dataclass
class GitHub:
    """GitHub, which answers each merge with the next of `answers`, and the shared credential provider before it: a new
    token per ask, and `during` runs while the first one is fetched once GitHub was sent `after` merges."""

    org: str
    answers: list[int]
    during: Callable[[], None] | None = None
    after: int = 0
    sent: list[str] = field(default_factory=list)

    def ready(self) -> bool:
        return True

    def organizations(self) -> frozenset[str]:
        return frozenset({self.org})

    def token(self, repo: str, permissions: Mapping[str, str], *, org: str) -> str:
        if self.during is not None and len(self.sent) == self.after:
            during, self.during = self.during, None
            during()
        return "t"

    def drop(self, repo: str, permissions: Mapping[str, str], token: str, *, org: str) -> None:
        pass

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method != "PUT":
            return httpx.Response(200, json={"merged": False})
        self.sent.append(request.url.path)
        return httpx.Response(self.answers.pop(0), json={"merged": True, "sha": "c" * 40})

    def writer(self) -> AppWriter:
        """The hub's own writer."""
        return AppWriter(self, access=lambda _org, _repo: True, transport=httpx.MockTransport(self))


@pytest.mark.parametrize("level", LEVELS)
def test_while_the_word_stands_the_merge_is_sent_also_after_a_401(checkpoints: Checkpoints, level: str) -> None:
    """The control of the races below."""
    handed(checkpoints, level)
    github = GitHub(str(checkpoints.scene.org), [401, 200])
    run(checkpoints, Follows(), github.writer())
    assert len(github.sent) == 2
    assert request_row(checkpoints) == ("merged", None, True)


@pytest.mark.parametrize("level", LEVELS)
def test_taken_back_during_the_assessment_it_stops_the_write(checkpoints: Checkpoints, level: str) -> None:
    back = handed(checkpoints, level)
    writer = Writer()
    run(checkpoints, Follows(during=back), writer)
    assert (writer.calls, request_row(checkpoints)) == ([], TAKEN_BACK)
    run(checkpoints, Engine(refuse=("review2",)), writer)  # the next claim assesses the head again and waits for it
    assert (writer.calls, request_row(checkpoints)) == ([], ("refused", executor.FAILED, False))


@pytest.mark.parametrize("before", [0, 1], ids=["before the first send", "before the retry after a 401"])
@pytest.mark.parametrize("level", LEVELS)
def test_taken_back_while_the_token_is_fetched_nothing_more_is_sent(
    checkpoints: Checkpoints, level: str, before: int
) -> None:
    """Between the last check of the pass and the send the writer asks for its token, and once more after a 401."""
    back = handed(checkpoints, level)
    github = GitHub(str(checkpoints.scene.org), [401] * before, during=back, after=before)
    run(checkpoints, Follows(), github.writer())
    assert github.during is None
    assert len(github.sent) == before  # only the one GitHub refused before the word was taken back
    assert request_row(checkpoints) == TAKEN_BACK


def test_a_pull_request_replaced_while_the_token_is_fetched_is_not_merged(checkpoints: Checkpoints) -> None:
    """Another pull request got the number, which the release was never given to."""
    handed(checkpoints, "pull")

    def replaced() -> None:
        checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET node_id = 'PR_new', author = 'somebody-else'")

    github = GitHub(str(checkpoints.scene.org), [], during=replaced)
    run(checkpoints, Follows(), github.writer())
    assert (github.during, github.sent, request_row(checkpoints)) == (None, [], TAKEN_BACK)


@pytest.mark.parametrize("taken", [True, False])
@pytest.mark.parametrize("level", LEVELS)
def test_taken_back_in_the_merge_queue_the_request_leaves_it(checkpoints: Checkpoints, level: str, taken: bool) -> None:
    back = handed(checkpoints, level)
    writer = Writer(answer="enqueued")
    run(checkpoints, Follows(), writer)
    assert request_row(checkpoints) == ("queued", executor.ENQUEUED, True)
    if taken:
        back()
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, Follows(), writer)
    assert len(writer.dequeued) == taken
    assert request_row(checkpoints) == (TAKEN_BACK if taken else ("queued", executor.ENQUEUED, True))
    assert len(writer.calls) == 1


@pytest.mark.parametrize("level", LEVELS)
def test_taken_back_after_the_send_the_merge_stays(checkpoints: Checkpoints, level: str) -> None:
    """A take back that arrives while GitHub answers finds a merge that happened."""
    back = handed(checkpoints, level)
    writer = Writer(during=back)
    run(checkpoints, Follows(), writer)
    assert len(writer.calls) == 1
    assert request_row(checkpoints) == ("merged", None, True)


@pytest.mark.parametrize("level", ["pull", "task"])
def test_one_word_taken_back_while_another_stands_stops_nothing(checkpoints: Checkpoints, level: str) -> None:
    """The three levels are one fact: the organization's setting still lets Review 2 follow."""
    back = handed(checkpoints, level)
    word(checkpoints, "org", given=True)
    github = GitHub(str(checkpoints.scene.org), [200], during=back)
    run(checkpoints, Follows(), github.writer())
    assert (len(github.sent), request_row(checkpoints)) == (1, ("merged", None, True))
