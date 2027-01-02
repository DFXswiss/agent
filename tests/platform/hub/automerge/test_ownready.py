"""The hub's own Ready and the merge are one step (ADR-3487 points 7 and 8, the case DFXswiss/backend#7637): the job that
wrote the Ready keeps the facts of the head from GitHub's answer and the hub's rows alone, and decides the merge in the
same pass (`agent_hub.automerge.ownready`).

Red on the old state: after the Ready the merge waited for its delivery, a builder and four requests to GitHub, or for a
whole build once a read had moved the row again.

The first part runs on the scene of `test_readied` (kept facts of a draft that the real builds made), the second one on
a linked pull request that the job `prflow.ready` takes out of draft."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import hubdecide, hubfacts, ownready, readied
from agent_hub.merging import policy
from agent_hub.merging import requests as merge_requests
from agent_hub.prflow import live
from agent_hub.prflow import ready as ready_job
from agent_hub.pulls import derive
from agent_hub.pulls.told import TOLD
from tests.platform.hub.automerge.support import sha_of
from tests.platform.hub.automerge.test_decision import HEAD as HEAD_KEY
from tests.platform.hub.automerge.test_decision import READ, facts
from tests.platform.hub.automerge.test_decision import ready as linked
from tests.platform.hub.automerge.test_executor_handover import core_repo, request_of
from tests.platform.hub.automerge.test_hubdecide import finished, requests
from tests.platform.hub.automerge.test_hubfacts_requests import HEAD, NUMBER, STORED, Desk, stored
from tests.platform.hub.automerge.test_mirrored import AUTHOR, State, at, gap
from tests.platform.hub.automerge.test_readied import (
    BEFORE,
    CARRIED,
    DRAFT,
    Readied,
    failed_on_the_merge_commit,
    handed,
    kept_fact,
)
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.ghmirror import test_checks as checks
from tests.platform.hub.prflow.test_live import _intent
from tests.platform.hub.prflow.test_ready import NODE, Fixed, Lifecycle

__all__ = ["stored"]


@pytest.fixture(autouse=True)
def fresh_memory(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    TOLD.clear()
    hubfacts.reset()
    hubdecide.WAITING.clear()
    monkeypatch.setattr(hubfacts, "MERGEABLE_WAITS", (0.0, 0.0, 0.0))
    yield
    hubdecide.WAITING.clear()
    policy.set_hand_over(False)
    policy.configure()


def told(draft: Readied, action: str, minute: int, **change: Any) -> dict[str, Any]:
    """GitHub's delivery of the pull request, which names no merge state yet."""
    unknown = {"mergeable": None, "mergeable_state": "unknown", "updated_at": at(minute)}
    pull = {**draft.scene.state.item(), **unknown, **change}
    return {"action": action, "number": NUMBER, "pull_request": pull, "sender": AUTHOR}


def ready_told(draft: Readied) -> None:
    handed(draft, "pull_request", told(draft, "ready_for_review", 6, draft=False))


def known(draft: Readied) -> Readied:
    """The row says of the pull request what GitHub's deliveries say, and the facts knew it."""
    handed(draft, "pull_request", told(draft, "edited", 5))
    draft.due()
    draft.build()
    assert draft.kept()[2] >= draft.changed_at()
    return draft


@pytest.fixture
def draft(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> Readied:
    return known(Readied(stored, monkeypatch))


def followed(draft: Readied, state: str | None = "clean", head: str = HEAD) -> bool:
    """The step after the hub's Ready, which GitHub answered with `head` and its merge `state`; it asks GitHub nothing."""
    asked = draft.github.asked
    found = ownready.follow(draft.stored.desk.hub.pool, draft.scene.clock, draft.key, STORED, head, state)
    assert draft.github.asked == asked
    return found


def out_of_draft(draft: Readied) -> bool:
    [(found,)] = draft.stored.desk.rows("SELECT NOT draft FROM hub.core_pull")
    return bool(found)


def decidable(draft: Readied) -> bool:
    """Whether the kept facts are those of the head out of draft and know the row."""
    found, _built, knew, failure = draft.kept()
    return (found["draft"], found["mergeable"], failure) == (False, True, None) and knew >= draft.changed_at()


def test_the_facts_stay_and_the_merge_is_decided_without_a_request(
    draft: Readied, monkeypatch: pytest.MonkeyPatch
) -> None:
    woken: list[str] = []
    monkeypatch.setattr(merge_requests, "facts_kept", lambda *_: True)
    monkeypatch.setattr(ownready, "wake", woken.append)
    before, built, *_rest = draft.kept()
    decided = len(draft.decided)
    assert followed(draft)
    found, now, *_rest = draft.kept()
    hold = {name: value for name, value in before["ready_hold"].items() if name != "ready"}
    assert found == {**before, "draft": False, "mergeable": True, "ready_hold": {**hold, "newest": None}}
    assert now == built  # the time of the build stays the true one
    assert out_of_draft(draft)
    assert decidable(draft)
    assert draft.decided[decided:] == [[draft.key]]
    assert woken == [merge_requests.EXECUTE_JOB]  # a live merge request waited for these facts
    change = "SELECT from_value, to_value, cause FROM hub.core_pull_change WHERE kind = 'draft'"
    assert draft.stored.desk.rows(change) == [("true", "false", "read")]
    assert readied.DRAFTS.of(draft.key) is None


def test_the_delivery_of_the_ready_says_nothing_new(draft: Readied) -> None:
    """Red before: it moved the row's time once more, and the facts decided nothing until a whole build."""
    assert followed(draft)
    knew = draft.changed_at()
    draft.scene.clock.advance(2)
    ready_told(draft)
    assert draft.changed_at() > knew
    assert decidable(draft)


def test_a_later_change_still_makes_the_facts_old(draft: Readied) -> None:
    assert followed(draft)
    draft.scene.clock.advance(2)
    handed(draft, "pull_request", told(draft, "ready_for_review", 6, draft=False, title="Another title"))
    assert not decidable(draft)


def test_a_delivery_faster_than_the_step_keeps_the_facts_as_well(draft: Readied) -> None:
    draft.scene.clock.advance(2)
    ready_told(draft)
    assert out_of_draft(draft)
    assert not decidable(draft)
    assert followed(draft)
    assert decidable(draft)


def test_a_change_after_a_faster_delivery_is_never_missed(draft: Readied) -> None:
    draft.scene.clock.advance(2)
    ready_told(draft)
    draft.changed()
    assert not followed(draft)
    assert not decidable(draft)


def test_a_restart_between_the_build_and_the_ready_costs_nothing(draft: Readied) -> None:
    """Red before: the memory of the draft's build was gone, so the Ready was followed by a whole build."""
    hubfacts.reset()
    TOLD.clear()
    assert followed(draft)
    assert decidable(draft)


def test_the_hubs_own_status_alone_keeps_no_head_from_its_merge(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    own = checks.status(9, "pending", 2, context=derive.LIGHT_STATUS)
    draft = known(Readied(stored, monkeypatch, State(pull=DRAFT, statuses=[own])))
    assert draft.kept()[0][readied.OWN_OPEN] is True
    assert followed(draft, "unstable")
    assert decidable(draft)
    assert readied.OWN_OPEN not in draft.kept()[0]


DOUBTS: dict[str, Callable[[Readied], object]] = {
    **BEFORE,
    "an approval": kept_fact("{approvals}", "1"),
    "a change the facts miss": lambda draft: draft.changed(),
    "a lost delivery of a check": lambda draft: gap(draft.scene, "check_run", closed_by="expired"),
    "a check of the merge commit": failed_on_the_merge_commit,
    "aged facts": lambda draft: draft.scene.clock.advance(hubfacts.REBUILD_S + 1),
    "a rebuild of the mirror": lambda draft: draft.scene.execute(
        "UPDATE hub.gh_position SET rebuild_requested_at = now() WHERE name = 'projector'"
    ),
    "a failed read": lambda draft: draft.scene.execute("UPDATE hub.core_pull_facts SET failure = 'outdated'"),
    "a repository no longer listed": lambda draft: draft.scene.execute("UPDATE hub.core_repo SET unlisted_at = now()"),
}


def unmoved(draft: Readied, state: str | None = "clean", head: str = HEAD) -> None:
    """The step writes and decides nothing."""
    before, decided = (draft.kept(), draft.changed_at()), len(draft.decided)
    assert not followed(draft, state, head)
    assert (draft.kept(), draft.changed_at()) == before
    assert not out_of_draft(draft)
    assert len(draft.decided) == decided


@pytest.mark.parametrize("name", DOUBTS)
def test_any_doubt_leaves_the_ready_to_its_delivery(draft: Readied, name: str) -> None:
    DOUBTS[name](draft)
    unmoved(draft)


@pytest.mark.parametrize("state", [None, "blocked", "behind", "unstable", "dirty"])
def test_a_merge_state_that_allows_no_merge_leaves_the_ready_to_its_delivery(draft: Readied, state: str | None) -> None:
    """`unstable` with nothing but green checks: something the facts do not know is open."""
    unmoved(draft, state)
    draft.out_of_draft()
    assert draft.build() == CARRIED  # the way of before
    assert decidable(draft)


def test_another_head_than_the_rows_leaves_the_ready_to_its_delivery(draft: Readied) -> None:
    unmoved(draft, head="e" * 40)


@pytest.fixture
def held(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Lifecycle]:
    """A linked pull request that is a draft only because the hub holds it, and the pass of the job that writes its
    Ready, which GitHub answers with the merge state `state`."""
    linked(checkpoints)
    core_repo(checkpoints)
    monkeypatch.setattr(ready_job, "FactsAssessor", Fixed)

    def run(state: str | None, **change: Any) -> Lifecycle:
        desk, head = checkpoints.outbox.desk, sha_of(HEAD_KEY)
        finished(checkpoints, facts(draft=True, mergeable=False, **READ, **change))
        desk.execute("UPDATE hub.core_repo SET github_id = 70 WHERE full_name = 'dfxswiss/agent'")
        desk.execute("UPDATE hub.core_pull SET draft = true, node_id = %s WHERE number = %s", NODE, NUMBER)
        [(repo,)] = desk.rows("SELECT repo_id FROM hub.core_pull WHERE number = %s", NUMBER)
        org, now = UUID(str(desk.org)), desk.hub.clock()
        with desk.hub.pool.connection() as connection, connection.transaction():
            _intent(connection, repo, "ready", now, head=head, mode="hub", org=org)
        lifecycle = Lifecycle(answered=live.Marked(head, state))
        assert ready_job.run_pass(desk.hub.pool, now, live.OrgWriters({org: lifecycle})) == {"done": 1}
        assert len(lifecycle.written) == 1
        return lifecycle

    return run


def test_the_merge_order_follows_the_hubs_own_ready_in_the_same_pass(
    checkpoints: Checkpoints, held: Callable[..., Lifecycle], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every merge condition but the draft was met, so the executor has the merge before the pass of the Ready ends: no
    delivery, no build, no sweep. Red before: no request until the facts were built again."""
    woken: list[str] = []
    monkeypatch.setattr(hubdecide, "wake", woken.append)
    held("clean")
    _ident, origin, kind, state, _key, repo, number, _base = request_of(checkpoints)
    assert (origin, kind, state, repo, number) == ("auto_merge", "hub", "queued", "dfxswiss/agent", NUMBER)
    assert merge_requests.EXECUTE_JOB in woken


@pytest.mark.parametrize(
    ("state", "change"),
    [(None, {}), ("blocked", {}), ("clean", {"guard": "failure"}), ("clean", {"changes_requested": True})],
    ids=["not computed", "blocked", "the guard", "requested changes"],
)
def test_no_merge_condition_is_left_out(
    checkpoints: Checkpoints, held: Callable[..., Lifecycle], state: str | None, change: dict[str, Any]
) -> None:
    held(state, **change)
    assert requests(checkpoints) == 0


def test_a_failure_of_the_step_changes_nothing_of_the_ready(
    checkpoints: Checkpoints, held: Callable[..., Lifecycle], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: Any, **_named: Any) -> bool:
        raise RuntimeError("invented")

    monkeypatch.setattr(ownready, "follow", broken)
    held("clean")
    assert requests(checkpoints) == 0
