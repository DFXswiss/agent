"""A finished pull request is decided at once (ADR-3487, the case DFXswiss/agent#3449): its Ready keeps the facts of the
same head (`agent_hub.automerge.readied`), a merge state GitHub still computes is read again and never decided on
(`hubfacts.computed`, `decidable`), and what follows a build follows it at once (`hubfacts._follow`).

Red on the old state: the Ready alone built every fact anew, the reader's builds took "not computed yet" for "not
mergeable", and a pass decided only after its last build.

The scene is the one of `test_hubfacts_unchanged`: the real passes of builds against one state of GitHub."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub.automerge import hubdecide, hubfacts, ignores, mirrored, readied, review_columns, standing, unchanged
from agent_hub.coordinator import noted
from agent_hub.merging import requests
from agent_hub.pulls import derive, handoff
from agent_hub.pulls.github_app import GitHubAppError, KeptAnswers, RestAnswer
from agent_hub.pulls.told import TOLD
from tests.platform.hub.automerge.test_hubfacts_device_parity import base as base_of
from tests.platform.hub.automerge.test_hubfacts_lifecycle import built as finished_build
from tests.platform.hub.automerge.test_hubfacts_requests import HEAD, NUMBER, PULL, REPO, STORED, Desk, stored
from tests.platform.hub.automerge.test_hubfacts_told import told_scene
from tests.platform.hub.automerge.test_hubfacts_unchanged import NEXT, OWN, Lane, red
from tests.platform.hub.automerge.test_merge_inputs_lifecycle import FINISHED, _many, _row
from tests.platform.hub.automerge.test_mirrored import (
    AUTHOR,
    HIDDEN,
    HUMAN,
    MERGE,
    PASSED,
    PERSON,
    STATES,
    Scene,
    State,
    at,
    gap,
    listed,
    ordinary,
)
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.ghmirror import test_checks as checks

__all__ = ["stored"]
DRAFT = {"draft": True, "mergeable_state": "draft"}
CARRIED = 4
"""The requests of a Ready right after its delivery: the pull request, and the check runs, the statuses and the workflow
runs of its merge commit, which the ledger does not prove yet."""


@pytest.fixture(autouse=True)
def fresh_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    TOLD.clear()
    hubfacts.reset()
    monkeypatch.setattr(hubfacts, "MERGEABLE_WAITS", (0.0, 0.0, 0.0))


class Readied(Lane):
    """The kept facts of a draft, which a delivery then takes out of draft."""

    def __init__(self, stored: Desk, monkeypatch: pytest.MonkeyPatch, state: State | None = None) -> None:
        super().__init__(Scene(stored, monkeypatch, state or State(pull=DRAFT)), monkeypatch)
        self.key = (stored.repo, NUMBER)
        self.github.world.answers[f"/repos/{REPO}/collaborators/person/permission"] = {"permission": "write"}
        self.scene.reader(review1_on_head=True, review1_result="no_defect")
        self.ready()
        facts = self.kept()[0]
        assert (facts["draft"], facts["draft_hold"], facts["mergeable"]) == (True, "none", False)

    def changed_at(self) -> datetime:
        [(found,)] = self.stored.desk.rows("SELECT changed_at FROM hub.core_pull")
        moved: datetime = found
        return moved

    def out_of_draft(self, **answer: Any) -> None:
        """The delivery of the Ready: the mirror, the reader's row and the note (`handoff`), and GitHub's `answer`."""
        self.scene.clock.advance(2)
        self.scene.healthy(ahead=0)
        self.stored.reconciled(self.scene.clock())
        item = {**self.scene.state.item(), "draft": False, "mergeable_state": "clean", "updated_at": at(6)}
        self.github.world.answers[PULL] = {**item, **answer}
        told = {**item, "mergeable": None, "mergeable_state": "unknown"}
        payload = {"action": "ready_for_review", "number": NUMBER, "pull_request": told, "sender": AUTHOR}
        self.stored.deliver(("pull_request", payload))
        before = self.changed_at()
        self.scene.reader(draft=False)
        self.scene.execute(
            "UPDATE hub.core_pull SET changed_at = GREATEST(changed_at, read_at, %s) + interval '1 second'", before
        )
        TOLD.readied(self.key, before, self.changed_at())
        TOLD.tell([self.key])


@pytest.fixture
def draft(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> Readied:
    return Readied(stored, monkeypatch)


@pytest.mark.parametrize("told", [True, False], ids=["event", "reader"])
def test_a_ready_keeps_the_facts_of_the_head_without_a_build(
    draft: Readied, monkeypatch: pytest.MonkeyPatch, told: bool
) -> None:
    before, built, _knew, _failure = draft.kept()
    woken: list[str] = []
    monkeypatch.setattr(requests, "facts_kept", lambda *_: True)
    monkeypatch.setattr(hubfacts, "wake", woken.append)
    draft.out_of_draft()
    assert draft.build(told=told) == CARRIED
    facts, now, knew, failure = draft.kept()
    hold = {name: value for name, value in before["ready_hold"].items() if name != "ready"}
    assert facts == {**before, "draft": False, "mergeable": True, "ready_hold": {**hold, "newest": None}}
    assert (now, knew, failure) == (built, draft.changed_at(), None)  # the time of the build stays the true one
    assert draft.decided[-1] == [draft.key]
    assert woken == [requests.EXECUTE_JOB]  # a live merge request waited for these facts
    draft.due()
    draft.build(told=told)
    assert draft.kept()[1] == draft.scene.clock()  # the next change is built as before


def test_a_carried_ready_says_what_a_whole_build_says(draft: Readied) -> None:
    draft.out_of_draft()
    assert draft.build() == CARRIED
    carried, built, *_rest = draft.kept()
    draft.due()
    draft.build()
    whole, now, *_rest = draft.kept()
    assert built < now == draft.scene.clock()
    apart = {"ready_hold", "head_at"}
    assert {name: value for name, value in carried.items() if name not in apart} == {
        name: value for name, value in whole.items() if name not in apart
    }


def test_a_head_held_by_the_hubs_own_status_alone_is_mergeable(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    own = checks.status(9, "pending", 2, context=derive.LIGHT_STATUS)
    draft = Readied(stored, monkeypatch, State(pull=DRAFT, statuses=[own]))
    built = draft.kept()[1]
    draft.out_of_draft(mergeable_state="unstable")
    draft.build()
    facts, now, *_rest = draft.kept()
    assert (facts["draft"], facts["mergeable"], now) == (False, True, built)


def another_merge_commit(draft: Readied, *runs: dict[str, Any]) -> None:
    world = draft.github.world
    world.answers[PULL]["merge_commit_sha"] = OWN
    world.answers[f"/repos/{REPO}/commits/{OWN}/status"] = {"sha": OWN, "statuses": [], "total_count": 0}
    world.lists[f"/repos/{REPO}/commits/{OWN}/statuses"] = []
    world.lists[f"/repos/{REPO}/commits/{OWN}/check-runs"] = [run["check_run"] for run in runs]


def test_another_merge_commit_without_a_check_of_its_own_changes_nothing(draft: Readied) -> None:
    built = draft.kept()[1]
    draft.out_of_draft()
    another_merge_commit(draft)
    draft.build()
    facts, now, *_rest = draft.kept()
    assert (facts["draft"], facts["mergeable"], now) == (False, True, built)
    assert draft.stored.desk.rows("SELECT merge_sha FROM hub.core_pull_facts") == [(OWN,)]


@pytest.fixture
def unmerged(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> Readied:
    """A draft GitHub named no merge commit of."""
    draft = Readied(stored, monkeypatch, State(pull={**DRAFT, "merge_commit_sha": None}))
    remembered = readied.DRAFTS.of(draft.key)
    assert remembered is not None
    assert remembered.merge is None
    return draft


def test_the_first_merge_commit_without_a_check_of_its_own_keeps_the_facts(unmerged: Readied) -> None:
    built = unmerged.kept()[1]
    unmerged.out_of_draft()
    another_merge_commit(unmerged)
    unmerged.build()
    facts, now, *_rest = unmerged.kept()
    assert (facts["draft"], facts["mergeable"], now) == (False, True, built)
    assert unmerged.stored.desk.rows("SELECT merge_sha FROM hub.core_pull_facts") == [(OWN,)]


def test_the_first_merge_commit_with_a_failed_check_builds_everything_again(unmerged: Readied) -> None:
    built = unmerged.kept()[1]
    unmerged.out_of_draft()
    failed = checks.run(9, "completed", 6, conclusion="failure", name="test", sha=OWN)
    unmerged.stored.deliver(("check_run", failed))
    another_merge_commit(unmerged, failed)
    unmerged.build()
    facts, now, *_rest = unmerged.kept()
    assert built < now == unmerged.scene.clock()
    assert (facts["draft"], facts["red_checks"]) == (False, True)


def failed_on_the_merge_commit(draft: Readied) -> None:
    """GitHub's merge commit stays the same, and a check of it fails after the build of the draft."""
    failed = checks.run(9, "completed", 6, conclusion="failure", name="test", sha=MERGE)
    draft.stored.deliver(("check_run", failed))
    draft.github.world.lists[f"/repos/{REPO}/commits/{MERGE}/check-runs"] = [failed["check_run"]]


def test_a_check_that_fails_on_the_same_merge_commit_is_never_missed(draft: Readied) -> None:
    """Review 2 of #3487. Red before: only another merge commit was asked for its checks."""
    remembered = readied.DRAFTS.of(draft.key)
    assert remembered is not None
    assert remembered.merge == MERGE
    draft.out_of_draft()
    failed_on_the_merge_commit(draft)
    assert draft.build() > 1
    facts, now, *_rest = draft.kept()
    assert now == draft.scene.clock()
    assert (facts["draft"], facts["red_checks"]) == (False, True)


def test_a_build_that_judged_an_ignored_row_is_built_again(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #3487: the task the row names may close, and no delivery says so. Red before: it was remembered."""
    monkeypatch.setattr(ignores, "judged", lambda _built: True)
    draft = Readied(stored, monkeypatch)
    built = draft.kept()[1]
    assert readied.DRAFTS.of(draft.key) is None
    draft.out_of_draft()
    assert draft.build() > 1
    assert built < draft.kept()[1]


@pytest.mark.parametrize("name", ["develop", "main"])
def test_a_build_right_after_a_push_is_built_again(draft: Readied, name: str) -> None:
    """Review 1 of #3649: GitHub may still answer the files of that branch as they were before the push. Red before: the
    facts of the old rules were remembered under the new tip."""
    draft.branch(name, NEXT)
    draft.due()
    draft.build()
    assert readied.DRAFTS.of(draft.key) is None
    draft.due()
    draft.build()
    assert readied.DRAFTS.of(draft.key) is not None  # the tip settled


def test_a_counted_approval_is_asked_again(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #3649: no delivery says that its author may no longer write. Red before: the approval stayed."""
    draft = Readied(stored, monkeypatch, State(pull=DRAFT, reviews=APPROVED))
    assert draft.kept()[0]["approvals"] == 1
    draft.github.world.answers[f"/repos/{REPO}/collaborators/person/permission"] = {"permission": "read"}
    draft.out_of_draft()
    draft.build()
    facts, now, *_rest = draft.kept()
    assert (facts["draft"], facts["approvals"], now) == (False, 0, draft.scene.clock())


def test_an_approval_that_does_not_count_yet_is_asked_again(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #3649: its author may get the right to write. Red before: the facts stayed without the approval."""
    draft = Readied(stored, monkeypatch, State(pull=DRAFT, reviews=APPROVED))
    permission = f"/repos/{REPO}/collaborators/person/permission"
    draft.github.world.answers[permission] = {"permission": "read"}
    draft.due()
    draft.build()
    assert draft.kept()[0]["approvals"] == 0
    assert readied.DRAFTS.of(draft.key) is None
    draft.github.world.answers[permission] = {"permission": "write"}
    draft.out_of_draft()
    draft.build()
    facts, now, *_rest = draft.kept()
    assert (facts["draft"], facts["approvals"], now) == (False, 1, draft.scene.clock())


def after_another(
    draft: Readied, monkeypatch: pytest.MonkeyPatch, between: Callable[[Callable[..., Any]], Any]
) -> None:
    """A due build uses the answers another build of its pass asked for, and `between` happens between the two; it gets
    the build of another pass."""
    plain = hubfacts.build
    ran: list[Any] = []

    async def build(read: Any, *args: Any, **named: Any) -> Any:
        if ran:
            return await plain(read, *args, **named)

        async def alone(own: Any) -> None:
            with hubfacts.one_build():
                await plain(own, *args, **named)

        using = hubfacts.USED.set(None)
        try:
            await alone(read)
            await between(alone)
        finally:
            hubfacts.USED.reset(using)
        ran.append(named)
        return await plain(read, *args, **named)

    monkeypatch.setattr(hubfacts, "build", build)
    unchanged.UNCHANGED.keep(draft.key, None)  # a renewal would build nothing
    draft.due()
    draft.build()
    assert len(ran) == 1


@pytest.mark.parametrize("pushed", [False, True])
def test_a_shared_answer_of_a_file_counts_from_when_it_was_asked(
    draft: Readied, monkeypatch: pytest.MonkeyPatch, *, pushed: bool
) -> None:
    """Review 1 of #3649, second round: the first build of a pass asked right after the push. Red before: the second one
    began after the tip settled and was remembered, with the files of before the push."""

    async def settles(_alone: Any) -> None:
        draft.scene.clock.advance(standing.SETTLES_S + 2)

    if pushed:
        draft.branch("develop", NEXT)
    after_another(draft, monkeypatch, settles)
    assert (readied.DRAFTS.of(draft.key) is None) is pushed


SQUASH = ["squash"]


def squash_alone(lane: Lane) -> None:
    """A rule of the base allows one merge method alone from now on."""
    rule = {"type": "pull_request", "parameters": {"allowed_merge_methods": SQUASH}}
    lane.github.world.answers[f"/repos/{REPO}/rules/branches/develop"] = [rule]


@pytest.mark.parametrize("said", [False, True], ids=["expired", "said"])
@pytest.mark.parametrize("changed", [False, True])
def test_a_rule_that_changed_after_the_build_read_it_is_no_proof(
    draft: Readied, monkeypatch: pytest.MonkeyPatch, *, changed: bool, said: bool
) -> None:
    """Review 1 of #3649, second round: another build read the new rules meanwhile, so answers about them stand. Red
    before: they were taken for the ones this build had used. Review 2 of #3676: the same without a delivery, when the
    old answer expired; red before as well. After a delivery the build keeps no facts, and its repeat reads the new
    rules (Review 2 of #3748)."""

    async def rule(alone: Any) -> None:
        if changed:
            squash_alone(draft)
        if said:
            standing.said("repository_ruleset", b"{}")
        else:
            standing.STANDING._answers.clear()
        app: Any = draft.github
        other = hubfacts.AppRead(app, draft.scene.clock, settled=hubfacts.SETTLED, stands=standing.STANDING)
        await alone(other)

    after_another(draft, monkeypatch, rule)
    stood = standing.STANDING.stood(STORED, "develop", draft.scene.clock())
    assert standing.whole(stood, STORED, "develop")
    facts, _built, _knew, failure = draft.kept()
    assert facts["merge_methods"] != SQUASH
    assert (readied.DRAFTS.of(draft.key) is None) is (changed or said)
    assert failure == ("outdated" if said else None)
    if said:
        draft.scene.clock.advance(1)
        draft.build(told=True)
        facts, _built, _knew, failure = draft.kept()
        assert ((facts["merge_methods"] == SQUASH), failure) == (changed, None)


def test_a_build_notes_the_oldest_answer_it_used() -> None:
    used, first = hubfacts.Used(), datetime.now().astimezone()
    ref = (("ref", "develop"),)
    for path, query, after in (
        ("/repos/a/b/contents/one", ref, 5),
        ("/repos/a/b/contents/two", ref, 0),
        ("/repos/a/b/contents/three", ref, 9),
        ("/repos/a/b/pulls/1", (), -60),
    ):
        used.note(("one", path, query, 0), first + timedelta(seconds=after), {})
    assert used.branches == {"develop": first}
    assert used.answers == set()  # none of them is about the repository or its rules
    assert used.current(frozenset())
    used.note(("one", "/repos/a/b", (), 0), first, {"private": True})
    stood = frozenset({(("one:/repos/a/b", ()), standing.hashed({"private": True}))})
    assert used.current(stood)
    assert not used.current(frozenset())  # it expired
    assert not used.current(frozenset({(("one:/repos/a/b", ()), standing.hashed({"private": False}))}))
    used.note(("list", "/repos/a/b/rules/branches/develop", (), 0), first, None)
    assert not used.current(stood)  # one that failed never stands
    assert not used.people
    used.note(("one", "/repos/a/b/collaborators/person/permission", (), 0), first, {})
    assert used.people


def test_a_missing_file_is_as_old_as_the_listing_that_says_so() -> None:
    """Review 1 of #3676: a listing asked right after a push, a file it does not name asked once the tip settled. Red
    before: the file counted as asked then, for every later build of that tip."""
    clock, ref, folder = [datetime.now().astimezone()], {"ref": "develop"}, "/repos/a/b/contents/.github"
    answers: dict[str, Any] = {folder: [{"name": "one.json"}]}

    async def rest(path: str, _params: Any = None, **_named: Any) -> Any:
        if path not in answers:
            raise GitHubAppError("not_found", 404)
        return RestAnswer(answers[path])

    app: Any = SimpleNamespace(rest=rest)
    stands, settled = standing.STANDING, KeptAnswers()
    key = (f"missing:{folder}/two.json", (("ref", "develop"),))
    settled.keep(key, (clock[0].isoformat(), None, ""), 1, 9, 9)  # known to be missing from an earlier pass
    used, first = hubfacts.Used(), clock[0]

    async def missing(read: Any) -> None:
        with pytest.raises(GitHubAppError, match="not_found"):
            await read.get(f"{folder}/two.json", ref)

    async def one_pass() -> None:
        tips, using = hubfacts.TIPS.set({"develop": NEXT}), hubfacts.USED.set(used)
        try:
            read = hubfacts.AppRead(app, lambda: clock[0], settled=settled, stands=stands)
            await read.get(folder, ref)
            clock[0] += timedelta(seconds=standing.SETTLES_S + 2)
            used.branches.clear()
            await missing(read)
        finally:
            hubfacts.USED.reset(using)
            hubfacts.TIPS.reset(tips)

    asyncio.run(one_pass())
    assert used.branches == {"develop": first}
    assert stands.get((f"one:{folder}/two.json", (("ref", "develop"),)), NEXT, clock[0]) is None


def test_answers_about_the_repository_that_do_not_all_stand_are_no_proof(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #3649: a rule changed during the build, so one of the two answers is gone."""
    whole = standing.STANDING.stood
    monkeypatch.setattr(standing.STANDING, "stood", lambda *said: frozenset(sorted(whole(*said))[:1]))
    assert readied.DRAFTS.of(Readied(stored, monkeypatch).key) is None


def kept_fact(path: str, value: str) -> Callable[[Readied], object]:
    return lambda draft: draft.scene.execute(
        "UPDATE hub.core_pull_facts SET facts = jsonb_set(facts, %s::text[], %s::jsonb)", path, value
    )


def change_then_another(draft: Readied) -> None:
    red(draft)
    draft.changed()


def asks_repairs(draft: Readied) -> None:
    """An admin turns on that an ignored test run must name its repair (`ignores`)."""
    draft.scene.execute(
        "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, repair_ignores, set_at)"
        " VALUES (%s, %s, 'develop', 'both', 'all', true, now())",
        str(draft.stored.desk.org),
        REPO.lower(),
    )


BEFORE: dict[str, Callable[[Readied], object]] = {
    "a check the facts miss": change_then_another,
    "a person's hold": kept_fact("{draft_hold}", '"held"'),
    "a fact that did not read": kept_fact("{light_unread}", "true"),
    "a fork": kept_fact("{fork}", "true"),
    "rows nobody judged": kept_fact("{heavy_rows_v2}", '"pending"'),
}
AFTER: dict[str, Callable[[Readied], object]] = {
    "a check beside it": change_then_another,
    "a push to the base": lambda draft: draft.branch("develop", NEXT),
    "a push to the default branch": lambda draft: draft.branch("main", NEXT),
    "a rule": lambda _draft: standing.said("repository_ruleset", b"{}"),
    "the setting of the ignored rows": asks_repairs,
    "no note": lambda _draft: TOLD.clear(),
    "a restart": lambda _draft: hubfacts.reset(),
    "a lost delivery of a check": lambda draft: gap(draft.scene, "check_run", closed_by="expired"),
    "aged facts": lambda draft: draft.scene.clock.advance(hubfacts.REBUILD_S + 1),
    "a check of the merge commit": lambda draft: another_merge_commit(
        draft, checks.run(9, "completed", 6, conclusion="failure", name="test", sha=OWN)
    ),
}
BASE_OF = base_of("develop")
ANSWERS: dict[str, dict[str, Any]] = {
    "a body": {"body": "EN:\nAnother text."},
    "a title": {"title": "Another title"},
    "a label": {"labels": [{"id": 4, "name": "ci", "color": "ededed"}]},
    "a comment": {"comments": 4},
    "still a draft": {"draft": True},
    "another default branch": {"base": {**BASE_OF, "repo": {**BASE_OF["repo"], "default_branch": "next"}}},
}
"""What GitHub answers although no delivery of it arrived yet."""


def nothing(_draft: Readied) -> None:
    """No change."""


@pytest.mark.parametrize("name", [*BEFORE, *AFTER, *ANSWERS])
def test_every_other_change_and_every_doubt_builds_again(draft: Readied, name: str) -> None:
    built = draft.kept()[1]
    BEFORE.get(name, nothing)(draft)
    draft.out_of_draft(**ANSWERS.get(name, {}))
    AFTER.get(name, nothing)(draft)
    assert draft.build() > 1
    assert built < draft.kept()[1] == draft.scene.clock()


HEAD_RUNS = f"/repos/{REPO}/commits/{HEAD}/check-runs"


@pytest.fixture
def hiding(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> Readied:
    """A draft whose failed run GitHub never delivered: a newer pass of its name hides it in every row of the hub."""
    draft = Readied(stored, monkeypatch, ordinary(PASSED, pull=DRAFT))
    assert draft.kept()[0]["red_checks"] is False
    draft.github.world.lists[HEAD_RUNS] = [HIDDEN["check_run"], *draft.github.world.lists[HEAD_RUNS]]
    return draft


def given_up(draft: Readied) -> None:
    gap(draft.scene, "check_run", closed_by="expired")


def behind(draft: Readied) -> None:
    draft.scene.execute("UPDATE hub.gh_hook_health SET compared_at = NULL")


def unplaced_gap(draft: Readied) -> None:
    """An open gap that names no repository holds every one; one of another repository holds this one no more."""
    gap(draft.scene, "issue_comment", repository=None)


def not_reconciled(draft: Readied) -> None:
    draft.stored.reconciled(draft.scene.clock() - timedelta(seconds=mirrored.RECONCILED_S + 1))


def uncertain(draft: Readied) -> None:
    """A run of a workflow whose own run the hub does not hold: `ci.head_checks` says `unsettled`."""
    draft.scene.execute(
        "UPDATE hub.gh_check_run SET app_slug = 'github-actions', suite_id = 999 WHERE name = 'integration'"
    )


UNLOADED: dict[str, Callable[[Readied], object]] = {
    "the ledger is behind": behind,
    "a comment of no named repository is missing": unplaced_gap,
    "the reader did not reconcile": not_reconciled,
}
"""States in which the build gets no mirror, each for a reason that says nothing of the head's checks."""


@pytest.mark.parametrize("name", ["the gap is open", "the rows are uncertain", *UNLOADED])
def test_a_ready_after_a_known_loss_asks_github_whatever_the_mirror_proves(hiding: Readied, name: str) -> None:
    """The security finding of the reviews of #4451: only a loaded mirror named the loss (`Mirrored.doubted`). Red
    before: without one, or with uncertain rows, the Ready kept the draft's green facts over the lost failure."""
    built = hiding.kept()[1]
    hiding.out_of_draft()
    if name == "the gap is open":
        gap(hiding.scene, "check_run")
    else:
        given_up(hiding)
        {**UNLOADED, "the rows are uncertain": uncertain}[name](hiding)
    held = hiding.scene.load()
    assert (held is None) is (name != "the rows are uncertain")
    assert held is None or (held.head, held.doubted) == (None, None)
    assert hiding.build() > CARRIED
    facts, now, *_rest = hiding.kept()
    assert built < now == hiding.scene.clock()
    assert (facts["draft"], facts["checks"], facts["red_checks"]) == (False, "failure", True)


@pytest.mark.parametrize("name", [name for name in UNLOADED if name != "the reader did not reconcile"])
def test_a_ready_without_a_loss_keeps_the_facts_whatever_the_mirror_proves(draft: Readied, name: str) -> None:
    """The other side: no build and no request more than before the ledger was asked. Without a reconciliation no tip
    of the base is proven (`standing.tips`), so that Ready was always built."""
    built = draft.kept()[1]
    draft.out_of_draft()
    UNLOADED[name](draft)
    assert draft.scene.load() is None
    assert draft.build() == CARRIED
    facts, now, *_rest = draft.kept()
    assert (facts["draft"], now) == (False, built)


def test_a_loss_older_than_every_row_counts_for_a_ready(hiding: Readied) -> None:
    """It looks back as a build does: `BEFORE_S` before the oldest row, which may lie long before the opening."""
    early = checks.when(-5 * 24 * 60)
    hiding.scene.execute("UPDATE hub.gh_check_run SET as_of = %s WHERE id = 1", early)
    hiding.out_of_draft()
    gap(hiding.scene, "check_run", closed_by="expired", minute=-6 * 24 * 60)
    behind(hiding)
    assert hiding.build() > CARRIED
    assert hiding.kept()[0]["red_checks"] is True


def test_a_workflow_run_without_a_creation_time_counts_for_a_ready(hiding: Readied) -> None:
    """The time GitHub changed it last stands for it, as in a build. Red before: `OLDEST` left the row out."""
    early = checks.when(-5 * 24 * 60)
    hiding.scene.execute("UPDATE hub.gh_workflow_run SET created_at = NULL, as_of = %s WHERE id = 900", early)
    hiding.out_of_draft()
    gap(hiding.scene, "check_run", closed_by="expired", minute=-6 * 24 * 60)
    behind(hiding)
    assert hiding.build() > CARRIED
    assert hiding.kept()[0]["red_checks"] is True


def test_a_loss_long_before_every_row_costs_a_ready_nothing(draft: Readied) -> None:
    draft.out_of_draft()
    gap(draft.scene, "check_run", closed_by="expired", minute=-mirrored.BEFORE_S // 60 - 1)
    behind(draft)
    assert draft.build() == CARRIED


def test_a_ready_during_a_rebuild_of_the_mirror_is_built(draft: Readied) -> None:
    """The rows the rebuild cleared do not show how old the head is, so how far to look back is unknown."""
    draft.out_of_draft()
    draft.scene.execute("UPDATE hub.gh_position SET rebuild_requested_at = now() WHERE name = 'projector'")
    assert draft.build() > CARRIED
    assert draft.kept()[1] == draft.scene.clock()


def test_a_pull_request_without_a_row_is_doubtful(draft: Readied) -> None:
    with draft.stored.desk.hub.pool.connection() as connection:
        assert not mirrored.doubtful(connection, *draft.key, draft.scene.clock())
        assert mirrored.doubtful(connection, draft.key[0], NUMBER + 1, draft.scene.clock())


def test_a_loss_the_ledger_finds_during_the_read_of_a_ready_builds_again(
    hiding: Readied, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The build that follows asks GitHub too, although the mirror it got was loaded before the loss (`doubt`)."""

    async def found(_read: hubfacts.AppRead) -> None:
        gap(hiding.scene, "check_run")

    assert while_github_answers(hiding, monkeypatch, found)["red_checks"] is True


def test_a_change_during_the_read_is_never_taken_for_known(draft: Readied, monkeypatch: pytest.MonkeyPatch) -> None:
    plain, built = hubfacts._ready_answer, draft.kept()[1]

    async def answer(*args: Any) -> Any:
        draft.changed()
        return await plain(*args)

    monkeypatch.setattr(hubfacts, "_ready_answer", answer)
    draft.out_of_draft()
    assert draft.build() > 1
    _facts, now, knew, _failure = draft.kept()
    assert now > built
    assert knew < draft.changed_at()  # the change is not in these facts: they decide nothing and are built again


def test_a_rule_that_changes_during_the_read_of_a_ready_builds_again(
    draft: Readied, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3676. Red before: the standing answers were looked at only before GitHub was asked, so the facts of
    the old rules were kept."""
    plain, built = hubfacts._ready_answer, draft.kept()[1]

    async def answer(*args: Any) -> Any:
        found = await plain(*args)
        standing.said("repository_ruleset", b"{}")
        return found

    monkeypatch.setattr(hubfacts, "_ready_answer", answer)
    draft.out_of_draft()
    assert draft.build() > CARRIED
    facts, now, *_rest = draft.kept()
    assert built < now == draft.scene.clock()
    assert facts["draft"] is False


def while_github_answers(
    draft: Readied, monkeypatch: pytest.MonkeyPatch, happens: Callable[[hubfacts.AppRead], Any]
) -> dict[str, Any]:
    """The facts of a Ready during whose read of GitHub something `happens`; they are built again."""
    plain, built = hubfacts._ready_answer, draft.kept()[1]

    async def answer(read: hubfacts.AppRead, *args: Any) -> Any:
        found = await plain(read, *args)
        await happens(read)
        return found

    monkeypatch.setattr(hubfacts, "_ready_answer", answer)
    draft.out_of_draft()
    taken = draft.scene.clock()
    assert draft.build() > CARRIED
    facts: dict[str, Any] = draft.kept()[0]
    assert built < draft.kept()[1] == taken
    return facts


def test_the_build_after_a_changed_rule_never_uses_the_answer_of_another_build_of_its_pass(
    draft: Readied, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3700. Red before: another pull request of the pass had asked for the rules, and the build that
    follows a Ready kept the merge methods of before the change for minutes."""

    async def rule(read: hubfacts.AppRead) -> None:
        assert await hubfacts.merge_methods(read, STORED, "develop") != SQUASH
        squash_alone(draft)
        standing.said("repository_ruleset", b"{}")

    assert while_github_answers(draft, monkeypatch, rule)["merge_methods"] == SQUASH


def test_a_rule_whose_answer_expires_during_the_read_of_a_ready_builds_again(
    draft: Readied, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3700: no delivery said the change. Red before: the second look took the time the pull request was
    taken at, so an answer older than `STANDS_S` still counted."""
    stood = standing.STANDING.stood(STORED, "develop", draft.scene.clock())

    async def slow(_read: hubfacts.AppRead) -> None:
        squash_alone(draft)
        draft.scene.clock.advance(standing.STANDS_S - 60)  # the answers are a minute older than the facts
        assert standing.STANDING._answers  # still kept, only too old
        assert standing.STANDING.stood(STORED, "develop", draft.scene.clock()) != stood

    assert while_github_answers(draft, monkeypatch, slow)["merge_methods"] == SQUASH


def test_facts_that_age_during_the_read_of_a_ready_are_built_again(
    draft: Readied, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3700. Red before: their age counted until the pull request was taken."""
    monkeypatch.setattr(hubfacts, "_grounds", lambda *_: True)  # the age alone decides

    async def slow(_read: hubfacts.AppRead) -> None:
        draft.scene.clock.advance(hubfacts.REBUILD_S)

    assert while_github_answers(draft, monkeypatch, slow)["draft"] is False


def before_the_last_look(monkeypatch: pytest.MonkeyPatch, happens: Callable[[], object]) -> None:
    """Something `happens` in the next build right before it looks whether the head moved (`AppRead.fresh`)."""
    plain, once = hubfacts.AppRead.fresh, [happens]

    async def fresh(read: hubfacts.AppRead, path: str, params: Any = None, *, whole: bool = False) -> Any:
        if once:
            once.pop()()
        return await plain(read, path, params, whole=whole)

    monkeypatch.setattr(hubfacts.AppRead, "fresh", fresh)


def test_a_build_whose_rules_expired_while_it_ran_is_not_remembered(
    draft: Readied, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3748. Red before: what stands was asked with the time the pull request was taken at, so a build that
    took longer than `STANDS_S` was remembered with answers that no longer stood."""
    assert None not in (readied.DRAFTS.of(draft.key), unchanged.UNCHANGED.of(draft.key))
    before_the_last_look(monkeypatch, lambda: draft.scene.clock.advance(standing.STANDS_S))
    unchanged.UNCHANGED.keep(draft.key, None)  # a renewal would build nothing
    standing.STANDING._answers.clear()  # the build asks for the rules itself
    draft.due()
    taken = draft.scene.clock()
    draft.build()
    assert draft.kept()[1::2] == (taken, None)  # the facts keep the time they were taken at
    assert (readied.DRAFTS.of(draft.key), unchanged.UNCHANGED.of(draft.key)) == (None, None)


REVIEWS = f"/repos/{REPO}/pulls/{NUMBER}/reviews"
APPROVED = listed([(1, PERSON, "APPROVED", HEAD)])
DISMISSED = listed([(1, PERSON, "DISMISSED", HEAD)])
ASKED = listed([(1, PERSON, "CHANGES_REQUESTED", HEAD)])
REQUESTED = listed([(6, PERSON, "CHANGES_REQUESTED", HEAD)])


def handed(draft: Readied, event: str, payload: dict[str, Any]) -> None:
    """The real hand-off of a delivery; its queued read has not run yet, so the reader's columns say nothing of it."""
    before = draft.changed_at()
    with draft.stored.desk.hub.pool.connection() as connection, connection.transaction():
        told = {**payload, "repository": {"full_name": REPO}}
        assert handoff.hand_off(connection, event, told, 1, draft.scene.clock())
    assert draft.changed_at() >= before


def review(draft: Readied, action: str, reviews: list[dict[str, Any]]) -> None:
    said = {**reviews[-1], "state": str(reviews[-1]["state"]).lower()}
    payload = {"action": action, "review": said, "pull_request": {"number": NUMBER, "id": 1207}}
    draft.github.world.lists[REVIEWS] = reviews
    draft.stored.deliver(("pull_request_review", payload))
    handed(draft, "pull_request_review", payload)


@pytest.mark.parametrize("when", ["before the ready", "after the ready", "during the read"])
@pytest.mark.parametrize(
    ("action", "before", "reviews"),
    [("submitted", [], REQUESTED), ("dismissed", ASKED, DISMISSED)],
    ids=["changes requested", "request dismissed"],
)
def test_a_delivered_review_is_never_missed_by_a_ready(
    stored: Desk,
    monkeypatch: pytest.MonkeyPatch,
    *,
    when: str,
    action: str,
    before: list[Any],
    reviews: list[Any],
) -> None:
    """Review 1 of #3487, F1. Red before: the hand-off only queued a read, so the facts of the draft were kept with the
    `changes_requested` of before, and a merge could be ordered on them."""
    draft = Readied(stored, monkeypatch, State(pull=DRAFT, reviews=before))
    facts, built, *_rest = draft.kept()
    assert facts["changes_requested"] is bool(before)
    if when == "before the ready":
        review(draft, action, reviews)
    draft.out_of_draft()
    if when == "after the ready":
        review(draft, action, reviews)
    if when == "during the read":
        plain = hubfacts._ready_answer

        async def answer(*args: Any) -> Any:
            found = await plain(*args)
            review(draft, action, reviews)
            return found

        monkeypatch.setattr(hubfacts, "_ready_answer", answer)
    assert draft.build() > 1
    facts, now, knew, _failure = draft.kept()
    assert now > built
    if when == "during the read":  # the build took its state before the delivery: its facts decide nothing
        assert knew < draft.changed_at()
        draft.scene.clock.advance(1)
        draft.build()
        facts, _now, knew, _failure = draft.kept()
    assert knew >= draft.changed_at()
    assert (facts["draft"], facts["changes_requested"]) == (False, not before)


def test_a_review_right_after_the_facts_were_kept_makes_them_old(draft: Readied) -> None:
    draft.out_of_draft()
    assert draft.build() == CARRIED
    knew = draft.kept()[2]
    assert knew >= draft.changed_at()
    review(draft, "submitted", REQUESTED)
    assert knew < draft.changed_at()  # `fresh` refuses them: no merge is decided until the next build


@pytest.mark.parametrize("when", ["before the ready", "after the ready"])
@pytest.mark.parametrize("action", ["edited", "deleted"])
@pytest.mark.parametrize("records", [False, True], ids=["comments decide", "records decide"])
def test_a_changed_comment_is_never_missed_while_comments_decide(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, when: str, action: str, records: bool
) -> None:
    """The count of comments GitHub answers is the same: only the delivery says it. Where the records decide, a comment
    changes no fact a decision takes, so the Ready still keeps the facts."""
    monkeypatch.setattr(review_columns, "_BOUND", [records])
    draft = Readied(stored, monkeypatch, State(pull=DRAFT, comments=[HUMAN]))
    built = draft.kept()[1]
    issue = {"number": NUMBER, "state": "open", "pull_request": {"url": "https://example.invalid"}}
    payload = {"action": action, "issue": issue, "comment": {**HUMAN, "body": "Another.", "updated_at": at(6)}}
    if when == "before the ready":
        handed(draft, "issue_comment", payload)
    draft.out_of_draft()
    if when == "after the ready":
        handed(draft, "issue_comment", payload)
    draft.build()
    assert (draft.kept()[1] == built) is records


def test_a_ready_after_a_renewal_keeps_the_facts_too(draft: Readied) -> None:
    """Review 1 of #3487, F2: a renewal moves the time of the kept facts, and the remembered draft with it. Red before:
    the Ready found nothing and every fact was built anew."""
    built = draft.kept()[1]
    draft.due(75)
    assert draft.build() == 0
    renewed = draft.kept()[1]
    assert renewed > built
    draft.out_of_draft()
    assert draft.build() == CARRIED
    facts, now, *_rest = draft.kept()
    assert (facts["draft"], now) == (False, renewed)


def test_a_renewal_of_another_build_leaves_the_remembered_draft() -> None:
    drafts, key, now = readied.Drafts(), (uuid4(), 1), datetime.now().astimezone()
    drafts.renewed(key, now, now)
    assert drafts.of(key) is None
    one = readied.Drafted("", "", "develop", (("develop", NEXT),), frozenset(), None, now)
    drafts.keep(key, one)
    later = now + timedelta(seconds=9)
    drafts.renewed(key, later, later)
    assert drafts.of(key) == one
    drafts.renewed(key, now, later)
    assert drafts.of(key) == replace(one, built_at=later)


@pytest.mark.parametrize("code", ["unavailable", "rate_limited"])
def test_a_read_that_fails_builds_or_ends_the_pass(draft: Readied, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    async def answer(*_args: Any) -> Any:
        raise GitHubAppError(code)

    monkeypatch.setattr(hubfacts, "_ready_answer", answer)
    draft.out_of_draft()
    if code == "unavailable":
        assert draft.build() > 1
        assert draft.kept()[0]["draft"] is False
        return
    with pytest.raises(GitHubAppError, match=code):  # a hold of the budget: nothing else is asked
        draft.build()
    assert draft.kept()[0]["draft"] is True


def test_the_memory_of_the_drafts_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readied, "DRAFTED_MAX", 2)
    drafts, repo, now = readied.Drafts(), uuid4(), datetime.now().astimezone()
    one = readied.Drafted("", "", "develop", (("develop", NEXT),), frozenset(), None, now)
    for number in range(3):
        drafts.keep((repo, number), one)
    assert [drafts.of((repo, number)) for number in range(3)] == [None, one, one]
    drafts.keep((repo, 2), None)
    assert drafts.of((repo, 2)) is None
    drafts.clear()
    assert drafts.of((repo, 1)) is None


def test_the_digest_leaves_out_what_a_ready_changes_alone() -> None:
    said = {"state": "open", "draft": True, "mergeable": None, "updated_at": "1", "labels": [{"name": "b"}, {}]}
    same = {**said, "draft": False, "mergeable": True, "updated_at": "2", "labels": [{}, {"name": "b"}]}
    assert readied.digest(said) == readied.digest(same)
    assert readied.digest(said) != readied.digest({**said, "labels": None})


# ------------------------------------------------------------------------------------------- the merge state of GitHub


def computing(lane: Lane, monkeypatch: pytest.MonkeyPatch, nulls: int) -> list[bool]:
    """GitHub answers `mergeable` null `nulls` times, then that it can merge; one entry per read of the pull request."""
    asked: list[bool] = []
    plain, item = lane.github.rest, dict(lane.github.world.answers[PULL])

    async def rest(path: str, params: Any = None, *, keep: bool = True) -> Any:
        if path.lower() == PULL.lower():
            known = len(asked) >= nulls
            asked.append(known)
            state = ("clean", True) if known else ("unknown", None)
            lane.github.world.answers[PULL] = {**item, "mergeable_state": state[0], "mergeable": state[1]}
        return await plain(path, params, keep=keep)

    monkeypatch.setattr(lane.github, "rest", rest)
    return asked


@pytest.fixture
def lane(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> Lane:
    found = Lane(Scene(stored, monkeypatch, STATES["reviewed"]), monkeypatch)
    found.scene.reader(review1_on_head=True, review1_result="no_defect")
    return found


@pytest.mark.parametrize("when", ["while it waits for the rules", "at its last look"])
def test_facts_whose_rules_changed_during_their_build_are_never_kept(
    lane: Lane, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """Review 2 of #3748. Red before: only the builds after the delivery read the new rules; the one that ran already
    kept the merge methods of before, and the hub decided on them."""

    def change() -> None:
        squash_alone(lane)
        standing.said("repository_ruleset", b"{}")

    if when == "at its last look":
        before_the_last_look(monkeypatch, change)
    else:
        plain, once = lane.github.rest, [change]

        async def rest(path: str, params: Any = None, *, keep: bool = True) -> Any:
            found = await plain(path, params, keep=keep)
            if once and "/rules/branches/" in path:
                once.pop()()
            return found

        monkeypatch.setattr(lane.github, "rest", rest)
    key = (lane.stored.repo, NUMBER)
    lane.due()
    lane.build()
    assert lane.kept()[::3] == (None, "outdated")
    assert lane.decided == []
    assert unchanged.UNCHANGED.of(key) is None
    assert set(TOLD.asked()) == {key}  # no event names it: the hub builds it once more by itself
    lane.scene.clock.advance(1)
    lane.build(told=True)
    facts, _built, _knew, failure = lane.kept()
    assert (facts["merge_methods"], failure) == (SQUASH, None)
    assert lane.decided == [[key]]
    assert TOLD.asked() == {}


@pytest.mark.parametrize("told", [True, False], ids=["event", "reader"])
def test_a_merge_state_github_computes_is_read_again_in_the_same_build(
    lane: Lane, monkeypatch: pytest.MonkeyPatch, told: bool
) -> None:
    asked = computing(lane, monkeypatch, 2)
    lane.due()
    if told:
        TOLD.tell([(lane.stored.repo, NUMBER)])
    lane.build(told=told)
    facts = lane.kept()[0]
    assert facts["mergeable"] is True
    assert hubfacts.MERGEABLE_UNREAD not in facts
    assert asked[:3] == [False, False, True]


def test_a_merge_state_never_computed_is_no_decision_and_is_built_once_more(
    lane: Lane, monkeypatch: pytest.MonkeyPatch
) -> None:
    most = len(hubfacts.MERGEABLE_WAITS) + 1
    asked = computing(lane, monkeypatch, most)
    lane.due()
    lane.build()
    facts = lane.kept()[0]
    assert (facts["mergeable"], facts[hubfacts.MERGEABLE_UNREAD]) == (False, True)
    assert asked[:most] == [False] * most
    assert len(asked) <= most + 1  # bounded: at most the look for a moved head beside them
    now = lane.scene.clock()
    row = (HEAD, HEAD, facts, None, now, now, now, "ok", None, None)
    assert hubfacts.fresh(row, now)
    assert not hubfacts.decidable(row, now)
    key = (lane.stored.repo, NUMBER)
    assert set(TOLD.asked()) == {key}  # no event names it: the hub builds it once more by itself
    lane.scene.clock.advance(1)
    lane.build(told=True)
    facts = lane.kept()[0]
    assert facts["mergeable"] is True
    assert hubfacts.MERGEABLE_UNREAD not in facts
    assert hubfacts.decidable((*row[:2], facts, *row[3:]), now)


def test_a_conflict_github_computed_is_a_decision(lane: Lane) -> None:
    lane.github.world.answers[PULL].update(mergeable=False, mergeable_state="dirty")
    lane.due()
    lane.build()
    facts = lane.kept()[0]
    assert facts["mergeable"] is False
    assert hubfacts.MERGEABLE_UNREAD not in facts


def test_a_repeated_read_that_fails_leaves_the_state_not_computed() -> None:
    calls: list[str] = []

    async def again(path: str) -> Any:
        calls.append(path)
        raise GitHubAppError("unavailable")

    read, pull = SimpleNamespace(waited=set(), again=again), {"state": "open", "mergeable": None}
    assert asyncio.run(hubfacts.computed(read, "/p", pull)) is pull
    assert calls == ["/p"] * len(hubfacts.MERGEABLE_WAITS)
    assert asyncio.run(hubfacts.computed(read, "/p", pull)) is pull  # once per pull request and pass
    assert len(calls) == len(hubfacts.MERGEABLE_WAITS)


# ------------------------------------------------------------------------------------------------ right after a build


def test_the_reader_decides_each_finished_pull_request_right_after_its_build(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = told_scene(checkpoints, monkeypatch)
    _many(scene, 3)
    _row(scene, NUMBER, **FINISHED)
    decided: list[int] = []

    def decide(*_args: Any, pulls: list[Any]) -> int:
        decided.append(len(scene.built))
        return len(pulls)

    monkeypatch.setattr(hubfacts, "CONCURRENT", 1)
    monkeypatch.setattr(hubdecide, "decide_finished", decide)
    scene.builds = [finished_build() for _ in range(9)]
    app: Any = scene.reader.app
    kept = asyncio.run(hubfacts.build_due(scene.context, app, {scene.repo.id: scene.repo.org_id}))
    assert kept > 1
    assert decided == list(range(1, kept + 1))


@pytest.mark.parametrize("told", [True, False], ids=["event", "reader"])
def test_the_coordinator_steps_after_the_decision(lane: Lane, monkeypatch: pytest.MonkeyPatch, told: bool) -> None:
    monkeypatch.setattr(hubfacts, "_step", lambda job, **_: lane.decided.append(("step", job.pull.number)))
    lane.due()
    TOLD.tell([(lane.stored.repo, NUMBER)])
    lane.build(told=told)
    assert lane.decided == [[(lane.stored.repo, NUMBER)], ("step", NUMBER)]


@pytest.mark.parametrize(
    ("coordinated", "changed", "repaired", "steps"),
    [(True, True, False, 1), (True, False, True, 1), (False, True, True, 0), (True, False, False, 0)],
)
def test_only_news_of_a_coordinators_pull_request_is_a_step(
    monkeypatch: pytest.MonkeyPatch, coordinated: bool, changed: bool, repaired: bool, steps: int
) -> None:
    stepped: list[Any] = []
    guarded: list[Any] = []
    monkeypatch.setattr(noted, "note_pull", stepped.append)
    monkeypatch.setattr("agent_hub.openpulls.noted.note_pulls", guarded.extend)
    repo = UUID(int=3)
    pull = SimpleNamespace(coordinated=coordinated, changed=changed, repo_id=repo, number=7)
    job: Any = SimpleNamespace(pull=pull)
    hubfacts._step(job, repaired=repaired)
    assert stepped == [(repo, 7)] * steps
    assert guarded == [(repo, 7)] * (changed or repaired)  # the guard waits for the facts in every mode


@pytest.mark.parametrize("told", [True, False], ids=["event", "reader"])
def test_a_build_that_succeeds_only_on_its_repeat_is_a_step(
    lane: Lane, monkeypatch: pytest.MonkeyPatch, told: bool
) -> None:
    """Review 1 of #3487, F3: a failed build has read the change, so its repeat finds no change any more. Red before:
    the coordinator waited for its sweep."""
    stepped: list[Any] = []
    plain_step, plain_build, failures = hubfacts._step, hubfacts.build, [True, True]

    def step(job: Any, *, repaired: bool) -> None:
        plain_step(replace(job, pull=replace(job.pull, coordinated=True)), repaired=repaired)

    async def build(*args: Any, **named: Any) -> Any:
        if failures:
            failures.pop()
            raise GitHubAppError("unavailable")
        return await plain_build(*args, **named)

    monkeypatch.setattr(noted, "note_pull", stepped.append)
    monkeypatch.setattr(hubfacts, "_step", step)
    monkeypatch.setattr(hubfacts, "build", build)
    monkeypatch.setattr("agent_hub.pulls.told.AGAIN_S", (0.0, 0.0, 0.0, 0.0))
    key = (lane.stored.repo, NUMBER)
    lane.due()
    if told:  # the job asks for the missing facts again by itself, within the same call
        TOLD.tell([key])
        app: Any = lane.github
        org: Any = lane.stored.desk.org
        assert asyncio.run(hubfacts.build_told(lane.stored.context, app, {key[0]: org})) == 3
    else:
        for _ in range(2):
            lane.build()
            assert (lane.kept()[3], stepped) == ("unavailable", [key])  # the change alone, not the second failure
            lane.scene.clock.advance(hubfacts.FAILED_RETRY_S + 1)
        lane.build()
    assert (lane.kept()[3], stepped) == (None, [key, key])  # the change, and its facts once they are there


@pytest.mark.parametrize("told", [True, False], ids=["event", "reader"])
def test_a_decision_that_fails_costs_no_other_build(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, told: bool
) -> None:
    """Review 1 of #3487, F4. Red before: the first failing decision ended the builds of the call."""
    scene = told_scene(checkpoints, monkeypatch)
    _many(scene, 3)
    scene.desk.execute(
        "UPDATE hub.core_pull SET review1_on_head = true, review1_result = 'no_defect', review2_on_head = true,"
        " review2_result = 'no_defect', ci = 'success', draft = false WHERE repo_id = %s",
        str(scene.repo.id),
    )
    asked: list[int] = []
    stepped: list[int] = []

    def decide(*_args: Any, pulls: list[Any], **_named: Any) -> int:
        asked.append(pulls[0][1])
        raise RuntimeError(f"decision {len(asked)}")

    monkeypatch.setattr(hubfacts, "CONCURRENT", 1)
    monkeypatch.setattr(hubdecide, "decide_finished", decide)
    monkeypatch.setattr(hubfacts, "_step", lambda job, **_: stepped.append(job.pull.number))
    scene.builds = [finished_build() for _ in range(9)]
    run: Any = hubfacts.build_told if told else hubfacts.build_due
    with pytest.raises(RuntimeError, match="decision 1"):  # the job still shows the failure, at its end
        asyncio.run(run(scene.context, scene.reader.app, {scene.repo.id: scene.repo.org_id}))
    assert len(set(asked)) == len(asked) == len(scene.built) == 4
    assert stepped == asked
    logged = [record.getMessage() for record in caplog.records if "decision of" in record.getMessage()]
    assert [line.split("#")[1] for line in logged] == [f"{number} failed" for number in asked]


def test_the_facts_of_a_draft_are_never_older_than_a_rebuild(draft: Readied) -> None:
    """The bound of the kept time: `REBUILD_S` lies well within `MAX_AGE_S`, so what is kept is still decided on."""
    draft.out_of_draft()
    draft.build()
    age = draft.scene.clock() - draft.kept()[1]
    assert age < timedelta(seconds=hubfacts.REBUILD_S) < timedelta(seconds=hubfacts.MAX_AGE_S)
