"""A due pull request whose inputs did not change keeps its facts without a build and without a request
(`agent_hub.automerge.unchanged`, ADR-2939 "Requests of a build"), and every change of an input builds again.

The scene is the one of `test_mirrored`: one state of GitHub as the answers of its double and as the deliveries of the
webhook, with the reader's rows. `Lane` runs the real passes of builds (`hubfacts.build_due`, `build_told`)."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.automerge import basestate, hubdecide, hubfacts, mirrored, pendingwait, standing, unchanged
from agent_hub.automerge.rules import gate
from agent_hub.automerge.store import PROTECTED_PATHS
from agent_hub.coordinator import light as platform_light
from agent_hub.mergepolicy import inputs
from agent_hub.merging import conditions, requests
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.pulls.told import TOLD
from tests.platform.hub.automerge import test_hubfacts_device_parity as parity
from tests.platform.hub.automerge.test_hubfacts_requests import (
    BASE,
    COMPARE,
    FILE,
    HEAD,
    NUMBER,
    PULL,
    REPO,
    STORED,
    Desk,
    GitHub,
    stored,
)
from tests.platform.hub.automerge.test_mirrored import (
    AUTHOR,
    ENTRY,
    HUMAN,
    MERGE,
    PERSON,
    STATES,
    Scene,
    State,
    at,
    failed,
    flow,
    listed,
)
from tests.platform.hub.ghmirror import test_checks as checks

__all__ = ["stored"]
NEXT, OWN = "b" * 40, "1" * 40
ACTIVITY = f"/repos/{REPO}/activity?ref=refs/heads/feature-x"


@pytest.fixture(autouse=True)
def fresh_memory() -> None:
    TOLD.clear()
    hubfacts.reset()


class Lane:
    """The builds of a pull request that is due again and again."""

    def __init__(self, scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
        self.scene, self.stored, self.github = scene, scene.stored, GitHub(scene.state.world())
        self.decided: list[Any] = []
        monkeypatch.setattr(hubdecide, "decide_finished", lambda *_, pulls, **_named: self.decided.append(pulls))
        monkeypatch.setattr(hubdecide, "finished_of", lambda *_, **_named: True)
        for name in ("develop", "main"):
            self.branch(name, BASE)

    def branch(self, name: str, tip: str) -> None:
        self.scene.execute(
            "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, pushed_sha, read_at, ci,"
            " ci_counts) VALUES (gen_random_uuid(), %s, %s, %s, now(), %s, %s, now(), 'none', '{}')"
            " ON CONFLICT (repo_id, name) DO UPDATE SET head_sha = EXCLUDED.head_sha, pushed_sha = EXCLUDED.pushed_sha",
            self.stored.desk.org, str(self.stored.repo), name, tip, tip,
        )  # fmt: skip

    def due(self, seconds: float = 60) -> None:
        """Time passes, both witnesses look again - the ledger up to now -, and the reader's row changes."""
        self.scene.clock.advance(seconds)
        self.scene.healthy(ahead=0)
        self.stored.reconciled(self.scene.clock())
        self.changed()

    def changed(self) -> None:
        self.scene.execute("UPDATE hub.core_pull SET changed_at = changed_at + interval '1 second'")

    def build(self, *, told: bool = False) -> int:
        """One pass that keeps the facts once; every request it sent, the free ones included."""
        before, org = self.github.asked, {self.stored.repo: self.stored.desk.org}
        run: Any = hubfacts.build_told if told else hubfacts.build_due
        assert asyncio.run(run(self.stored.context, self.github, org)) == 1, self.kept()[3]
        return self.github.asked - before

    def kept(self) -> tuple[Any, datetime, datetime, str | None]:
        [row] = self.stored.desk.rows("SELECT facts, built_at, source_read_at, failure FROM hub.core_pull_facts")
        return row[0], row[1], row[2], row[3]

    def ready(self, *, told: bool = False) -> int:
        """The first builds, until one is remembered: the first asks before the base's tip settled."""
        self.due()
        self.build(told=told)
        self.due()
        return self.build(told=told)


@pytest.fixture
def lane(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> Lane:
    return Lane(Scene(stored, monkeypatch, STATES["reviewed"]), monkeypatch)


def test_a_build_whose_inputs_did_not_change_asks_nothing(lane: Lane) -> None:
    lane.ready()
    facts, built, knew, _failure = lane.kept()
    decided = len(lane.decided)
    for _ in range(3):
        lane.due(75)
        assert lane.build() == 0
        again, now, read, failure = lane.kept()
        assert (again, failure) == (facts, None)
        assert built < now == lane.scene.clock() - timedelta(seconds=mirrored.PROVEN_S)  # what the ledger proves
        assert read > knew
        built, knew = now, read
    assert len(lane.decided) == decided + 3  # its links are decided as after a build


def test_the_facts_keep_how_far_no_run_of_the_head_is_missing(lane: Lane) -> None:
    """The recovery of a lost start asks `proven_at` (`prflow.facts`): the time of the build where GitHub answered the
    workflow runs, and where the mirror did, only what the ledger had compared, however far a walk over several passes
    is behind; a renewal moves it as far as the ledger is by then. Red before: nothing kept it, and the reader took a
    fixed time before the build for it."""

    def proven() -> datetime:
        [row] = lane.stored.desk.rows("SELECT proven_at FROM hub.core_pull_facts")
        found: datetime = row[0]
        return found

    lane.due()
    young = lane.scene.held().head
    assert young is None or not young.flows  # the ledger has not reached the newest delivery of the head
    lane.build()
    assert proven() == lane.kept()[1] == lane.scene.clock()
    lane.due()
    lane.build()
    behind = 600
    lane.scene.clock.advance(behind + 300)
    lane.scene.healthy(ahead=-behind)  # compared just now, but only through a delivery of ten minutes ago
    lane.stored.reconciled(lane.scene.clock())
    lane.changed()
    held = lane.scene.held().head
    assert held is not None
    assert held.flows
    assert lane.build() > 0
    assert lane.kept()[1] == lane.scene.clock()
    assert proven() == lane.scene.clock() - timedelta(seconds=behind + mirrored.PROVEN_S)
    lane.due()
    assert lane.build() == 0
    assert proven() == lane.scene.clock() - timedelta(seconds=mirrored.PROVEN_S)


@pytest.mark.parametrize("lacks", ["created_at", "workflow_file"])
def test_a_list_of_runs_the_mirror_cannot_give_is_proven_by_the_time_github_was_asked(lane: Lane, lacks: str) -> None:
    """The ledger proves the workflow runs of the head, but the mirror lacks the time or the file of one, so the build
    read them at GitHub. Red before: the older time of the ledger stood for GitHub's answer and held the recovery of a
    lost start back."""
    lane.due()
    lane.build()
    lane.due()
    lane.build()
    lane.scene.execute(f"UPDATE hub.gh_workflow_run SET {lacks} = NULL")
    behind = 600
    lane.scene.clock.advance(behind + 300)
    lane.scene.healthy(ahead=-behind)
    lane.stored.reconciled(lane.scene.clock())
    lane.changed()
    held = lane.scene.held()
    assert held.head is not None
    assert held.head.flows
    assert held.answer(f"/repos/{STORED}/actions/runs", (("head_sha", HEAD),)) is None
    assert held.proven_at < lane.scene.clock() - timedelta(seconds=behind)
    lane.github.known.clear()  # so an answer as before is counted too
    lane.github.spent()
    lane.build()
    assert f"/repos/{REPO}/actions/runs" in lane.github.spent()
    assert lane.stored.desk.rows("SELECT proven_at FROM hub.core_pull_facts") == [(lane.scene.clock(),)]


def test_the_job_of_the_events_renews_the_same_way(lane: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    lane.scene.reader(review1_on_head=True, review1_result="no_defect")
    lane.ready(told=True)
    woken: list[str] = []
    monkeypatch.setattr(requests, "facts_kept", lambda *_: True)
    monkeypatch.setattr(hubfacts, "wake", woken.append)
    lane.due()
    TOLD.tell([(lane.stored.repo, NUMBER)])
    assert lane.build(told=True) == 0
    assert woken == [requests.EXECUTE_JOB]  # a live merge request waited for these facts
    assert TOLD.known() == {}
    assert lane.decided[-1] == [(lane.stored.repo, NUMBER)]


def comment(lane: Lane) -> None:
    more = {**HUMAN, "id": 90, "created_at": at(5), "updated_at": at(5)}
    issue = {"number": NUMBER, "state": "open", "pull_request": {"url": "https://example.invalid"}}
    lane.stored.deliver(("issue_comment", {"action": "created", "issue": issue, "comment": more}))
    lane.scene.reader(comments=3)


def label(lane: Lane) -> None:
    item = {**lane.scene.state.item(), "labels": [{"id": 4, "name": "ci", "color": "ededed"}], "updated_at": at(6)}
    lane.github.world.answers[PULL] = item
    lane.stored.deliver(
        ("pull_request", {"action": "edited", "number": NUMBER, "pull_request": item, "sender": AUTHOR})
    )


def red(lane: Lane) -> None:
    lane.stored.deliver(("check_run", failed("test", 2)))
    lane.scene.reader(ci="failure", ci_counts='{"success": 1, "failure": 1}')


CHANGES: dict[str, Callable[[Lane], object]] = {
    "a comment": comment,
    "a label": label,
    "a check": red,
    "a check of the merge commit": lambda lane: lane.stored.deliver(("check_run", failed("test", 9, sha=MERGE))),
    "a push to the base": lambda lane: lane.branch("develop", NEXT),
    "a push to the default branch": lambda lane: lane.branch("main", NEXT),
    "a rule": lambda _lane: standing.said("repository_ruleset", b"{}"),
    "a conflict": lambda lane: lane.scene.reader(mergeable="conflict", mergeable_head_sha=HEAD, mergeable_current=True),
    "the rules' time": lambda lane: lane.due(standing.STANDS_S),
    "another build": lambda lane: lane.scene.execute(
        "UPDATE hub.core_pull_facts SET built_at = built_at - '1 s'::interval"
    ),
}


@pytest.mark.parametrize("name", CHANGES)
def test_every_change_of_an_input_builds_again(lane: Lane, name: str) -> None:
    lane.ready()
    lane.due()
    assert lane.build() == 0
    CHANGES[name](lane)
    lane.due()
    assert lane.build() > 0


def test_a_check_that_starts_to_run_builds_nothing(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = Lane(Scene(stored, monkeypatch, STATES["running"]), monkeypatch)
    stored.deliver(("check_run", checks.run(2, "queued", 2, name="test")))
    lane.scene.reader(ci="pending", ci_counts='{"pending": 2}')
    lane.due()
    lane.build()
    lane.due(pendingwait.WAIT_S)  # sooner, a head whose checks run is not built again for its checks alone
    lane.build()
    stored.deliver(("check_run", checks.run(2, "in_progress", 3, name="test")))
    lane.due(mirrored.PROVEN_S + 1)  # the ledger looked beyond the news
    assert lane.build() == 0


def test_a_check_the_reader_knows_and_the_mirror_missed_is_never_renewed(lane: Lane) -> None:
    """A green check runs again and the delivery of it was lost: the rows of the mirror are the same as before."""
    lane.ready()
    before, facts = lane.scene.held().digest, lane.kept()[0]
    lane.scene.reader(ci="pending", ci_counts='{"pending": 1}')
    lane.github.world.lists[f"/repos/{REPO}/commits/{HEAD}/check-runs"] = [checks.run(2, "queued", 6)["check_run"]]
    lane.due()
    assert lane.scene.held().digest == before
    assert lane.build() > 0
    assert lane.kept()[0] != facts  # GitHub's rows of the check that runs again


def test_a_renewal_never_makes_an_old_check_newer_than_the_ledger_proves(lane: Lane) -> None:
    """A check of the merge commit that runs again after the facts stays a change after them."""
    lane.ready()
    built = lane.kept()[1]
    lane.scene.clock.advance(30)
    again = lane.scene.clock()
    row = ("check_run", "lint", "", "in_progress", None, 9, again, None, None, MERGE)
    lane.due(10)
    assert lane.build() == 0
    renewed = lane.kept()[1]
    assert renewed == built  # nothing was read again, and the ledger proves nothing newer
    assert conditions._merge_check_changed([row], HEAD, renewed)


def test_a_merge_commit_s_check_the_hub_saw_run_again_is_never_renewed(lane: Lane) -> None:
    green = checks.run(9, "completed", 4, conclusion="success", name="lint", sha=MERGE)
    lane.stored.deliver(("check_run", green))
    lane.github.world.lists[f"/repos/{REPO}/commits/{MERGE}/check-runs"] = [green["check_run"]]
    lane.ready()
    lane.due()
    assert lane.build() == 0
    lane.scene.execute("UPDATE hub.core_check SET status = 'queued', conclusion = NULL WHERE head_sha = %s", MERGE)
    lane.due()
    assert lane.build() > 0


def test_facts_the_ledger_cannot_prove_fresh_are_built_when_they_aged(
    lane: Lane, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(standing, "STANDS_S", 3600)  # the rules of the repository are not what builds again
    lane.ready()
    lane.scene.clock.advance(hubfacts.REBUILD_S)
    lane.scene.execute("UPDATE hub.gh_hook_health SET compared_at = %s, listed_at = %s", *[lane.scene.clock()] * 2)
    lane.stored.reconciled(lane.scene.clock())
    lane.changed()  # no webhook was sent since: the list was compared, but only through the last delivery
    assert lane.build() > 0
    assert lane.kept()[1] == lane.scene.clock()


def test_a_whole_build_runs_at_least_every_hour(lane: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    lane.ready()
    monkeypatch.setattr(unchanged, "WHOLE_S", 90)
    lane.due()
    assert lane.build() == 0
    lane.due()
    assert lane.build() > 0


def test_a_check_of_the_merge_commit_the_mirror_loses_builds_again(lane: Lane) -> None:
    lane.ready()
    held = lane.scene.held()
    seen = unchanged.UNCHANGED.of((lane.stored.repo, NUMBER))
    assert seen is not None
    assert unchanged.merged_of(held, None) is None
    held.merges[MERGE] = None
    tips = {"develop": BASE, "main": BASE}
    assert not seen.same(seen.inputs, held, tips, lane.scene.clock())


# ------------------------------------------------------------------------------------------------ never remembered


def odd(**pull: Any) -> Callable[[Lane], object]:
    return lambda lane: lane.github.world.answers[PULL].update(pull)


def broken(lane: Lane) -> None:
    lane.github.world.answers[f"/repos/{REPO}/rules/branches/develop"] = parity.Broken()


UNSURE: dict[str, Callable[[Lane], object]] = {
    "a blocked merge": odd(mergeable_state="blocked"),
    "an older answer": odd(updated_at=at(1)),
    "an answer without a time": odd(updated_at=None),
    "an unlisted base": lambda lane: lane.scene.execute(
        "UPDATE hub.core_branch SET unlisted_at = now() WHERE name = 'develop'"
    ),
    "an unlisted default branch": lambda lane: lane.scene.execute(
        "UPDATE hub.core_branch SET unlisted_at = now() WHERE name = 'main'"
    ),
    "no push named": lambda lane: lane.github.world.answers.update({ACTIVITY: []}),
    "a list the mirror cannot say": lambda lane: lane.scene.reader(comments=9),
    "a merge commit the mirror cannot say": lambda lane: lane.stored.deliver(
        ("check_run", failed("test", 9, sha=MERGE, suite=777, app=(15368, "github-actions")))
    ),
    "a read that failed": broken,
}


@pytest.mark.parametrize("name", UNSURE)
def test_a_build_that_is_not_sure_is_never_remembered(lane: Lane, name: str) -> None:
    UNSURE[name](lane)
    lane.ready()
    assert unchanged.UNCHANGED.of((lane.stored.repo, NUMBER)) is None
    lane.due()
    assert lane.build() > 0


def test_an_approver_s_permission_is_asked_by_every_build(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = Lane(Scene(stored, monkeypatch, State(reviews=listed([(1, PERSON, "APPROVED", HEAD)]))), monkeypatch)
    lane.github.world.answers[f"/repos/{REPO}/collaborators/person/permission"] = {"permission": "write"}
    lane.ready()
    assert unchanged.UNCHANGED.of((stored.repo, NUMBER)) is None


def test_annotations_count_only_once_github_gave_them(lane: Lane) -> None:
    read = hubfacts.AppRead(lane.github, lane.scene.clock, settled=hubfacts.SETTLED)  # type: ignore[arg-type]
    path = f"/repos/{STORED}/check-runs/1/annotations"
    job: Any = SimpleNamespace(held=lane.scene.held(), tips={})
    ask = hubfacts.Ask("list", path)
    assert hubfacts._covers(read, ask, job, "develop", MERGE) is None
    read._settle("list", path, (), [{"message": "x"}], link="", now=lane.scene.clock())
    assert hubfacts._covers(read, ask, job, "develop", MERGE) == {}


def test_a_failed_build_forgets_the_one_before(lane: Lane) -> None:
    lane.ready()
    key = (lane.stored.repo, NUMBER)
    assert unchanged.UNCHANGED.of(key) is not None
    lane.github.world.answers[PULL] = GitHubAppError("unavailable", 502)
    lane.scene.reader(draft=False)
    label_free = lane.github.world.answers[PULL]
    comment(lane)
    lane.due()
    lane.build()
    assert lane.kept()[3] == label_free.code
    assert unchanged.UNCHANGED.of(key) is None


def test_a_renewal_decides_no_link_of_an_unfinished_pull_request(lane: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hubdecide, "finished_of", lambda *_, **_named: False)
    lane.ready()
    lane.due()
    assert lane.build() == 0
    assert lane.decided == []


def test_a_build_without_standing_answers_of_the_repository_is_not_remembered(lane: Lane) -> None:
    lane.ready()
    held, clock = lane.scene.held(), lane.scene.clock
    read = hubfacts.AppRead(lane.github, clock, settled=hubfacts.SETTLED)  # type: ignore[arg-type]
    asyncio.run(read.get(f"/repos/{STORED}/pulls/{NUMBER}"))
    pull = SimpleNamespace(full_name=STORED, number=NUMBER, coordinated=False, conflicted=False)
    tips = {"develop": BASE, "main": BASE}
    ruled: dict[str, Any] = {"gated": (), "repairing": (), "noticing": (), "verified_rows": False}
    job: Any = SimpleNamespace(held=held, pull=pull, tips=tips, at=clock(), fell_back=False, visual=(), **ruled)
    built = hubfacts.Built(HEAD, "develop", {}, hubfacts.Checked(True))
    named: dict[str, Any] = {"finished": False, "used": hubfacts.Used()}
    assert hubfacts._seen(lane.stored.context, read, job, built, (), **named) is not None
    standing.STANDING.forget()
    assert hubfacts._seen(lane.stored.context, read, job, built, (), **named) is None


def test_a_build_whose_base_moved_on_is_remembered_by_the_definition_at_the_proven_tip(
    lane: Lane, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The base moved since GitHub recorded it for the pull request: the build that read the definition at the proven
    tip alone is remembered, one that read it at the recorded base is not."""
    lane.ready()
    monkeypatch.setattr(platform_light, "platform_runs", lambda _repo: True)
    held, clock = lane.scene.held(), lane.scene.clock
    read = hubfacts.AppRead(lane.github, clock, settled=hubfacts.SETTLED)  # type: ignore[arg-type]
    lane.github.world.answers[PULL]["base"]["sha"] = NEXT
    asyncio.run(read.get(f"/repos/{STORED}/pulls/{NUMBER}"))
    pull = SimpleNamespace(full_name=STORED, number=NUMBER, coordinated=False, conflicted=False)
    ruled: dict[str, Any] = {"gated": (), "repairing": (), "noticing": (), "verified_rows": False}
    tips = {"develop": BASE, "main": BASE}
    job: Any = SimpleNamespace(held=held, pull=pull, tips=tips, at=clock(), fell_back=False, visual=(), **ruled)
    built = hubfacts.Built(HEAD, "develop", {}, hubfacts.Checked(True))
    named: dict[str, Any] = {"finished": False, "used": hubfacts.Used()}
    path = f"/repos/{held.repo}/contents/{gate.PATH}"
    at_tip, at_recorded = (hubfacts.Ask("one", path, (("ref", sha),)) for sha in (BASE, NEXT))
    assert hubfacts._seen(lane.stored.context, read, job, built, (at_tip,), **named) is not None
    assert hubfacts._seen(lane.stored.context, read, job, built, (at_tip, at_recorded), **named) is None


def test_a_build_is_remembered_only_when_each_branch_was_listed_at_its_own_tip(
    lane: Lane, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The base is `develop`, the default branch `main`, each listed at the commit GitHub names as its tip. Red before
    for the two exchanged: both commits were a proven tip of some branch, so the build was remembered although neither
    branch was judged at its own."""
    lane.ready()
    lane.branch("main", NEXT)
    held, clock = lane.scene.held(), lane.scene.clock
    read = hubfacts.AppRead(lane.github, clock, settled=hubfacts.SETTLED)  # type: ignore[arg-type]
    asyncio.run(read.get(f"/repos/{STORED}/pulls/{NUMBER}"))
    pull = SimpleNamespace(full_name=STORED, number=NUMBER, coordinated=False, conflicted=False)
    ruled: dict[str, Any] = {"gated": (), "repairing": (), "noticing": (), "verified_rows": False}
    tips = {"develop": BASE, "main": NEXT}
    job: Any = SimpleNamespace(held=held, pull=pull, tips=tips, at=clock(), fell_back=False, visual=(), **ruled)
    built = hubfacts.Built(HEAD, "develop", {}, hubfacts.Checked(True))
    monkeypatch.setattr(hubfacts.Used, "settled", lambda *_: True)
    monkeypatch.setattr(hubfacts.Used, "current", lambda *_: True)
    path = f"/repos/{held.repo}/contents/.github/workflows"

    async def listing(named: dict[str, str]) -> list[hubfacts.Ask]:
        """The listings of a build to which GitHub names these tips."""

        async def get(at: str) -> dict[str, Any]:
            return {"object": {"sha": named[at.rpartition("/")[2]]}}

        tips = [await hubfacts._tip(SimpleNamespace(get=get), held.repo, branch) for branch in named]
        return [hubfacts.Ask("one", path, (("ref", tip),)) for tip in tips]

    def seen(**named: str) -> Any:
        used = hubfacts.Used()
        using = hubfacts.USED.set(used)
        try:
            asks = asyncio.run(listing(named))
        finally:
            hubfacts.USED.reset(using)
        return hubfacts._seen(lane.stored.context, read, job, built, asks, finished=False, used=used)

    both = seen(develop=BASE, main=NEXT)
    assert both is not None
    assert both.tips == (("develop", BASE), ("main", NEXT))
    assert seen(develop=BASE).tips == (("develop", BASE),)
    assert seen(develop=NEXT, main=BASE) is None
    assert seen(develop=NEXT) is None  # the base was judged at another commit, which is the tip of `main`
    assert seen(develop=BASE, main=OWN) is None


def test_the_memory_is_bounded(lane: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    lane.ready()
    seen = unchanged.UNCHANGED.of((lane.stored.repo, NUMBER))
    monkeypatch.setattr(unchanged, "SEEN_MAX", 1)
    memory = unchanged.Unchanged()
    for number in (1, 2):
        memory.keep((lane.stored.repo, number), seen)
    assert list(memory._seen) == [(lane.stored.repo, 2)]


# ------------------------------------------------------------------------------------------------ the base of a merge


def merged(lane: Lane, sha: str) -> None:
    lane.scene.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " idempotency_key, state, merge_sha, created_at, updated_at, ended_at) SELECT gen_random_uuid(), r.org_id,"
        " gen_random_uuid(), r.full_name, 8, 'develop', %s, 'hub', 'auto_merge', 'key-00001', 'merged', %s, %s, %s, %s"
        " FROM hub.core_repo r WHERE r.id = %s",
        HEAD, sha, *[lane.scene.clock()] * 3, str(lane.stored.repo),
    )  # fmt: skip


def test_a_merge_of_the_hub_builds_again_before_its_push_arrives(lane: Lane) -> None:
    lane.ready()
    merged(lane, NEXT)
    lane.scene.clock.advance(1)
    lane.changed()
    assert lane.build() > 0  # the branch's row still names the commit before the merge
    lane.branch("develop", NEXT)
    with lane.stored.desk.hub.pool.connection() as connection:
        assert standing.tips(connection, lane.stored.repo, lane.scene.clock())["develop"] == NEXT


# ------------------------------------------------------------------------------------------------ what the base changed


def covered(stored: Desk, monkeypatch: pytest.MonkeyPatch, **signed: Any) -> Lane:
    """The builds of a pull request the hub takes the base into, while the merge executor is on: they read the head's
    commit too, whose signature GitHub calls `signed` (`basestate`)."""

    async def as_built(_read: Any, _repo: str, built: hubfacts.Built, **_named: Any) -> hubfacts.Built:
        return built

    monkeypatch.setattr(inputs, "enabled", lambda _switches: True)
    monkeypatch.setattr(inputs, "with_inputs", as_built)
    author = {**AUTHOR, "login": "dfx-agent[bot]"}
    state = State(pull={"user": author}, comments=list(STATES["reviewed"].comments))
    lane = Lane(Scene(stored, monkeypatch, state), monkeypatch)
    lane.scene.execute("UPDATE hub.core_pull SET author = %s WHERE number = %s", author["login"], NUMBER)
    lane.scene.execute(
        "INSERT INTO hub.org_release_branches (org_id, set_at) SELECT org_id, now() FROM hub.core_repo WHERE id = %s"
        " ON CONFLICT DO NOTHING",
        str(stored.repo),
    )
    compared(lane.github.world, BASE)
    lane.github.world.answers |= {
        f"/repos/{REPO}/git/ref/heads/develop": {"object": {"sha": BASE}},
        f"/repos/{REPO}/git/commits/{HEAD}": {
            "sha": HEAD,
            "parents": [{"sha": BASE}],
            "author": {"email": None},
            "verification": signed,
        },
    }
    return lane


def test_facts_with_the_state_of_the_base_are_renewed_without_a_request(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    lane = covered(stored, monkeypatch, verified=True, reason="valid")
    lane.ready()
    state = lane.kept()[0][basestate.KEY]
    assert (state["tip"], state["merge_base"], state["total"]) == (BASE, BASE, 0)
    assert (state["parents"], state["verified"], state["by_app"]) == ([BASE], True, False)
    for _ in range(3):
        lane.due(75)
        assert lane.build() == 0
    assert lane.kept()[0][basestate.KEY] == state
    lane.branch("develop", NEXT)  # the base moved: what it changed is read again
    lane.due()
    assert lane.build() > 0


@pytest.mark.parametrize("on", [True, False])
def test_facts_from_before_the_base_rule_covered_the_pull_request_are_built_once_more(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, *, on: bool
) -> None:
    """Red before: every renewal kept the facts without the state of the base, so a merge request waited 30 minutes for
    it and ended `base_unknown`. Without the merge executor no build reads the state, so none is asked for."""
    lane = covered(stored, monkeypatch, verified=True, reason="valid")
    monkeypatch.setattr(inputs, "enabled", lambda _switches: on)
    release = "UPDATE hub.org_release_branches SET branches = %s"
    lane.scene.execute(release, ["develop"])
    lane.ready()
    lane.due()
    assert lane.build() == 0  # its base is a release branch, which the rule leaves out: renewed without the state
    assert basestate.KEY not in lane.kept()[0]
    lane.scene.execute(release, ["main"])
    lane.due()
    assert (lane.build() > 0) is on
    assert (basestate.KEY in lane.kept()[0]) is on
    lane.due()
    assert lane.build() == 0  # once


def test_a_signature_github_could_not_check_is_read_again(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = covered(stored, monkeypatch, verified=False, reason="gpgverify_unavailable")
    lane.ready()
    assert lane.kept()[0][basestate.KEY] == {"unread": True}
    lane.github.world.answers[f"/repos/{REPO}/git/commits/{HEAD}"]["verification"] = {"verified": True}
    lane.due()
    assert lane.build() > 0
    assert lane.kept()[0][basestate.KEY]["verified"] is True


# ------------------------------------------------------------------------------------------------ the requests

STEPS = ("first", "settled", "again", "check runs", "check ended", "comment", "base pushed", "base settled", "re-read")
MEASURED: dict[str, dict[str, tuple[int, int]]] = {
    "before": {
        "first": (26, 25),
        "settled": (21, 3),
        "again": (19, 0),
        "check runs": (19, 3),
        "check ended": (19, 4),
        "comment": (19, 1),
        "base pushed": (22, 7),
        "base settled": (19, 0),
        "re-read": (19, 0),
    },
    "now": {
        "first": (24, 24),
        "settled": (6, 3),
        "again": (0, 0),
        "check runs": (5, 2),
        "check ended": (5, 3),
        "comment": (13, 1),
        "base pushed": (5, 4),
        "base settled": (2, 0),
        "re-read": (0, 0),
    },
    "now, entered": {
        "first": (23, 23),
        "settled": (6, 3),
        "again": (0, 0),
        "check runs": (4, 1),
        "check ended": (4, 2),
        "comment": (12, 1),
        "base pushed": (5, 4),
        "base settled": (2, 0),
        "re-read": (0, 0),
    },
}
"""Of each build of one pull request every request and, behind it, the counted ones: as before #3107, now, and now on
a head that carries the entry of the light checks (`ENTRY`).

The builds: the first; one after the base's tip settled; one with nothing changed; a check that goes from queued to
running; its end; a comment; a push to the base; one after that tip settled; the reader's re-read after the push.

A minute passes before each. The ledger has not reached a change that young, so GitHub is asked: after a check for the
workflow runs and for the statuses, of which the head has none, after a comment and in the first build also for the
three lists of the pull request and the checks of the merge commit. Where the mirror holds no entry of the light checks
or other display of the hub on the head, its check runs are asked as well (`mirrored.Mirrored._entered`, #4392): no
count shows a lost delivery of a display, and a rule reads whether the head carries one; with the entry they are not."""


class Before(hubfacts.AppRead):
    """The read as it was: nothing shared about the repository, and every pair of a base and a head asked."""

    def __init__(self, app: Any, clock: Any, *, settled: Any = None, stands: Any = None) -> None:
        super().__init__(app, clock, settled=settled)

    async def _moved_base(self, repo: str, base: str, head: str) -> None:
        return None


async def unmirrored(_context: Any, job: Any) -> Any:
    return job


def as_before(patch: pytest.MonkeyPatch) -> None:
    """The builds before #3107, but for the second comparison of a pair, which is not put back."""
    patch.setattr(hubfacts, "AppRead", Before)
    patch.setattr(hubfacts, "_mirror", unmirrored)
    patch.setattr(hubfacts, "_renew", lambda *_: False)
    patch.setattr(hubfacts, "_fixed", lambda path, _query: hubfacts._SETTLED_RE.fullmatch(path) is not None)


def compared(world: parity.World, tip: str, **changes: Any) -> None:
    """GitHub's comparison of the base's `tip` with the head."""
    world.answers[COMPARE.replace(BASE, tip)] = {
        "status": "ahead", "behind_by": 0, "ahead_by": 1, "total_commits": 1, "commits": [{"sha": OWN}],
        "merge_base_commit": {"sha": BASE}, "files": [{**FILE, "patch": "@@ -1 +1 @@"}], **changes,
    }  # fmt: skip


def told(lane: Lane, state: State, *, push: bool = False) -> None:
    """GitHub answers `state`; after a `push` to the base with another merge commit and the new tip's comparisons."""
    world = lane.github.world = state.world()
    compared(world, BASE)
    if push:
        other = "9" * 40
        world.answers[PULL] |= {"base": {**parity.base("develop"), "sha": NEXT}, "merge_commit_sha": other}
        for kind in ("check-runs", "statuses"):
            world.lists[f"/repos/{REPO}/commits/{other}/{kind}"] = []
        world.lists[f"/repos/{REPO}/actions/runs?head_sha={other}"] = []
        world.answers[f"/repos/{REPO}/commits/{other}/status"] = {"sha": other, "statuses": [], "total_count": 0}
        world.answers[f"/repos/{REPO}/commits/{NEXT}"] = {"sha": NEXT}
        compared(world, NEXT, behind_by=1, status="diverged")
        between = {"status": "ahead", "behind_by": 0, "ahead_by": 1, "total_commits": 1, "commits": [{"sha": NEXT}]}
        path = f"/repos/{REPO}/compare/{BASE}...{NEXT}"
        world.answers[path] = {**between, "merge_base_commit": {"sha": BASE}, "files": []}


@pytest.mark.parametrize("way", MEASURED)
def test_the_requests_of_builds_as_before_and_now(stored: Desk, monkeypatch: pytest.MonkeyPatch, way: str) -> None:
    if way == "before":
        as_before(monkeypatch)
    running = flow(1, "in_progress", 2, suite=500)
    entry = [ENTRY] if way == "now, entered" else []
    runs = [checks.run(1, "queued", 2), *entry]
    state = State(runs=runs, flows=[running], comments=list(STATES["reviewed"].comments))
    lane = Lane(Scene(stored, monkeypatch, state), monkeypatch)
    found: dict[str, tuple[int, int]] = {}
    push = False
    for step in STEPS:
        if step == "check runs":
            state.runs = [checks.run(1, "in_progress", 3), *entry]
            stored.deliver(("check_run", state.runs[0]))
        if step == "check ended":
            state.runs = [checks.run(1, "completed", 4, conclusion="success"), *entry]
            state.flows = [flow(1, "completed", 4, conclusion="success", suite=500)]
            stored.deliver(("check_run", state.runs[0]), ("workflow_run", state.flows[0]))
            lane.scene.reader(ci="success", ci_counts='{"success": 1}')
        if step == "comment":
            comment(lane)
            state.comments.append({**HUMAN, "id": 90, "created_at": at(5), "updated_at": at(5)})
        if step == "base pushed":
            push = True
            lane.branch("develop", NEXT)
        told(lane, state, push=push)
        lane.due()
        lane.github.spent()
        pendingwait.WAITS.clear()  # the requests of a build are counted, not when it runs (`test_pendingwait`)
        every = lane.build()
        found[step] = (every, len(lane.github.spent()))
        # the facts are those a build straight from GitHub's answers gives
        github = GitHub(lane.github.world)
        plain: Any = hubfacts.AppRead(github, lane.scene.clock)  # type: ignore[arg-type]
        fresh = asyncio.run(hubfacts.build(plain, STORED, NUMBER, protected=PROTECTED_PATHS, now=lane.scene.clock()))
        assert lane.kept()[0] == json.loads(json.dumps(fresh.facts))
    assert found == MEASURED[way]


# ------------------------------------------------------------------------------------------------ a push to a busy base

OPEN = 20
PUSHES = ("pushed", "tip settled", "re-read")
PUSHED: dict[str, dict[str, tuple[int, int]]] = {
    "before": {"pushed": (307, 102), "tip settled": (285, 0), "re-read": (285, 0)},
    "now": {"pushed": (26, 23), "tip settled": (21, 0), "re-read": (0, 0)},
}
"""Of the passes after one push to the base of `OPEN` reviewed pull requests every request and, behind it, the counted
ones, for all of them together: the builds of the push, those after the base's tip settled, and those after the reader
read every pull request again."""


def nth(value: Any, k: int) -> Any:
    """GitHub's answers or deliveries of the pull request of `State`, told of the `k`-th one."""
    text = json.dumps(value)
    for name, sha in ((HEAD, "a"), (MERGE, "c"), ("9" * 40, "9")):
        text = text.replace(name, f"{k:039x}{sha}")
    for name in ("pulls/{}", "issues/{}", '"number": {}'):
        text = re.sub(name.format(NUMBER) + r"\b", name.format(100 + k), text)
    return json.loads(text.replace('"id": 1207', f'"id": {5000 + k}').replace("feature-x", f"feature-{k}"))


def state_of(k: int) -> State:
    """A reviewed pull request with a green check, the IDs of its own objects not those of another one."""
    comments = [{**item, "id": item["id"] + 1000 * k} for item in STATES["reviewed"].comments]
    run = checks.run(1000 + k, "completed", 4, conclusion="success", suite=2000 + k)
    done = flow(1, "completed", 4, conclusion="success", suite=2000 + k, run_id=3000 + k)
    return State(runs=[run], flows=[done], comments=comments)


def world_of(*, push: bool) -> parity.World:
    """GitHub with all of them, before or after the push."""
    found = parity.World()
    for k in range(1, OPEN + 1):
        lane: Any = SimpleNamespace(github=SimpleNamespace(world=None))
        told(lane, state_of(k), push=push)
        world = lane.github.world
        found.answers |= {nth(path, k): nth(value, k) for path, value in world.answers.items()}
        found.lists |= {nth(path, k): nth(value, k) for path, value in world.lists.items()}
        found.files |= world.files
    return found


def opened(lane: Lane) -> None:
    """The deliveries and the reader's rows of all of them, each a pull request of the same task, both reviews clean."""
    lane.scene.reader(
        review1_on_head=True, review1_result="no_defect", review2_on_head=True, review2_result="no_defect"
    )
    for k in range(1, OPEN + 1):
        lane.stored.deliver(*(nth(sent, k) for sent in state_of(k).deliveries()))
        own = json.dumps({"number": 100 + k, "head_sha": nth(HEAD, k)})
        own_task = "t.id = (SELECT ct.id FROM hub.core_pull_task ct WHERE ct.number = %s)"
        named = "t.number = %s"
        rows = (("pr_involvement", "{}", own_task), ("core_pull_task", own, named), ("core_pull", own, named))
        for table, change, which in rows:
            lane.scene.execute(
                f"INSERT INTO hub.{table} SELECT n.* FROM hub.{table} t, jsonb_populate_record(t, %s::jsonb ||"
                f" jsonb_build_object('id', md5(t.id::text || %s)::uuid)) n WHERE {which}",
                change, str(k), NUMBER,
            )  # fmt: skip
    lane.scene.execute("UPDATE hub.core_pull SET state = 'closed' WHERE number = %s", NUMBER)


@pytest.mark.parametrize("way", PUSHED)
def test_the_requests_of_one_push_to_a_base_with_many_pull_requests(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    if way == "before":
        as_before(monkeypatch)
    lane = Lane(Scene(stored, monkeypatch, STATES["reviewed"]), monkeypatch)
    opened(lane)
    org: Any = {stored.repo: stored.desk.org}

    def built() -> tuple[int, int]:
        lane.due(120)
        before = lane.github.asked
        lane.github.spent()
        assert asyncio.run(hubfacts.build_due(stored.context, lane.github, org)) == OPEN  # type: ignore[arg-type]
        assert stored.desk.rows("SELECT count(*) FROM hub.core_pull_facts WHERE failure IS NOT NULL") == [(0,)]
        return lane.github.asked - before, len(lane.github.spent())

    lane.github.world = world_of(push=False)
    for _ in range(3):
        built()
    lane.github.world = world_of(push=True)
    lane.branch("develop", NEXT)
    assert {step: built() for step in PUSHES} == PUSHED[way]
    # the facts are those builds straight from GitHub's answers give
    facts = dict(stored.desk.rows("SELECT number, facts FROM hub.core_pull_facts"))
    for number, kept in facts.items():
        plain: Any = hubfacts.AppRead(GitHub(lane.github.world), lane.scene.clock)  # type: ignore[arg-type]
        fresh = asyncio.run(hubfacts.build(plain, STORED, number, protected=PROTECTED_PATHS, now=lane.scene.clock()))
        assert kept == json.loads(json.dumps(fresh.facts))
    assert len(facts) == OPEN
