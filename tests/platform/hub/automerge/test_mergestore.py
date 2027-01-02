"""U-HUB-automerge (ADR-1153, amendment of 2026-12-30; KONZEPT E-101, E-105; `agent_hub.automerge.asked` and
`agent_hub.automerge.mergestore`): every event that may change by which level Review 2 follows the merge of a pull
request has the answer stored at once, outside the request and in bounded pages, and tells the browsers only then.

Only the tests of the safety net run the job `coordinator.next_steps`. Each other one lets the event happen through the
hub's own entry point and runs one pass of the job the event wakes. `Page` reads the pull request as a browser does when
the frame `pulls` reaches it: so a frame before the new level is stored shows as an old level in `Page.told`.

Red before: the frame of a saved setting went out while the old level was stored, and a new base, a new pull request and
a new link waited for the timer of `coordinator.next_steps`."""

from __future__ import annotations

import json
import time
from collections.abc import Collection, Iterator, Sequence
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Pull, Repo
from agent_hub.automerge import asked, heads, jobs, mergereleases, mergestore, selfmerge
from agent_hub.coordinator import nextstore
from agent_hub.crypto.ids import uuid7
from agent_hub.evaluation import decide
from agent_hub.features import E93_AGENT_DB_AUTHORITY, MERGE_CRITERIA_HUB, MERGE_EXECUTOR, Switches
from agent_hub.mergepolicy.inputs import KEY as INPUTS
from agent_hub.mergepolicy.inputs import config_subset
from agent_hub.merging import basewait
from agent_hub.pulls import core_repos, frames, handoff, sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.queue import DirtyQueue
from agent_hub.pulls.shown import Contended
from agent_hub.webhooks import relay
from agent_hub.webhooks import store as webhook_store
from tests.platform.hub.automerge.support import NUMBER, adopted, github_id, merge_rule, task_release
from tests.platform.hub.automerge.test_decision import facts
from tests.platform.hub.automerge.test_hubdecide import hub_pass
from tests.platform.hub.automerge.test_merge_owners import PROTECTED, authored, on_line, owner_role
from tests.platform.hub.automerge.test_merge_owners import put as put_owner
from tests.platform.hub.automerge.test_mergereleases import (
    NEW_IDS,
    given,
    holds,
    pull_path,
    read,
    replace,
    save,
    task_of,
    task_path,
)
from tests.platform.hub.automerge.test_mergerules import put as put_rule
from tests.platform.hub.automerge.test_mergerules import waiting_for_review_2
from tests.platform.hub.automerge.test_selfmerge import OTHER, fresh_memory, pull_of, switched
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org, fresh_budget, ops
from tests.platform.hub.contexts.test_pr_involvement import done, involve
from tests.platform.hub.mergepolicy.corpus import REPOS
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.pulls.routes.support import Seed
from tests.platform.hub.seeding import storing

__all__ = ["core_org", "fresh_budget", "fresh_memory", "ops", "owner_role"]  # the fixtures of its neighbours

Shown = tuple[str | None, bool]
GITHUB = "DFXswiss/API"
"""`OTHER` as GitHub writes it."""


@pytest.fixture(autouse=True)
def fresh_asked() -> Iterator[None]:
    def reset() -> None:
        asked.ASKED.clear()
        decide._ASKED.clear()
        decide._EVERY[0] = False

    reset()
    yield
    reset()


class Page:
    """The page of one pull request: what it reads whenever the frame `pulls` reaches its organization."""

    def __init__(self, checkpoints: Checkpoints) -> None:
        self.checkpoints = checkpoints
        self.told: list[Shown] = []

    @property
    def context(self) -> Any:
        return self.checkpoints.outbox.desk.hub.app.state.hub

    def shown(self, number: int = NUMBER) -> Shown:
        """The level and whether the pull request takes a release, as the read answers them now."""
        found = read(self.checkpoints, pull_path(self.checkpoints, number=number))
        return found["level"], found["releasable"]

    def send(self, orgs: Collection[Any]) -> list[UUID]:
        if str(self.checkpoints.scene.org) in {str(org) for org in orgs}:
            self.told.append(self.shown())
        return [UUID(str(org)) for org in orgs]

    def run(self) -> int:
        """The pass the event wakes."""
        return mergestore.run_job(self.context)

    def settle(self) -> None:
        """Everything the test's own preparation changed is stored."""
        asked.every()
        self.run()
        self.told.clear()


@pytest.fixture
def page(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> Page:
    found = Page(checkpoints)
    monkeypatch.setattr(frames, "send", found.send)
    return found


def taken() -> list[asked.Key]:
    """What is asked for now, the oldest first; the queue is empty after it."""
    found = []
    while (item := asked.ASKED.take()) is not None:
        found.append(item[0])
    return found


# --------------------------------------------------------------------------------------------- the settings


def test_a_saved_rule_is_stored_before_the_pages_are_told(checkpoints: Checkpoints, page: Page) -> None:
    waiting_for_review_2(checkpoints)
    page.settle()
    assert page.shown() == (None, True)
    assert put_rule(checkpoints, repo=OTHER)[0] == 200
    assert (page.shown(), page.told) == ((None, True), [])  # the request stores no answer and tells nobody yet
    page.run()
    assert page.told == [("org", True)]
    assert put_rule(checkpoints, repo=OTHER, merge_after="both")[0] == 200
    page.run()
    assert page.told == [("org", True), (None, True)]
    # a change that concerns no open pull request: the pages show the setting itself, so they are told all the same
    assert put_rule(checkpoints, repo=OTHER, base="next")[0] == 200
    page.run()
    assert len(page.told) == 3
    assert put_rule(checkpoints, repo=OTHER, base="next")[0] == 200  # unchanged: nothing asked, nothing told
    assert (page.run(), len(page.told)) == (0, 3)


def test_the_release_of_a_task_is_stored_outside_its_request_in_bounded_pages(
    checkpoints: Checkpoints, page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request writes the release and its audit row alone, however many pull requests the task has."""
    waiting_for_review_2(checkpoints)
    desk, task = checkpoints.outbox.desk, task_of(checkpoints)
    repo = str(pull_of(checkpoints)[0])
    seed = Seed(desk.hub.pool, desk.org, desk.hub.clock())
    for number in range(NUMBER + 1, NUMBER + 5):
        seed.pull(repo, number)
        adopted(desk, repo, task, number)
    page.settle()
    sizes: list[int] = []
    kept = mergereleases.store

    def store(connection: Any, pulls: Sequence[UUID], now: Any) -> dict[UUID, UUID]:
        sizes.append(len(pulls))
        return kept(connection, pulls, now)

    monkeypatch.setattr(mergereleases, "store", store)
    monkeypatch.setattr(mergestore, "PAGE", 2)
    for wanted, shown in (("review1", ("task", True)), ("inherit", (None, True))):
        assert save(checkpoints, task_path(task), wanted)[0] == 200
        assert (sizes, page.told) == ([], [])
        assert page.run() == 1
        assert (sizes, page.told) == ([2, 2, 1], [shown])
        assert {page.shown(number) for number in range(NUMBER, NUMBER + 5)} == {shown}
        sizes.clear()
        page.told.clear()
    asked.repos([UUID(repo)])  # the pages of a repository alike; nothing changed, so nobody is told
    page.run()
    assert (sizes, page.told) == ([2, 2, 1], [])


def test_the_release_of_a_pull_request_is_shown_with_its_own_save(checkpoints: Checkpoints, page: Page) -> None:
    waiting_for_review_2(checkpoints)
    page.settle()
    assert save(checkpoints, pull_path(checkpoints))[1]["level"] == "pull"
    assert page.told == [("pull", True)]
    assert taken() == [(asked.LINKED, OTHER, NUMBER)]  # so a pass that read before the save has no last word


# --------------------------------------------------------------------------------------------- the pull request


def deliver(checkpoints: Checkpoints, action: str, at: int, *, lacks: str = "", **pull: Any) -> None:
    """GitHub's `pull_request` delivery of `GITHUB`, without its field `lacks`, handed to the reader and enqueued as the
    relay does it."""
    repo = Repo("DFXswiss", "API", 7, 70, "Organization", False, "main", None, 0)
    repo.refs["refs/heads/feature"], repo.refs["refs/heads/develop"] = "a" * 40, "d" * 40
    values: dict[str, Any] = {
        "number": NUMBER,
        "id": 1200,
        "title": "Add a thing",
        "body": None,
        "head": "feature",
        "base": "develop",
        "draft": False,
        "state": "open",
        "user": "octocat",
        "created": 1000,
        "labels": [],
    }
    payload = gh.pull_request(repo, Pull(**{**values, **pull}), action, int(time.time()) + 3600 + at)
    payload["pull_request"].pop(lacks, None)
    desk = checkpoints.outbox.desk
    with storing(desk.hub.pool) as connection:
        reads = handoff.hand_off_safely(connection, "pull_request", payload, 900 + at, desk.hub.clock())
    assert reads
    handoff.enqueue(reads, DirtyQueue())


def test_a_changed_base_shows_with_its_delivery(checkpoints: Checkpoints, page: Page) -> None:
    waiting_for_review_2(checkpoints)
    merge_rule(checkpoints.outbox.desk, OTHER)
    page.settle()
    assert page.shown() == ("org", True)
    steps: list[tuple[str, Shown]] = [("staging", (None, False)), ("next", (None, True)), ("develop", ("org", True))]
    for at, (base, shown) in enumerate(steps):
        deliver(checkpoints, "edited", at, base=base)
        page.run()
        assert page.told == [shown], base
        page.told.clear()


def test_a_new_and_a_reopened_pull_request_show_with_their_delivery(checkpoints: Checkpoints, page: Page) -> None:
    waiting_for_review_2(checkpoints)
    desk, new = checkpoints.outbox.desk, NUMBER + 90
    merge_rule(desk, OTHER)
    page.settle()
    deliver(checkpoints, "opened", 0, number=new, id=9900)
    assert page.shown(new) == (None, False)  # nothing is stored yet
    page.run()
    assert (page.shown(new), len(page.told)) == (("org", True), 1)
    deliver(checkpoints, "closed", 1, number=new, id=9900, state="closed", closed=2000)
    page.run()
    merge_rule(desk, OTHER, "both")
    asked.org(desk.org)  # the rule's own event goes over the open pull requests
    page.run()
    deliver(checkpoints, "reopened", 2, number=new, id=9900)
    page.run()
    assert page.shown(new) == (None, True)


def held_ids(checkpoints: Checkpoints) -> tuple[Any, Any]:
    """GitHub's IDs of the pull request as the hub holds them."""
    [found] = checkpoints.outbox.desk.rows("SELECT node_id, github_id FROM hub.core_pull WHERE number = %s", NUMBER)
    return found[0], found[1]


@pytest.mark.parametrize("older", [False, True], ids=["a newer time", "an older time"])
@pytest.mark.parametrize("level", ["pull", "task"])
def test_a_late_delivery_of_the_replaced_pull_request_brings_no_release_back(
    checkpoints: Checkpoints, page: Page, level: str, *, older: bool
) -> None:
    """ADR-1153: a delivery that names another pull request than the one last read leaves the row without IDs until a
    read confirms them, so no release counts meanwhile. Whatever GitHub's times say, and however many of them come."""
    given(checkpoints, level)
    replace(checkpoints, NEW_IDS)  # the reader found the replacement
    if older:
        replace(checkpoints, "updated_at = now() + interval '1 day'")
    page.settle()
    assert (holds(checkpoints), page.shown()) == ((False, False), (None, True))
    for at in range(2):
        deliver(checkpoints, "edited", at, id=111)
        assert (holds(checkpoints), held_ids(checkpoints)) == ((False, False), (None, None))
        page.run()
        assert page.shown() == (None, True)
    replace(checkpoints, NEW_IDS)  # the read queued with the delivery
    assert holds(checkpoints) == (False, False)


@pytest.mark.parametrize("lacks", ["", "user"], ids=["a whole one", "one without an author"])
@pytest.mark.parametrize("level", ["pull", "task"])
def test_the_first_delivery_of_a_replacement_ends_every_release_at_once(
    checkpoints: Checkpoints, page: Page, level: str, lacks: str
) -> None:
    """The stored level and the page follow the delivery, also one of which nothing but the IDs can be read, and the
    read that brings the new IDs gives no release back."""
    given(checkpoints, level)
    page.settle()
    assert (holds(checkpoints), page.shown()) == ((True, True), (level, True))
    deliver(checkpoints, "opened", 0, lacks=lacks, id=222)
    assert (holds(checkpoints), held_ids(checkpoints)) == ((False, False), (None, None))
    page.run()
    assert page.told == [(None, True)]
    replace(checkpoints, NEW_IDS)
    assert holds(checkpoints) == (False, False)


@pytest.mark.parametrize("level", ["pull", "task"])
def test_a_delivery_of_the_released_pull_request_keeps_its_release(
    checkpoints: Checkpoints, page: Page, level: str
) -> None:
    """Also where the row is from before the hub kept GitHub's database ID, which the delivery then brings."""
    given(checkpoints, level)
    page.settle()
    deliver(checkpoints, "edited", 0, id=111)
    page.run()
    assert (holds(checkpoints), page.shown(), page.told) == ((True, True), (level, True), [])
    replace(checkpoints, "github_id = NULL")
    assert holds(checkpoints) == ((True, True) if level == "pull" else (False, False))
    deliver(checkpoints, "edited", 1, id=111)
    assert (holds(checkpoints), held_ids(checkpoints)) == ((True, True), ("PR_111", 111))


def test_a_new_link_to_a_released_task_shows_at_once(
    checkpoints: Checkpoints, ops: Ops, core_org: CoreOrg, page: Page
) -> None:
    desk = checkpoints.outbox.desk
    seed = Seed(desk.hub.pool, desk.org, desk.hub.clock())
    seed.pull(seed.repo(OTHER), NUMBER, node_id="PR_7", github_id=github_id())
    selfmerge._BOUND[0] = True
    core_org(ops.scene.org)
    task, session = ops.session()
    assert save(checkpoints, task_path(task))[0] == 200
    page.settle()
    assert page.shown() == (None, True)
    created = done(ops, session, "github.create_pull_request")
    asked.ASKED.clear()
    pull = {"repo": GITHUB, "number": NUMBER, "id": github_id()}
    assert involve(ops, session, created, "created", pull=pull) == (200, {"replayed": False})
    page.run()
    assert page.told == [("task", True)]
    assert involve(ops, session, created, "created", pull=pull) == (200, {"replayed": True})
    assert taken() == []  # a replay writes no link


def test_a_repository_that_becomes_a_core_repository_shows_with_the_list(
    checkpoints: Checkpoints, page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = checkpoints.outbox.desk
    seed = Seed(desk.hub.pool, desk.org, desk.hub.clock())
    seed.pull(seed.repo(OTHER, coordinated=False), NUMBER)
    selfmerge._BOUND[0] = True
    merge_rule(desk, OTHER)
    asked.every()
    told: list[Any] = []
    monkeypatch.setattr(frames, "send", told.extend)  # the page has no answer for it yet
    monkeypatch.setattr(frames, "tell_org", lambda _connection, org: told.append(org))
    page.run()
    told.clear()
    monkeypatch.setattr(core_repos, "load", lambda: (CoreRepo(GITHUB, None, ("develop",)),))
    config = SimpleNamespace(core_repos_org=desk.org, core_repo_aliases={})
    context = SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock, config=config)
    result = sync.sync_repos(context)
    assert result is not None
    assert result.turned == (OTHER,)
    assert [str(org) for org in told] == [str(desk.org)]  # its branch is listed
    told.clear()
    page.run()
    assert (page.shown(), [str(org) for org in told]) == (("org", True), [str(desk.org)])
    sync.sync_repos(context)
    assert taken() == []  # a list that changed nothing asks for nothing


# --------------------------------------------------------------------------------------------- whose work it is


def owners_own(checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], page: Page) -> str:
    """A merge owner's pull request from their own account, under a rule for the pull requests of admins; the ID of its
    repository."""
    switched(checkpoints, facts(**PROTECTED), repo=OTHER)
    authored(checkpoints, owner_role, "confirmed")
    merge_rule(checkpoints.outbox.desk, OTHER, pulls_of="admins")
    page.settle()
    assert page.shown() == ("org", True)
    return str(pull_of(checkpoints)[0])


def test_a_person_of_the_merge_owners_is_stored_before_the_pages_are_told(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], page: Page
) -> None:
    owners_own(checkpoints, owner_role, page)
    for merges, shown in ((False, (None, True)), (True, ("org", True))):
        assert put_owner(checkpoints, checkpoints.scene.admin.id, merges)[0] == 200
        assert page.told == []
        page.run()
        assert page.told == [shown]
        page.told.clear()


def test_a_sign_against_the_proof_and_its_new_confirmation_show_at_once(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], page: Page
) -> None:
    """A delivery that names another repository takes the proof of the head, the reader's confirmation gives it back,
    and a proof that got too old ends with the hub's own pass."""
    repo = owners_own(checkpoints, owner_role, page)
    desk = checkpoints.outbox.desk
    named = {"id": 777, "full_name": GITHUB, "owner": {"login": "DFXswiss"}}
    body = json.dumps({"action": "created", "repository": named}).encode()
    delivery = webhook_store.Stored(0, str(uuid7()), uuid4(), "repository", body, desk.hub.clock(), webhook_store.OWNER)
    with storing(desk.hub.pool) as connection:
        _fed, reads, _arrival = relay._hand_on(connection, delivery, desk.hub.clock())
    handoff.enqueue(reads, DirtyQueue())
    page.run()
    assert page.told == [(None, True)]
    desk.hub.clock.advance(heads.WINDOW_S + 1)
    on_line(checkpoints)
    heads.decide_again(UUID(repo))  # as the reader calls it after the commit of its answer
    page.run()
    assert page.told == [(None, True), ("org", True)]
    desk.hub.clock.advance(heads.MAX_AGE_S + 1)
    hub_pass(checkpoints)
    page.run()
    assert page.told[-1] == (None, True)


def test_a_transaction_asks_for_what_it_marked_after_its_commit_alone() -> None:
    """`asked.after_commit`, as the merge executor and the hub's Ready use it."""
    repo = uuid4()
    seen: list[bool] = []

    class Transaction:
        def __enter__(self) -> None: ...

        def __exit__(self, *_error: object) -> None:
            seen.append(asked.ASKED.idle())

    def run(error: Exception | None) -> None:
        with asked.after_commit() as marked, Transaction():
            marked.append(repo)
            if error is not None:
                raise error

    run(None)
    assert (seen, taken()) == ([True], [(asked.REPO, repo)])
    with pytest.raises(psycopg.OperationalError):
        run(psycopg.OperationalError("rolled back"))
    assert taken() == []


def test_an_append_to_the_organizations_log_asks_for_its_pull_requests(checkpoints: Checkpoints) -> None:
    """A member who came, went or changed the role: the scene was built by such appends
    (`orgs.routes.publish_append`)."""
    assert (asked.ORG, UUID(str(checkpoints.scene.org))) in taken()


# --------------------------------------------------------------------------------------------- the pass


def test_what_only_the_safety_net_finds_is_logged_as_a_defect_of_the_event_path(
    checkpoints: Checkpoints, page: Page, caplog: pytest.LogCaptureFixture
) -> None:
    """KONZEPT E-105 point 6: a rule written past every event is stored by the job `coordinator.next_steps` and logged;
    one whose event asked for the answers is not, also when that job comes first."""
    waiting_for_review_2(checkpoints)
    page.settle()
    nextstore.run_job(page.context)
    found = "no event asked for it, a defect of the event path"
    assert found not in caplog.text
    assert put_rule(checkpoints, repo=OTHER)[0] == 200
    nextstore.run_job(page.context)
    assert (page.shown(), found in caplog.text) == (("org", True), False)
    page.run()
    merge_rule(checkpoints.outbox.desk, OTHER, "both")
    nextstore.run_job(page.context)
    assert (page.shown(), found in caplog.text) == ((None, True), True)


@pytest.mark.parametrize("net_first", [True, False])
@pytest.mark.parametrize("changed", ["rule", "owner"])
def test_a_changed_level_orders_the_next_stored_decision_whichever_job_stores_it_first(
    checkpoints: Checkpoints,
    owner_role: psycopg.Connection[Any],
    page: Page,
    monkeypatch: pytest.MonkeyPatch,
    changed: str,
    *,
    net_first: bool,
) -> None:
    """KONZEPT E-105: after a change of the organization's merge rule or of a merge owner the pull request is named to
    the job of the stored decisions once, by the job that stored the new level and after its commit. Red before where
    the safety net came first: it named nothing, and the event's own pass found no change any more, so the stored
    decision waited for the 60-second batch."""
    before: Shown = (None, True)
    after: Shown = ("org", True)
    if changed == "rule":
        waiting_for_review_2(checkpoints)
        page.settle()
    else:
        owners_own(checkpoints, owner_role, page)
        before, after = after, before
    nextstore.run_job(page.context)
    named: list[tuple[tuple[UUID, int], Shown]] = []
    # the page reads on a connection of its own, so it sees only what was committed before the pull request was named
    monkeypatch.setattr(decide, "again", lambda repo_id, number: named.append(((repo_id, number), page.shown())))
    if changed == "rule":
        assert put_rule(checkpoints, repo=OTHER)[0] == 200
    else:
        assert put_owner(checkpoints, checkpoints.scene.admin.id, False)[0] == 200
    assert (page.shown(), named) == (before, [])
    expected = [((UUID(str(pull_of(checkpoints)[0])), NUMBER), after)]
    for net in (net_first, not net_first):
        if net:
            nextstore.run_job(page.context)
        else:
            page.run()
        assert named == expected


def test_the_safety_net_names_what_it_stored_after_its_commit_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """A page of `coordinator.next_steps` names a changed level after its commit; of a page taken again one by one only
    what could be worked out, and nothing where another hub holds the organization and the page rolls back."""
    fine, failing, org, repo = uuid4(), uuid4(), uuid4(), uuid4()
    held = [False]
    seen: list[object] = []

    def keep(_connection: Any, pulls: Sequence[UUID], _now: Any, *, records: bool) -> nextstore.Kept:
        del records
        if failing in pulls:
            raise ValueError("cannot work it out")
        return {fine: org}, set(pulls), [(repo, NUMBER)]

    def written(_context: Any, _orgs: Any, work: Any) -> Any:
        found = work(None)
        if held[0]:
            raise Contended
        seen.append("commit")
        return found

    monkeypatch.setattr(nextstore, "keep", keep)
    monkeypatch.setattr(nextstore, "_written", written)
    monkeypatch.setattr(decide, "again", lambda repo_id, number: seen.append((repo_id, number)))
    features = SimpleNamespace(enabled=lambda _name: False)
    context = SimpleNamespace(config=SimpleNamespace(features=features), clock=lambda: None)
    assert nextstore._page(context, {fine: org, failing: org}) == ({fine: org}, {fine})
    assert seen == ["commit", (repo, NUMBER)]
    held[0] = True
    seen.clear()
    assert nextstore._page(context, {fine: org}) == ({}, set())
    assert seen == []


def test_an_ask_that_failed_is_kept_and_told_later(
    checkpoints: Checkpoints, page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting_for_review_2(checkpoints)
    page.settle()
    assert put_rule(checkpoints, repo=OTHER)[0] == 200

    def broken(*_args: Any) -> Any:
        raise psycopg.OperationalError("the database does not answer")

    with monkeypatch.context() as patch:
        patch.setattr(mergereleases, "store", broken)
        with pytest.raises(psycopg.OperationalError):
            page.run()
    assert page.told == []
    assert page.run() == 1
    assert page.told == [("org", True)]


def test_the_queue_is_bounded_and_drops_nothing() -> None:
    found, org = asked.Asked(), uuid4()
    found.ask((asked.ORG, org), (org,))
    for number in range(asked.KEYS_MAX - 1):
        found.ask((asked.LINKED, OTHER, number))
    assert found.take() == ((asked.ORG, org), frozenset({org}))
    found.ask((asked.ORG, org), (org,))
    found.ask((asked.LINKED, OTHER, asked.KEYS_MAX))
    told = frozenset({org})
    every = [(asked.EVERY,), (asked.ENDED,)]
    assert [found.take() for _ in range(4)] == [*((key, told) for key in ((asked.RELEASES,), *every)), None]
    for kind in (asked.PULL, asked.MIRRORED):  # none of a release, but each may be a pull request that ended
        for number in range(asked.KEYS_MAX + 1):
            found.ask((kind, 1, number))
        assert [found.take() for _ in range(3)] == [*((key, frozenset()) for key in every), None]
    found.ask((asked.RELEASES,))
    for number in range(asked.KEYS_MAX):  # it runs over again before its releases were worked out
        found.ask((asked.MIRRORED, 1, number))
    assert [item and item[0] for item in (found.take() for _ in range(4))] == [(asked.RELEASES,), *every, None]


def test_a_queue_that_ran_over_still_decides_every_release_and_stores_closed_ones(
    checkpoints: Checkpoints, page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4556, KONZEPT E-105. Red before: the queue became `EVERY`, which found no change of the release the
    save stored itself, so its decision waited for the 60-second batch, and left out the closed pull request of the
    released task. A merge request that waits for a commit of the mirror is looked at before all the releases."""
    waiting_for_review_2(checkpoints)
    desk, repo = checkpoints.outbox.desk, pull_of(checkpoints)[0]
    closed, own, other = range(NUMBER + 1, NUMBER + 4)
    seed = Seed(desk.hub.pool, desk.org, desk.hub.clock())
    seed.pull(str(repo), closed, state="merged")
    seed.pull(str(repo), own, node_id="PR_own")
    seed.pull(str(repo), other)
    adopted(desk, str(repo), task_of(checkpoints), closed)
    for _ in range(3):  # released tasks without a pull request end no round of pages and repeat none
        task_release(desk, str(uuid7()), str(checkpoints.scene.admin.id))
        task_release(desk, str(uuid4()), str(checkpoints.scene.admin.id))
    page.settle()
    monkeypatch.setattr(asked, "KEYS_MAX", 2)
    monkeypatch.setattr(mergestore, "PAGE", 1)
    named: list[tuple[UUID, int]] = []
    monkeypatch.setattr(decide, "again", lambda repo_id, number: named.append((repo_id, number)))
    looks: list[int] = []  # how many pull requests were named before each look of the merge executor
    monkeypatch.setattr(basewait, "moved", lambda: looks.append(len(named)))
    for wanted, of_task, of_pull in (("review1", "task", "pull"), ("inherit", None, None)):
        assert save(checkpoints, task_path(task_of(checkpoints)), wanted)[0] == 200
        assert save(checkpoints, pull_path(checkpoints, number=own), wanted)[0] == 200
        asked.org(desk.org)
        looks.clear()
        assert page.run() == 3
        assert sorted(named) == [(repo, number) for number in (NUMBER, closed, own)]
        assert looks == [0, 3]
        levels = [page.shown(number) for number in (NUMBER, closed, own, other)]
        assert levels == [(of_task, True), (of_task, True), (of_pull, True), (None, True)]
        named.clear()


@pytest.mark.parametrize("kind", [asked.PULL, asked.MIRRORED])
def test_an_overrun_of_single_pull_requests_alone_stores_the_answers_of_closed_ones(
    checkpoints: Checkpoints, page: Page, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Review 2 of #5053, KONZEPT E-105. Red before: an overrun without the ask of a release became `EVERY` alone, so a
    closed pull request kept the old stored level for good: here one whose release no longer holds, since another pull
    request has the number, and one without a release whose level the organization's rule gave."""
    waiting_for_review_2(checkpoints)
    desk, repo = checkpoints.outbox.desk, pull_of(checkpoints)[0]
    released, ruled = NUMBER + 1, NUMBER + 2
    seed = Seed(desk.hub.pool, desk.org, desk.hub.clock())
    seed.pull(str(repo), released, state="merged", node_id="PR_released")
    seed.pull(str(repo), ruled, state="closed")
    merge_rule(desk, OTHER)
    assert save(checkpoints, pull_path(checkpoints, number=released))[0] == 200
    asked.ask([(asked.ENDED,)])
    page.settle()
    assert [page.shown(number) for number in (released, ruled)] == [("pull", True), ("org", True)]
    desk.execute("UPDATE hub.core_pull SET node_id = 'PR_another' WHERE number = %s", released)
    desk.execute("UPDATE hub.core_pull SET base = 'staging' WHERE number = %s", ruled)
    decide._ASKED.clear()
    monkeypatch.setattr(asked, "KEYS_MAX", 2)
    monkeypatch.setattr(mergestore, "PAGE", 1)
    asked.ask([(kind, repo if kind == asked.PULL else 1, number) for number in (released, ruled, NUMBER)])
    assert page.run() == 2
    assert [page.shown(number) for number in (released, ruled)] == [("org", True), (None, False)]
    assert set(decide._ASKED) == {(repo, released), (repo, ruled)}


def ended_ones(checkpoints: Checkpoints, page: Page, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Three pull requests that ended, whose stored answers a rule changed past every event, in pages of one; how many
    pages of them were read, as the only element."""
    waiting_for_review_2(checkpoints)
    desk, repo = checkpoints.outbox.desk, pull_of(checkpoints)[0]
    seed = Seed(desk.hub.pool, desk.org, desk.hub.clock())
    for number in range(NUMBER + 1, NUMBER + 4):
        seed.pull(str(repo), number, state="merged")
    asked.ask([(asked.ENDED,)])
    page.settle()
    merge_rule(desk, OTHER)
    monkeypatch.setattr(mergestore, "PAGE", 1)
    count, kept = [0], mergestore._page

    def counted(context: Any, statement: Any, values: Any, **how: Any) -> Any:
        count[0] += statement == mergestore._ENDED
        return kept(context, statement, values, **how)

    monkeypatch.setattr(mergestore, "_page", counted)
    return count


def test_an_ask_during_the_walk_over_the_ended_ones_waits_for_one_page(
    checkpoints: Checkpoints, page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-105. Red before: the walk went through its last page before any frame and before the next ask."""
    count = ended_ones(checkpoints, page, monkeypatch)
    told: list[tuple[int, Shown]] = []  # the pages of the ended ones read by then, and what the open one shows

    def send(orgs: Collection[Any]) -> list[UUID]:
        if found := page.send(orgs):
            told.append((count[0], page.told[-1]))
            if len(told) == 1:  # during the walk: after its first page
                asked.org(checkpoints.outbox.desk.org)
            return found
        return []

    monkeypatch.setattr(frames, "send", send)
    asked.ask([(asked.ENDED,)])
    assert page.run() == 2  # a walk of several turns is one ask
    assert told == [(1, (None, True)), *((read, ("org", True)) for read in (1, 2, 3))]
    assert [page.shown(number) for number in range(NUMBER, NUMBER + 4)] == [("org", True)] * 4
    assert count == [4]  # the last one finds no more


def test_the_walk_over_the_ended_ones_goes_on_with_the_page_that_failed(
    checkpoints: Checkpoints, page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    count, store = ended_ones(checkpoints, page, monkeypatch), mergereleases.store

    def broken(connection: Any, pulls: Any, now: Any) -> Any:
        if count[0] == 2:
            raise psycopg.OperationalError("the database does not answer")
        return store(connection, pulls, now)

    monkeypatch.setattr(mergereleases, "store", broken)
    asked.ask([(asked.ENDED,)])
    with pytest.raises(psycopg.OperationalError):
        page.run()
    assert len(page.told) == 1
    assert (page.run(), count, len(page.told)) == (1, [5], 3)


def test_the_rest_of_the_ended_ones_is_no_ask_beside_all_of_them() -> None:
    found, org, after = asked.Asked(), uuid4(), uuid4()
    found.ask((asked.ENDED, after))
    assert found.take() == ((asked.ENDED, after), frozenset())
    found.ask((asked.ENDED,))  # the queue ran over during a page
    found.ask((asked.ENDED, after), (org,))
    assert [found.take(), found.take()] == [((asked.ENDED,), frozenset({org})), None]


def test_no_decision_of_a_release_is_lost_where_both_queues_run_over(
    checkpoints: Checkpoints, page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5053, KONZEPT E-105. Red before: the pass after the overrun named every release to
    `decide.again`, which kept the newest names only and dropped the oldest ones without a word, so their decisions
    waited for the 60-second batch, and that of an ended pull request for ever. Here with the real receiver."""
    waiting_for_review_2(checkpoints)
    desk, repo = checkpoints.outbox.desk, pull_of(checkpoints)[0]
    others = range(NUMBER + 1, NUMBER + 5)
    seed = Seed(desk.hub.pool, desk.org, desk.hub.clock())
    for number in others:
        seed.pull(str(repo), number, node_id=f"PR_{number}")
    config = Jsonb({INPUTS: {"config": config_subset(REPOS[1].config()), "release_gate": None}})
    desk.execute("UPDATE hub.core_pull_facts SET facts = facts || %s WHERE number = %s", config, NUMBER)
    with desk.hub.pool.connection() as connection, connection.transaction():
        decide.decide_switched(
            connection, repo, NUMBER, desk.hub.clock(), Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB}))
        )
    desk.execute("UPDATE hub.core_pull SET state = 'merged' WHERE number = %s", NUMBER)
    page.settle()
    features = Switches("dev", frozenset({E93_AGENT_DB_AUTHORITY}))
    context = SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock, config=SimpleNamespace(features=features))
    decided: list[int] = []

    def one(_connection: Any, _repo: UUID, number: int, *_args: Any, **_told: Any) -> str:
        decided.append(number)
        return "wait"

    monkeypatch.setattr(asked, "KEYS_MAX", 2)
    monkeypatch.setattr(decide, "ASKED_MAX", 2)
    monkeypatch.setattr(decide, "BATCH", 2)
    monkeypatch.setattr(decide, "decide_switched", one)
    decide.sweep(context, batch=False)  # what the preparation named
    decided.clear()
    for number in (NUMBER, *others):
        assert save(checkpoints, pull_path(checkpoints, number=number))[0] == 200
    page.run()
    decide.sweep(context, batch=False)
    assert set(decided) == {NUMBER, *others}
    decided.clear()
    decide.sweep(context, batch=False)
    assert decided == []


def test_the_same_ask_waits_once_and_keeps_whom_to_tell() -> None:
    org, task = uuid4(), uuid4()
    asked.org(org, tell=True)
    asked.org(str(org))
    asked.task(task, org)
    assert asked.ASKED.take() == ((asked.ORG, org), frozenset({org}))
    assert asked.ASKED.take() == ((asked.TASK, task), frozenset({org}))
    assert asked.ASKED.take() is None


def test_an_ask_wakes_the_job_and_a_pass_without_one_reads_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    woken: list[str] = []
    monkeypatch.setattr(asked, "wake", woken.append)
    asked.repos([])
    assert (woken, mergestore.run_job(None)) == ([], 0)  # no context: no statement could run
    asked.every()
    assert woken == [asked.JOB]
    assert [job.wakeable for job in jobs.JOBS if job.name == asked.JOB] == [True]
