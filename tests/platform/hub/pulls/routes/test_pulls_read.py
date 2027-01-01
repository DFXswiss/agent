"""U-HUB-pulls-read (ADR-1137 section 7): the four reads of the core pull requests for a member of the organization -
the summary with its counts, totals, branches and reader states, the filtered and paged list with every field and the
task, one pull request with its checks and review comments, the change feed - each answer within its contract, read
audited, a stranger refused, a malformed value refused, and each read's time in the histogram."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.contexts.watch import WORKING_ROLES
from agent_hub.pulls import metrics, read
from agent_hub.pulls.redbranch import store
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import SHA_A, SHA_B, SHA_C, Seed

Json = dict[str, Any]


def base(desk: Desk) -> str:
    return f"/v1/orgs/{desk.scene.org}/pulls"


def get(desk: Desk, path: str = "", status: int = 200, **params: str) -> Json:
    """A read of the reader; a refused malformed request is outside the request contract on purpose."""
    extensions = NOT_CONTRACT if status == 400 else {}
    response = desk.scene.reader.browser.get(base(desk) + path, params=params, extensions=extensions)
    assert response.status_code == status, response.text
    return dict(response.json())


def number(desk: Desk, task: str) -> int:
    return int(desk.fleet.rows("SELECT number FROM hub.task WHERE id = %s", task)[0][0])


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def estate(desk: Desk, seed: Seed) -> dict[str, str]:
    """Two listed repositories (one by an alias) with branches and pull requests of every class, an unlisted one, and
    a repository of another organization."""
    now = seed.now
    agent = seed.repo(
        "dfxswiss/agent",
        github_id=7,
        private=False,
        default_branch="develop",
        read_at=now,
        open_issues=4,
        reader="ok",
        reconcile_seconds=60,
    )
    api = seed.repo(
        "dfxswiss/invented", alias="api", private=True, open_issues=None, reader="throttled", reader_reset_at=now
    )
    # an unlisted repository keeps its rows (E-66): an open, a release and a merged pull request no read may list
    gone = seed.repo("dfxswiss/gone", unlisted_at=now)
    seed.pull(gone, 1, title="Stale 1")
    seed.pull(gone, 2, head="develop", base="staging", counted=False, release=True, **{"class": "release"})
    seed.pull(gone, 3, state="merged", merged_by="someone", merged_at=now, closed_at=now)
    # another organization's repository with a pull request, its change, a check of its head and a review comment:
    # no read of this organization may name them (the organization boundary of every route)
    other = seed.id()
    elsewhere = seed.repo("dfxswiss/elsewhere", org=other)
    elsewhere_pull = seed.pull(elsewhere, 1, org_id=other, author="other")
    elsewhere_change = seed.id()
    seed.insert(
        "core_pull_change",
        {
            "id": elsewhere_change,
            "org_id": other,
            "repo_id": elsewhere,
            "number": 1,
            "at": now,
            "kind": "opened",
            "to_value": "open",
            "cause": "reconcile",
        },
    )
    seed.insert(
        "core_check",
        {
            "id": seed.id(),
            "org_id": other,
            "repo_id": elsewhere,
            "head_sha": SHA_A,
            "kind": "status",
            "name": "elsewhere",
            "status": "pending",
            "github_id": 3,
            "read_at": now,
        },
    )
    seed.insert(
        "core_review",
        {
            "id": seed.id(),
            "org_id": other,
            "repo_id": elsewhere,
            "number": 1,
            "comment_id": 4,
            "run": 1,
            "result": "no_defect",
            "defects": 0,
            "author": "other",
            "at": now,
            "read_at": now,
        },
    )
    seed.branch(agent, "develop", head_sha=SHA_A, ci="failure", ci_counts='{"failure": 1}', read_at=now)
    seed.branch(agent, "main", head_sha=SHA_B, ci="success")
    seed.branch(agent, "staging", unlisted_at=now)
    seed.branch(api, "develop", ci="success")
    ids = {
        "waiting": seed.pull(agent, 1),
        "draft": seed.pull(agent, 2, draft=True, **{"class": "draft"}),
        "conflict": seed.pull(agent, 3, mergeable="conflict", mergeable_head_sha=SHA_A, **{"class": "conflict"}),
        "red": seed.pull(agent, 4, ci="failure", ci_counts='{"failure": 2}', **{"class": "red"}),
        "ready": seed.pull(
            agent,
            5,
            mergeable="clean",
            mergeable_head_sha=SHA_A,
            mergeable_base_sha=SHA_B,
            mergeable_current=True,
            ci="success",
            review1_count=1,
            review1_result="no_defect",
            review1_head_sha=SHA_A,
            review1_on_head=True,
            merge_ready=True,
            author="dfx-agent[bot]",
            labels=["ci", "hub"],
            comments=3,
            comment_id=99,
            comment_author="someone",
            comment_at=now,
            review_decision="APPROVED",
            **{"class": "merge_ready"},
        ),
        "superseded": seed.pull(agent, 6, title="Superseded by 7", **{"class": "superseded"}),
        "release": seed.pull(
            agent, 7, head="develop", base="staging", counted=False, release=True, **{"class": "release"}
        ),
        "main": seed.pull(agent, 8, base="main", counted=False),
        "merged": seed.pull(
            agent,
            9,
            state="merged",
            merged_by="someone",
            merged_at=now,
            closed_at=now,
            written_by="delivery",
            delivery_seq=12,
        ),
        "api_pull": seed.pull(api, 1, head_sha=SHA_C, author="other"),
    }
    # a third listed repository whose open pull requests into `main` are all uncounted, each of a class the summary
    # counts only among the counted ones, and a release pull request that is merge-ready: the summary counts none of
    # them but the release (`agent_hub.pulls.read.SUMMARY`, `p.counted`)
    uncounted = seed.repo("dfxswiss/uncounted")
    seed.pull(uncounted, 1, base="main", counted=False, draft=True, **{"class": "draft"})
    seed.pull(uncounted, 2, base="main", counted=False, mergeable="conflict", **{"class": "conflict"})
    seed.pull(uncounted, 3, base="main", counted=False, ci="failure", **{"class": "red"})
    seed.pull(uncounted, 4, base="main", counted=False, **{"class": "superseded"})
    seed.pull(
        uncounted,
        5,
        head="staging",
        base="main",
        counted=False,
        release=True,
        merge_ready=True,
        **{"class": "release"},
    )
    seed.judge()  # the hub's merge decision holds none of them
    return {
        "agent": agent,
        "api": api,
        "uncounted": uncounted,
        "elsewhere": elsewhere,
        "elsewhere_pull": elsewhere_pull,
        "elsewhere_change": elsewhere_change,
        **ids,
    }


def test_the_summary_counts_per_repository_and_in_total(desk: Desk, seed: Seed) -> None:
    estate(desk, seed)
    body = get(desk, "/summary")
    assert [repo["repo"] for repo in body["repos"]] == ["dfxswiss/agent", "dfxswiss/invented", "dfxswiss/uncounted"]
    agent, api, uncounted = body["repos"]
    assert agent["counts"] == {
        "open": 6,
        "draft": 1,
        "conflict": 1,
        "red": 1,
        "merge_ready": 1,
        "superseded": 1,
        "release": 1,
        "open_issues": 4,
    }
    assert agent["reader"] == {"state": "ok", "reconcile_seconds": 60, "reset_at": None}
    assert agent["blocked"] is True
    assert [(item["name"], item["ci"], item["ci_counts"]) for item in agent["branches"]] == [
        ("develop", "failure", {"failure": 1}),
        ("main", "success", {}),
    ]
    assert agent["branches"][0]["read_at"] == "2026-11-21T12:00:00.123Z"
    assert agent["branches"][1]["read_at"] is None
    assert (agent["github_id"], agent["private"], agent["default_branch"]) == (7, False, "develop")
    assert api["alias"] == "api"
    assert api["reader"] == {"state": "throttled", "reconcile_seconds": None, "reset_at": "2026-11-21T12:00:00.123Z"}
    assert (api["blocked"], api["counts"]["open"], api["counts"]["open_issues"]) == (False, 1, None)
    # the uncounted open pull requests change no count of their class, only the release count
    assert uncounted["counts"] == {
        "open": 0,
        "draft": 0,
        "conflict": 0,
        "red": 0,
        "merge_ready": 0,
        "superseded": 0,
        "release": 1,
        "open_issues": None,
    }
    assert body["totals"] == {**agent["counts"], "open": 7, "release": 2}
    assert body["blocked"] == 1


def test_the_summary_says_since_when_and_why_a_branch_is_red(desk: Desk, seed: Seed) -> None:
    """ADR-4679: the stored verdict of each branch with its open causes alone, none of another organization."""
    now = seed.now
    repo = seed.repo("dfxswiss/agent", reader="ok", reconcile_seconds=60)
    develop = {"id": seed.id(), "head_sha": SHA_B, "ci": "pending", "light_state": "red", "light_since": now}
    seed.branch(repo, "develop", **develop)
    seed.branch(repo, "staging", head_sha=SHA_A, light_state="green", light_since=now)
    seed.branch(repo, "main")
    red = {"id": seed.id(), "org_id": desk.scene.org, "branch_id": develop["id"], "head_sha": SHA_B}
    ended = {**red, "id": seed.id(), "since": now - timedelta(days=1), "ended_at": now, "green_sha": SHA_A}
    seed.insert("core_branch_red", {**ended, "checks": ["old"]})
    seed.insert("core_branch_red", {**red, "since": now, "checks": ["types"]})
    cause = {"org_id": desk.scene.org, "red_id": red["id"], "entries": "[]", "entries_total": 0, "unjudged": 0}
    code = {**cause, "kind": "code", "reason": "failed_check", "pulls_unnamed": 0}
    origin = {"first_red_sha": SHA_B, "last_good_sha": SHA_A, "pulls": [7]}
    seed.insert("core_branch_red_cause", {**code, "id": seed.id(), "since": now, "ended_at": now})
    seed.insert("core_branch_red_cause", {**code, **origin, "id": seed.id(), "since": now + timedelta(seconds=1)})
    rows = {**cause, "kind": "rows", "reason": "row_expired", "last_good_sha": SHA_A, "pulls": [], "pulls_unnamed": 0}
    seed.insert("core_branch_red_cause", {**rows, "id": seed.id(), "since": now})
    other = seed.id()
    elsewhere = seed.repo("dfxswiss/elsewhere", org=other)
    seed.branch(elsewhere, "develop", org_id=other, light_state="red", light_since=now)
    (found,) = get(desk, "/summary")["repos"]
    lights = {branch["name"]: branch["light"] for branch in found["branches"]}
    at = "2026-11-21T12:00:00.123Z"
    assert (lights["main"], lights["staging"]) == (None, {"state": "green", "since": at, "red": None})
    assert (lights["develop"]["state"], lights["develop"]["since"]) == ("red", at)
    assert (lights["develop"]["red"]["since"], lights["develop"]["red"]["checks"]) == (at, ["types"])
    causes = lights["develop"]["red"]["causes"]
    assert [(one["kind"], one["first_red_sha"], one["last_good_sha"], one["pulls"]) for one in causes] == [
        ("rows", None, SHA_A, []),
        ("code", SHA_B, SHA_A, [7]),
    ]
    assert [one["pulls_total"] for one in causes] == [0, 1]


def test_the_summary_names_the_first_ten_of_each_list_of_a_red_branch(desk: Desk, seed: Seed) -> None:
    """ADR-4679, 06-web.md section 12.3c: a page that shows more than this gets ten of each list with the number of all
    of them, `evidence=all` gets every one. Red on the old state: every read had up to 200 pull requests."""
    now, many = seed.now, 12
    repo = seed.repo("dfxswiss/agent", reader="ok", reconcile_seconds=60)
    develop, red = seed.id(), seed.id()
    seed.branch(repo, "develop", id=develop, head_sha=SHA_B, light_state="red", light_since=now)
    checks = [f"check {number:02d}" for number in range(many)]
    rows = [{"list": "test-results", "entry": f"row {number:02d}"} for number in range(many)]
    pulls = list(range(1, many + 1))
    phase = {"id": red, "org_id": desk.scene.org, "branch_id": develop, "since": now, "head_sha": SHA_B}
    seed.insert("core_branch_red", {**phase, "checks": checks})
    cause = {"org_id": desk.scene.org, "red_id": red, "since": now, "unjudged": 0, "first_red_sha": SHA_B}
    listed = {"kind": "rows", "reason": "list_check_failed", "entries": json.dumps(rows), "entries_total": many}
    known = {"last_good_sha": SHA_A, "pulls": pulls, "pulls_unnamed": 0}
    seed.insert("core_branch_red_cause", {**cause, **listed, **known, "id": seed.id()})
    code = {"kind": "code", "reason": "failed_check", "entries": "[]", "entries_total": 0}
    seed.insert("core_branch_red_cause", {**cause, **code, "pulls": None, "pulls_unnamed": 0, "id": seed.id()})
    for params, most in (({}, store.SHOWN_MAX), ({"evidence": "all"}, many)):
        shown = get(desk, "/summary", 200, **params)["repos"][0]["branches"][0]["light"]["red"]
        unknown, found = shown["causes"]
        assert (shown["checks"], shown["checks_total"]) == (checks[:most], many)
        assert (found["entries"], found["entries_total"]) == (rows[:most], many)
        assert (found["pulls"], found["pulls_total"]) == (pulls[:most], many)
        assert (unknown["pulls"], unknown["pulls_total"]) == (None, None)


def test_the_summary_shows_the_repair_of_each_open_cause_and_who_owns_new_ones(desk: Desk, seed: Seed) -> None:
    """ADR-4983: the stored repair of each open cause, None before the hub decided, and the owner an admin set; none of
    another organization."""
    now, org, other = seed.now, desk.scene.org, seed.id()
    shown = {}
    for owner_org, name in ((org, "dfxswiss/agent"), (other, "dfxswiss/elsewhere")):
        repo = seed.repo(name, org=owner_org, reader="ok", reconcile_seconds=60)
        branch, red = seed.id(), seed.id()
        seed.branch(repo, "develop", id=branch, org_id=owner_org, head_sha=SHA_B, light_state="red", light_since=now)
        phase = {"id": red, "org_id": owner_org, "branch_id": branch, "since": now, "head_sha": SHA_B}
        seed.insert("core_branch_red", {**phase, "checks": ["types"]})
        cause = {"org_id": owner_org, "red_id": red, "since": now, "entries": "[]", "entries_total": 0, "unjudged": 0}
        for kind, reason in (("code", "failed_check"), ("unclear", "passed_before")):
            shown[name, kind] = seed.id()
            row = {**cause, "id": shown[name, kind], "kind": kind, "reason": reason, "pulls_unnamed": 0}
            seed.insert("core_branch_red_cause", row)
        seed.insert(
            "core_branch_repair",
            {
                "id": seed.id(),
                "org_id": owner_org,
                "repo_id": repo,
                "cause_id": shown[name, "code"],
                "state": "waiting",
                "reason": "no_owner",
                "head_sha": SHA_B,
                "since": now,
            },
        )
        owner = {"owner_id": desk.scene.admin.id, "set_by": desk.scene.admin.id, "set_at": now}
        seed.insert("core_branch_repair_owner", {"repo_id": repo, "org_id": owner_org, "wg_id": desk.scene.wg, **owner})
    (found,) = get(desk, "/summary")["repos"]
    at = "2026-11-21T12:00:00.123Z"
    assert found["repair_owner"] == {"owner_id": str(desk.scene.admin.id), "wg_id": str(desk.scene.wg), "set_at": at}
    causes = {one["kind"]: one["repair"] for one in found["branches"][0]["light"]["red"]["causes"]}
    nothing = {"task": None, "run_id": None, "pull": None, "shares": None}
    repair = {"state": "waiting", "reason": "no_owner", "since": at, "attempt": 0, "attempts": 3, **nothing}
    assert causes == {"code": repair, "unclear": None}


def test_a_repository_is_blocked_by_the_verdict_on_its_branch(desk: Desk, seed: Seed) -> None:
    """ADR-4679: one state per branch. The CI of a branch counts only while the hub has no verdict on it. Red on the old
    state: the CI alone counted, so `blocked` said the opposite of `light`."""
    for name, ci, light in (
        ("green", "failure", "green"),
        ("red", "pending", "red"),
        ("none", "failure", None),
        ("calm", "pending", None),
    ):
        since = None if light is None else seed.now
        repo = seed.repo(f"dfxswiss/{name}", reader="ok", reconcile_seconds=60)
        seed.branch(repo, "develop", head_sha=SHA_A, ci=ci, light_state=light, light_since=since)
    body = get(desk, "/summary", limit="1")
    assert (body["blocked"], body["blocked_repos"]) == (2, ["dfxswiss/red", "dfxswiss/none"])
    assert [repo["blocked"] for repo in get(desk, "/summary")["repos"]] == [False, True, True, False]


def test_the_summary_answers_blocked_as_it_is_stored(desk: Desk, seed: Seed) -> None:
    """KONZEPT E-101: the request reads the figure and works nothing out. Red on the old state: each request judged the
    branches again."""
    repo = seed.repo("dfxswiss/agent", reader="ok", reconcile_seconds=60)
    seed.branch(repo, "develop", head_sha=SHA_A, ci="failure", light_state="red", light_since=seed.now)
    for stored in (False, True):
        seed.run("UPDATE hub.core_repo SET blocked = %(stored)s WHERE id = %(repo)s", {"stored": stored, "repo": repo})
        body = get(desk, "/summary")
        assert (body["repos"][0]["blocked"], body["blocked"]) == (stored, int(stored))


def test_the_branches_and_their_verdicts_are_one_state(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    """A verdict that commits on another connection between the read of the branches and the one of the verdicts is in
    neither; the next read has it in both. Red on the old state: the CI of the old head stood beside the new verdict."""
    repo, develop = seed.repo("dfxswiss/agent", reader="ok", reconcile_seconds=60), seed.id()
    light = {"light_state": "green", "light_since": seed.now}
    seed.branch(repo, "develop", id=develop, head_sha=SHA_A, ci="success", **light)
    original = store.lights
    meanwhile: list[str] = []

    def written_between(*args: Any) -> Any:
        seed.run(
            "UPDATE hub.core_branch SET head_sha = %(head)s, ci = 'failure', light_state = 'red' WHERE id = %(id)s",
            {"head": SHA_B, "id": develop},
        )
        meanwhile.append(develop)
        return original(*args)

    def shown() -> tuple[str, str, str]:
        (branch,) = get(desk, "/summary")["repos"][0]["branches"]
        return branch["head_sha"], branch["ci"], branch["light"]["state"]

    with monkeypatch.context() as patched:
        patched.setattr(read, "lights", written_between)
        assert shown() == (SHA_A, "success", "green")
    assert meanwhile == [develop]
    assert shown() == (SHA_B, "failure", "red")


def test_the_summary_answers_a_repository_without_open_pull_requests(desk: Desk, seed: Seed) -> None:
    """A listed repository without any open pull request is answered with zero counts (`read.SUMMARY` joins the grouped
    counts to the listed repositories), and the caller's ignore rows on pull requests of an unlisted repository and of
    another organization's repository change no count and no `ignored` of the summary."""
    estate(desk, seed)
    before = get(desk, "/summary")
    empty = seed.repo("dfxswiss/empty")
    seed.pull(empty, 1, state="merged", merged_by="someone", merged_at=seed.now, closed_at=seed.now)
    unlisted = seed.repo("dfxswiss/unlisted", unlisted_at=seed.now)
    other = seed.id()
    elsewhere = seed.repo("dfxswiss/elsewhere-too", org=other)
    for repo, org in ((unlisted, desk.scene.org), (elsewhere, other)):
        pull = seed.pull(repo, 1, org_id=org)
        ignore = {"id": seed.id(), "org_id": org, "user_id": desk.scene.reader.id, "core_pull_id": pull}
        seed.insert("core_pull_ignore", {**ignore, "created_at": seed.now})
    body = get(desk, "/summary")
    names = [repo["repo"] for repo in body["repos"]]
    assert names == [*(repo["repo"] for repo in before["repos"]), "dfxswiss/empty"]
    found = body["repos"][-1]
    assert found["counts"] == {**dict.fromkeys(read.COUNTS, 0), "open_issues": None}
    assert (found["ignored"], found["blocked"], found["branches"]) == (0, False, [])
    unchanged = ("totals", "ignored", "blocked")
    assert [body[name] for name in unchanged] == [before[name] for name in unchanged]


def test_the_list_answers_every_field_and_the_task(desk: Desk, seed: Seed) -> None:
    ids = estate(desk, seed)
    scene = desk.scene
    living = seed.task(scene.wg, scene.writer.id)
    closed = seed.task(scene.wg, scene.writer.id, state="closed", session="stopped")
    # a link of role `created` wins over a newer link of another role; a title link has no role
    for task, role, source, at in (
        (living, "created", "operation", seed.now - timedelta(minutes=5)),
        (closed, "pushed", "operation", seed.now),
    ):
        seed.insert(
            "core_pull_task",
            {
                "id": seed.id(),
                "org_id": seed.org,
                "repo_id": ids["agent"],
                "number": 5,
                "task_id": task,
                "operation_id": seed.id(),
                "role": role,
                "source": source,
                "at": at,
            },
        )
    seed.insert(
        "core_pull_task",
        {
            "id": seed.id(),
            "org_id": seed.org,
            "repo_id": ids["agent"],
            "number": 4,
            "task_id": closed,
            "source": "title",
            "at": seed.now,
        },
    )
    body = get(desk)
    assert (body["more"], body["next"]) == (False, None)
    numbers = [(item["repo"], item["number"]) for item in body["pulls"]]
    # newest repository row first, then the highest number; the release, merged pull requests are not listed
    assert numbers == (
        [("dfxswiss/uncounted", n) for n in (4, 3, 2, 1)]
        + [("dfxswiss/invented", 1)]
        + [("dfxswiss/agent", n) for n in (8, 6, 5, 4, 3, 2, 1)]
    )
    agent = [item for item in body["pulls"] if item["repo"] == "dfxswiss/agent"]
    ready = next(item for item in agent if item["number"] == 5)
    assert ready == {
        "id": ids["ready"],
        "repo": "dfxswiss/agent",
        "alias": None,
        "number": 5,
        "title": "Pull 5",
        "author": "dfx-agent[bot]",
        "draft": False,
        "labels": ["ci", "hub"],
        "state": "open",
        "base": "develop",
        "head": "feature-5",
        "head_sha": SHA_A,
        "merged_by": None,
        "created_at": "2026-11-20T12:00:00.123Z",
        "updated_at": "2026-11-21T12:00:00.123Z",
        "merged_at": None,
        "closed_at": None,
        "review_decision": "APPROVED",
        "mergeable": "clean",
        "mergeable_for": {"head_sha": SHA_A, "base_sha": SHA_B},
        "mergeable_current": True,
        "mergeable_pending_since": None,
        "ci": "success",
        "ci_counts": {},
        "review1": {"count": 1, "result": "no_defect", "head_sha": SHA_A, "on_head": True},
        "review2": {"count": 0, "result": None, "head_sha": None, "on_head": False},
        "comments": 3,
        "comment": {"id": 99, "author": "someone", "at": "2026-11-21T12:00:00.123Z"},
        "class": "merge_ready",
        "counted": True,
        "merge_ready": True,
        "merge_hold": None,
        "release": False,
        "read_at": "2026-11-21T12:00:00.123Z",
        "written_by": "reconcile",
        "delivery_seq": None,
        "task": {
            "id": living,
            "number": number(desk, living),
            "state": "working",
            "last_activity_at": "2026-11-21T12:00:00.123Z",
            "living": True,
            "via": "created",
            "source": "operation",
            "role": "created",
        },
        "ignored": False,
    }
    red = next(item for item in agent if item["number"] == 4)
    assert red["task"] == {
        "id": closed,
        "number": number(desk, closed),
        "state": "closed",
        "last_activity_at": "2026-11-21T12:00:00.123Z",
        "living": False,
        "via": "title",
        "source": "title",
        "role": None,
    }
    assert red["comment"] is None
    assert red["mergeable_for"] is None
    assert next(item for item in agent if item["number"] == 1)["task"] is None


@pytest.mark.parametrize(
    ("params", "numbers"),
    [
        ({"repo": "api"}, [1]),
        ({"repo": "DFXswiss/Agent"}, [8, 6, 5, 4, 3, 2, 1]),
        ({"repo": "dfxswiss/agent", "class": "conflict"}, [3]),
        ({"repo": "dfxswiss/agent", "mergeable": "clean"}, [5]),
        ({"repo": "dfxswiss/agent", "merge_ready": "1"}, [5]),
        ({"repo": "dfxswiss/agent", "merge_ready": "0", "class": "draft"}, [2]),
        ({"repo": "dfxswiss/agent", "release": "1"}, [7]),
        # `class=release` lists the release pull requests without `release=1`; `release=0` leaves them out
        ({"repo": "dfxswiss/agent", "class": "release"}, [7]),
        ({"repo": "dfxswiss/agent", "class": "release", "release": "0"}, []),
        ({"repo": "dfxswiss/agent", "class": "release", "release": "1"}, [7]),
        ({"repo": "dfxswiss/agent", "release": "0", "author": "dfx-agent[bot]"}, [5]),
        ({"repo": "dfxswiss/agent", "state": "merged"}, [9]),
        ({"author": "other"}, [1]),
        ({"repo": "dfxswiss/gone"}, []),
    ],
)
def test_the_list_filters(desk: Desk, seed: Seed, params: dict[str, str], numbers: list[int]) -> None:
    estate(desk, seed)
    assert [item["number"] for item in get(desk, "", 200, **params)["pulls"]] == numbers


def link(seed: Seed, repo: str, pull: int, task: str, *, role: str, minutes: int) -> None:
    """A task link of `source` `operation` of `pull`, `minutes` after the seed's time."""
    seed.insert(
        "core_pull_task",
        {
            "id": seed.id(),
            "org_id": seed.org,
            "repo_id": repo,
            "number": pull,
            "task_id": task,
            "operation_id": seed.id(),
            "role": role,
            "source": "operation",
            "at": seed.now + timedelta(minutes=minutes),
        },
    )


def test_the_routes_answer_the_open_worker_before_the_closed_creator(desk: Desk, seed: Seed) -> None:
    """ADR-1137 section 6: a closed creator yields to the newest open task with a working row, and a newer `read` row
    of another open task wins nothing - in the list, its `task=none` filter and one pull request (fails when the read
    routes pick the task by their own order instead of `agent_hub.pulls.tasks.responsible`'s rule)."""
    ids = estate(desk, seed)
    scene = desk.scene
    creator = seed.task(scene.wg, scene.writer.id, state="closed", session="stopped")
    worker = seed.task(scene.wg, scene.writer.id)
    reader = seed.task(scene.wg, scene.writer.id)
    link(seed, ids["agent"], 3, creator, role="created", minutes=1)
    link(seed, ids["agent"], 3, worker, role="pushed", minutes=2)
    link(seed, ids["agent"], 3, reader, role="read", minutes=3)
    expected = {
        "id": worker,
        "number": number(desk, worker),
        "state": "working",
        "last_activity_at": "2026-11-21T12:00:00.123Z",
        "living": True,
        "via": "working",
        "source": "operation",
        "role": "pushed",
    }
    assert get(desk, "/dfxswiss/agent/3")["task"] == expected
    assert next(item for item in get(desk)["pulls"] if item["id"] == ids["conflict"])["task"] == expected
    # once the worker is closed too, the closed creator answers (`created_closed`), never the reader
    seed.run("UPDATE hub.task SET state = 'closed', closed_at = state_at WHERE id = %(id)s", {"id": worker})
    task = get(desk, "/dfxswiss/agent/3")["task"]
    assert (task["id"], task["via"], task["role"], task["living"]) == (creator, "created_closed", "created", False)
    assert ids["conflict"] not in {item["id"] for item in get(desk, task="none")["pulls"]}


def test_a_newer_read_row_never_makes_a_task_responsible(desk: Desk, seed: Seed) -> None:
    """A `read` (or `commented`) row is newer than the working row of another open task: the worker stays
    responsible; a pull request with only such rows has no task and passes `task=none` (fails when the read routes
    take the newest row of any role)."""
    ids = estate(desk, seed)
    scene = desk.scene
    worker = seed.task(scene.wg, scene.writer.id)
    reader = seed.task(scene.wg, scene.writer.id)
    link(seed, ids["agent"], 6, worker, role="pushed", minutes=1)
    link(seed, ids["agent"], 6, reader, role="read", minutes=2)
    link(seed, ids["agent"], 2, reader, role="read", minutes=1)
    link(seed, ids["agent"], 2, reader, role="commented", minutes=2)
    one = get(desk, "/dfxswiss/agent/6")["task"]
    assert (one["id"], one["role"]) == (worker, "pushed")
    assert one["via"] == "working"
    listed = {item["number"]: item["task"] for item in get(desk, repo="dfxswiss/agent")["pulls"]}
    assert listed[6] == one
    assert listed[2] is None
    assert get(desk, "/dfxswiss/agent/2")["task"] is None
    assert 2 in {item["number"] for item in get(desk, repo="dfxswiss/agent", task="none")["pulls"]}
    assert 6 not in {item["number"] for item in get(desk, repo="dfxswiss/agent", task="none")["pulls"]}


def test_a_title_names_the_task_before_the_reader_wrote_its_row(desk: Desk, seed: Seed) -> None:
    """The stored title's prefix names the one task it matches also without a `title` row (`via` `title`, no role);
    a prefix two tasks share names none."""
    ids = estate(desk, seed)
    scene = desk.scene
    task = seed.task(scene.wg, scene.writer.id)
    seed.pull(ids["api"], 2, title=f"{task[:8]} - A change")
    body = get(desk, "/dfxswiss/invented/2")["task"]
    assert (body["id"], body["via"], body["source"], body["role"]) == (task, "title", "title", None)
    seed.pull(ids["api"], 3, title="Pull 3 - no prefix")
    assert get(desk, "/dfxswiss/invented/3")["task"] is None


def test_a_task_lives_by_its_main_session_not_by_a_subagent(desk: Desk, seed: Seed) -> None:
    """Fails when `living` reads the newest session of any depth (`agent_hub.pulls.read.PULL_COLUMNS`)."""
    ids = estate(desk, seed)
    scene = desk.scene
    task = seed.task(scene.wg, scene.writer.id, state="working", session="stopped")
    seed.child(task, scene.wg, scene.writer.id, "working")
    seed.insert(
        "core_pull_task",
        {
            "id": seed.id(),
            "org_id": seed.org,
            "repo_id": ids["api"],
            "number": 1,
            "task_id": task,
            "source": "title",
            "at": seed.now,
        },
    )
    [item] = get(desk, repo="api")["pulls"]
    assert (item["task"]["id"], item["task"]["state"], item["task"]["living"]) == (task, "working", False)


def test_the_list_without_a_task(desk: Desk, seed: Seed) -> None:
    ids = estate(desk, seed)
    task = seed.task(desk.scene.wg, desk.scene.writer.id)
    seed.insert(
        "core_pull_task",
        {
            "id": seed.id(),
            "org_id": seed.org,
            "repo_id": ids["api"],
            "number": 1,
            "task_id": task,
            "source": "title",
            "at": seed.now,
        },
    )
    assert [item["number"] for item in get(desk, repo="api", task="none")["pulls"]] == []
    assert len(get(desk, repo="dfxswiss/agent", task="none")["pulls"]) == 7


def test_task_none_lists_exactly_the_pull_requests_the_rule_names_no_task_for(desk: Desk, seed: Seed) -> None:
    """`task=none` (`agent_hub.pulls.tasks.none_where`) decides without the rule over `hub.core_pull.claimed`, which the
    database keeps (migration 20261214231556_core_pull_claimed): it answers exactly the pull requests whose `task` is
    null, for every rule, for a link written before its pull request and for a worker closed and opened again; a
    claim keeps no history version (fails when `task=none` or the claim disagrees with the rule)."""
    scene = desk.scene
    repo = seed.repo("dfxswiss/claims")
    opened, worker, gone = (seed.task(scene.wg, scene.writer.id) for _ in range(3))
    closed = seed.task(scene.wg, scene.writer.id, state="closed", session="stopped")
    # 9: the link comes before the reader writes the pull request
    link(seed, repo, 9, opened, role="created", minutes=1)
    for pull in range(1, 13):
        seed.pull(repo, pull, title=f"{opened[:8]} - every seeded task shares this prefix" if pull == 11 else "Pull")
    link(seed, repo, 1, opened, role="created", minutes=1)  # created
    link(seed, repo, 2, closed, role="created", minutes=1)  # created_closed
    link(seed, repo, 3, worker, role="pushed", minutes=1)  # working
    link(seed, repo, 4, closed, role="pushed", minutes=1)  # a working row of a closed task only: none
    link(seed, repo, 5, worker, role="read", minutes=1)  # never a `read` or `commented` row: none
    link(seed, repo, 5, worker, role="commented", minutes=2)
    seed.insert(
        "core_pull_task",
        {
            "id": seed.id(),
            "org_id": seed.org,
            "repo_id": repo,
            "number": 6,
            "task_id": worker,
            "source": "title",
            "at": seed.now,
        },
    )  # title
    link(seed, repo, 7, seed.id(), role="created", minutes=1)  # a task the hub does not know: none
    # 8: no link, a title without a prefix: none; 11: a prefix of several tasks: none
    link(seed, repo, 10, worker, role="created", minutes=1)  # the creator alone, also once a later row is a read
    link(seed, repo, 10, opened, role="read", minutes=2)
    link(seed, repo, 12, gone, role="pushed", minutes=1)  # a worker that closes later: none
    seed.run("UPDATE hub.task SET state = 'closed', closed_at = state_at WHERE id = %(id)s", {"id": gone})

    def without_task() -> tuple[set[int], set[int], list[int]]:
        listed = {item["number"]: item["task"] for item in get(desk, repo="dfxswiss/claims")["pulls"]}
        none = {item["number"] for item in get(desk, repo="dfxswiss/claims", task="none")["pulls"]}
        claimed = desk.fleet.rows("SELECT number FROM hub.core_pull WHERE repo_id = %s AND claimed ORDER BY 1", repo)
        return {pull for pull, task in listed.items() if task is None}, none, [int(row[0]) for row in claimed]

    assert without_task() == ({4, 5, 7, 8, 11, 12}, {4, 5, 7, 8, 11, 12}, [1, 2, 3, 6, 9, 10])
    # the worker of 12 is opened again: 12 is claimed and has its task again
    seed.run("UPDATE hub.task SET state = 'working', closed_at = NULL WHERE id = %(id)s", {"id": gone})
    assert without_task() == ({4, 5, 7, 8, 11}, {4, 5, 7, 8, 11}, [1, 2, 3, 6, 9, 10, 12])
    assert desk.fleet.rows(
        "SELECT count(*) FROM hub.row_history WHERE table_name = 'core_pull' AND old_values ? 'claimed'"
    ) == [(0,)]


def test_the_claim_triggers_name_the_working_roles(desk: Desk) -> None:
    """`hub.core_pull.claimed` follows the rule only while the database's role lists are those of
    `agent_hub.contexts.watch.WORKING_ROLES` (`created` separately where it counts without an open task) - fails when
    the roles change without a new migration."""
    sources = [
        str(row[0])
        for row in desk.fleet.rows(
            "SELECT prosrc FROM pg_proc"
            " WHERE proname IN ('core_pull_claimed_now', 'core_pull_claimed', 'core_pull_responsible_now')"
            " UNION ALL SELECT pg_get_triggerdef(oid) FROM pg_trigger WHERE tgname = 'core_pull_task_claims'"
        )
    ]
    lists = [
        tuple(re.findall(r"'([a-z_]+)'", found))
        for source in sources
        for found in re.findall(r"role (?:IN \(|= ANY \(ARRAY\[)([^)\]]*)", source)
    ]
    # without `created` (it claims without an open task): `core_pull_claimed_now` and the claims of the trigger's close
    # branch; with it (`20261222190503_core_pull_responsible_task`: the rule `created` depends on the task's state too):
    # the rule `working` of `core_pull_responsible_now` and of the close branch, the link branch (the task's lock), the
    # close branch's question, locks and selection of the pull requests, and the trigger's condition
    assert sorted(lists) == sorted([WORKING_ROLES[1:]] * 2 + [WORKING_ROLES] * 7), lists
    assert WORKING_ROLES[0] == "created"


def test_the_list_pages_after_its_last_pull_request(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    ids = estate(desk, seed)
    monkeypatch.setattr(read, "PULLS_MAX", 3)
    pages = [get(desk)]
    assert (len(pages[0]["pulls"]), pages[0]["more"], pages[0]["next"]) == (3, True, pages[0]["pulls"][-1]["id"])
    while pages[-1]["next"] is not None:
        pages.append(get(desk, after=pages[-1]["next"]))
    assert [(len(page["pulls"]), page["more"]) for page in pages] == [(3, True)] * 3 + [(3, False)]
    seen = [item["number"] for page in pages for item in page["pulls"]]
    assert seen == [4, 3, 2, 1, 1, 8, 6, 5, 4, 3, 2, 1]

    # an `after` that names no pull request of the organization is refused with its pointer, also one of another
    for unknown in (seed.id(), ids["elsewhere_pull"]):
        assert get(desk, "", 400, after=unknown)["detail"] == {"pointers": ["/after"]}


@pytest.mark.parametrize("params", [{}, {"release": "1"}, {"state": "merged"}, {"class": "release"}])
def test_the_list_leaves_out_an_unlisted_repository(desk: Desk, seed: Seed, params: dict[str, str]) -> None:
    """Fails when the list leaves out its condition on unlisted repositories (`agent_hub.pulls.read.pulls`)."""
    estate(desk, seed)
    listed = get(desk, "", 200, **params)["pulls"]
    assert listed, params  # the listed repositories answer, so an empty page proves nothing
    assert "dfxswiss/gone" not in {item["repo"] for item in listed}


def test_one_pull_request_is_that_of_the_listed_row_never_the_stale_one(desk: Desk, seed: Seed) -> None:
    """The unlisted row alone answers 404; once the repository is listed again on a new row, its pull request
    answers - never the stale one of the unlisted row (`agent_hub.pulls.read.pull`)."""
    estate(desk, seed)
    get(desk, "/dfxswiss/gone/1", status=404)
    again = seed.repo("dfxswiss/gone")
    fresh = seed.pull(again, 1, title="Listed 1")
    body = get(desk, "/dfxswiss/gone/1")
    assert (body["id"], body["title"]) == (fresh, "Listed 1")
    listed = get(desk, repo="dfxswiss/gone")["pulls"]
    assert [(item["id"], item["title"]) for item in listed] == [(fresh, "Listed 1")]
    for path in ("/dfxswiss/gone/2", "/dfxswiss/gone/3"):
        get(desk, path, status=404)


def test_a_member_reads_no_row_of_another_organization(desk: Desk, seed: Seed) -> None:
    """The list, the feed and one pull request each fail here when its read leaves out the organization's filter
    (`agent_hub.pulls.read`), in this order."""
    ids = estate(desk, seed)
    listed = get(desk, release="0")["pulls"] + get(desk, release="1")["pulls"] + get(desk, state="merged")["pulls"]
    assert ids["elsewhere_pull"] not in {item["id"] for item in listed}
    assert "dfxswiss/elsewhere" not in {item["repo"] for item in listed}
    assert [item["id"] for item in get(desk, author="other")["pulls"]] == [ids["api_pull"]]
    assert ids["elsewhere_change"] not in {item["id"] for item in get(desk, "/changes")["changes"]}
    get(desk, "/dfxswiss/elsewhere/1", status=404)


def test_a_member_of_another_organization_reads_none_of_these(desk: Desk, seed: Seed) -> None:
    """A member of another organization reads that organization's empty rows, never this organization's; each read
    fails here when it leaves out the organization's filter."""
    estate(desk, seed)
    stranger = desk.scene.stranger
    other = desk.world.public_org(stranger)
    for path, key in (("", "pulls"), ("/changes", "changes")):
        response = stranger.browser.get(f"/v1/orgs/{other.id}/pulls{path}")
        assert response.status_code == 200, response.text
        assert response.json()[key] == []
    assert stranger.browser.get(f"/v1/orgs/{other.id}/pulls/dfxswiss/agent/5").status_code == 404


@pytest.mark.parametrize(
    ("facts", "head", "shown"),
    [
        ({"migrations_shown": "passed"}, SHA_A, "passed"),
        ({"migrations_shown": "failed"}, SHA_A, "failed"),
        ({"migrations_shown": "pending"}, SHA_A, "pending"),
        ({"migrations": "missing", "migration_files": False}, SHA_A, None),
        ({"migrations": "success", "migration_files": True}, SHA_A, None),
        ({"migrations_shown": "passed"}, SHA_B, None),
        (None, None, None),
    ],
    ids=[
        "fits", "does not fit", "no result yet", "not judged", "facts from before the field", "facts of another head",
        "no facts",
    ],
)  # fmt: skip
def test_the_migrations_of_the_head_are_the_hub_s_judgement_whoever_posted_a_check_of_that_name(
    desk: Desk, seed: Seed, facts: Json | None, head: str | None, shown: str | None
) -> None:
    """ADR-4550, addendum: the page trusted every newer green check of the name `agent/migrations`. The rows of the
    head's checks name nobody who posted them, so here a green check run and a green status of that name stand beside
    each judgement and change none. The read passes on the one field the build stored (KONZEPT E-101): facts from before
    it are not judged, never passed."""
    ids = estate(desk, seed)
    for number, kind in enumerate(("check_run", "status")):
        entry = {"id": seed.id(), "org_id": seed.org, "repo_id": ids["agent"], "head_sha": SHA_A, "kind": kind}
        result = {"status": "completed", "conclusion": "success", "github_id": 70 + number, "read_at": seed.now}
        seed.insert("core_check", {**entry, "name": "agent/migrations", **result})
    if facts is not None:
        kept = {"facts": json.dumps(facts), "checks_read": True, "built_at": seed.now, "source_read_at": seed.now}
        key = {"repo_id": ids["agent"], "number": 5, "org_id": seed.org, "head_sha": head, "base_ref": "develop"}
        seed.insert("core_pull_facts", {**key, **kept})
    body = get(desk, "/dfxswiss/agent/5")
    assert body["migrations"] == shown
    assert [item["conclusion"] for item in body["checks"]] == ["success", "success"]
    assert get(desk, "/dfxswiss/agent/4")["migrations"] is None


def test_one_pull_request_with_its_checks_and_review_comments(desk: Desk, seed: Seed) -> None:
    ids = estate(desk, seed)
    now = seed.now
    for kind, name, workflow, at in (
        ("status", "deploy", "", None),
        ("check_run", "lint", "platform-static", now),
    ):
        seed.insert(
            "core_check",
            {
                "id": seed.id(),
                "org_id": seed.org,
                "repo_id": ids["agent"],
                "head_sha": SHA_A,
                "kind": kind,
                "workflow": workflow,
                "name": name,
                "status": "completed",
                "conclusion": "success",
                "github_id": 11,
                "started_at": at,
                "completed_at": at,
                "updated_at": at,
                "heavy": True,  # a row from before ADR-4554; the answer says false for every check
                "read_at": now,
            },
        )
    seed.insert(
        "core_check",
        {
            "id": seed.id(),
            "org_id": seed.org,
            "repo_id": ids["agent"],
            "head_sha": SHA_B,
            "kind": "status",
            "name": "other head",
            "status": "pending",
            "github_id": 12,
            "read_at": now,
        },
    )
    seed.insert(
        "core_review",
        {
            "id": seed.id(),
            "org_id": seed.org,
            "repo_id": ids["agent"],
            "number": 5,
            "comment_id": 21,
            "run": 1,
            "head_sha": SHA_A,
            "result": "defects",
            "defects": 2,
            "author": "someone",
            "at": now,
            "read_at": now,
        },
    )
    # review comments of another pull request of the repository and of the same number in another repository: none
    # of them belongs to pull request 5 of the agent repository
    for repo, number, comment in ((ids["agent"], 1, 22), (ids["api"], 5, 23)):
        seed.insert(
            "core_review",
            {
                "id": seed.id(),
                "org_id": seed.org,
                "repo_id": repo,
                "number": number,
                "comment_id": comment,
                "run": 2,
                "result": "no_defect",
                "defects": 0,
                "author": "someone",
                "at": now,
                "read_at": now,
            },
        )
    body = get(desk, "/DFXswiss/Agent/5")
    assert body["id"] == ids["ready"]
    assert body["checks"] == [
        {
            "kind": "check_run",
            "name": "lint",
            "workflow": "platform-static",
            "status": "completed",
            "conclusion": "success",
            "github_id": 11,
            "started_at": "2026-11-21T12:00:00.123Z",
            "completed_at": "2026-11-21T12:00:00.123Z",
            "updated_at": "2026-11-21T12:00:00.123Z",
            "heavy": False,
            "read_at": "2026-11-21T12:00:00.123Z",
        },
        {
            "kind": "status",
            "name": "deploy",
            "workflow": "",
            "status": "completed",
            "conclusion": "success",
            "github_id": 11,
            "started_at": None,
            "completed_at": None,
            "updated_at": None,
            "heavy": False,
            "read_at": "2026-11-21T12:00:00.123Z",
        },
    ]
    assert body["reviews"] == [
        {
            "comment_id": 21,
            "run": 1,
            "head_sha": SHA_A,
            "result": "defects",
            "defects": 2,
            "author": "someone",
            "at": "2026-11-21T12:00:00.123Z",
            "read_at": "2026-11-21T12:00:00.123Z",
        }
    ]
    assert [review["comment_id"] for review in get(desk, "/dfxswiss/agent/1")["reviews"]] == [22]
    # the checks belong to the head: pull request 1 has the same head, the other repository's has none
    assert len(get(desk, "/dfxswiss/agent/1")["checks"]) == 2
    assert get(desk, "/dfxswiss/invented/1")["checks"] == []
    for path in ("/dfxswiss/agent/77", "/dfxswiss/gone/1", "/dfxswiss/elsewhere/1"):
        get(desk, path, status=404)
    for path in (
        "/-bad/agent/1",
        "/dfxswiss/a b/1",
        "/dfxswiss/agent/0",
        "/dfxswiss/agent/x",
        "/dfxswiss/agent/2147483648",
    ):
        get(desk, path, status=404)


def test_the_change_feed_pages_by_time_and_change(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    ids = estate(desk, seed)
    now = seed.now
    changes = []
    for index, (kind, cause, seq) in enumerate(
        (("opened", "reconcile", None), ("ci", "delivery", 7), ("class", "read", None))
    ):
        change = seed.id()
        changes.append(change)
        seed.insert(
            "core_pull_change",
            {
                "id": change,
                "org_id": seed.org,
                "repo_id": ids["agent"],
                "number": 5,
                "at": now + timedelta(seconds=index),
                "kind": kind,
                "from_value": None if index == 0 else "a",
                "to_value": "b",
                "cause": cause,
                "delivery_seq": seq,
            },
        )
    body = get(desk, "/changes")
    assert [item["id"] for item in body["changes"]] == changes
    assert body["changes"][1] == {
        "id": changes[1],
        "repo": "dfxswiss/agent",
        "alias": None,
        "number": 5,
        "at": "2026-11-21T12:00:01.123Z",
        "kind": "ci",
        "from": "a",
        "to": "b",
        "cause": "delivery",
        "delivery_seq": 7,
    }
    assert [item["id"] for item in get(desk, "/changes", since="2026-11-21T12:00:00.500Z")["changes"]] == changes[1:]
    monkeypatch.setattr(read, "CHANGES_MAX", 2)
    first = get(desk, "/changes")
    assert (first["more"], first["next"]) == (True, changes[1])
    last = get(desk, "/changes", after=first["next"])
    assert ([item["id"] for item in last["changes"]], last["more"], last["next"]) == ([changes[2]], False, None)
    get(desk, "/changes", status=400, since="2026-11-21T12:00:00.500Z", after=changes[0])
    # an `after` that names no change of the organization is refused with its pointer, also one of another
    for unknown in (seed.id(), ids["elsewhere_change"]):
        assert get(desk, "/changes", 400, after=unknown)["detail"] == {"pointers": ["/after"]}


def test_the_change_feed_keeps_the_changes_of_an_unlisted_repository(desk: Desk, seed: Seed) -> None:
    estate(desk, seed)
    gone = desk.fleet.rows("SELECT id FROM hub.core_repo WHERE full_name = 'dfxswiss/gone'")[0][0]
    change = seed.id()
    seed.insert(
        "core_pull_change",
        {
            "id": change,
            "org_id": seed.org,
            "repo_id": gone,
            "number": 2,
            "at": seed.now,
            "kind": "closed",
            "to_value": "closed",
            "cause": "reconcile",
        },
    )
    assert [(item["id"], item["repo"]) for item in get(desk, "/changes")["changes"]] == [(change, "dfxswiss/gone")]


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("", {"class": "ready"}),
        ("", {"state": "draft"}),
        ("", {"mergeable": "unknown"}),
        ("", {"merge_ready": "yes"}),
        ("", {"release": "2"}),
        ("", {"task": "some"}),
        ("", {"author": "-x"}),
        ("", {"repo": "no repo"}),
        ("", {"after": "not-an-id"}),
        ("", {"unknown": "1"}),
        ("", {"repo": "dfxswiss/agent", "counted_as": "merge_ready"}),
        ("", {"counted_as": "open"}),  # a count is one of a repository
        ("", {"repo": "dfxswiss/agent", "counted_as": "open", "state": "open"}),
        ("", {"repo": "dfxswiss/agent", "counted_as": "open", "release": "0"}),
        ("", {"repo": "dfxswiss/agent", "counted_as": "open", "ignored": "0"}),
        ("/changes", {"since": "yesterday"}),
        ("/changes", {"after": "x"}),
        ("/summary", {"repos": "api"}),
    ],
)
def test_a_malformed_query_is_refused(desk: Desk, path: str, params: dict[str, str]) -> None:
    get(desk, path, status=400, **params)


def test_a_stranger_reads_nothing_and_a_member_of_another_org_reads_its_empty_rows(desk: Desk, seed: Seed) -> None:
    estate(desk, seed)
    for path in ("/summary", "", "/changes", "/dfxswiss/agent/5"):
        response = desk.scene.stranger.browser.get(base(desk) + path)
        assert response.status_code == 404, (path, response.text)
    other = desk.world.public_org(desk.scene.stranger)
    empty = desk.scene.stranger.browser.get(f"/v1/orgs/{other.id}/pulls/summary")
    assert empty.status_code == 200, empty.text
    assert empty.json() == {
        "repos": [],
        "totals": dict.fromkeys(empty.json()["totals"], 0),
        "blocked": 0,
        "ignored": 0,
    }


def test_every_read_is_audited_and_timed(desk: Desk, seed: Seed) -> None:
    estate(desk, seed)
    before = {route: _count(route) for route in metrics.ROUTES}
    get(desk, "/summary")
    get(desk)
    get(desk, "/changes")
    get(desk, "/dfxswiss/agent/5")
    get(desk, "/dfxswiss/agent/77", status=404)
    get(desk, "/ignores")
    get(desk, "/open-counts")
    setting = desk.scene.admin.browser.put(
        f"/v1/orgs/{desk.scene.org}/pull-overview", json={"repos": ["DFXswiss/agent"]}
    )
    assert setting.status_code == 200, setting.text
    get(desk, "/open-list", repo="dfxswiss/agent")
    get(desk, "/open-history")
    get(desk, "/open-all")
    get(desk, "/states")
    overview = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pull-overview")
    assert overview.status_code == 200, overview.text
    assert {route: _count(route) - before[route] for route in metrics.ROUTES} == {
        "summary": 1,
        "pulls": 1,
        "changes": 1,
        "pull": 2,
        "ignores": 1,
        "open_counts": 1,
        "open_list": 1,
        "overview": 1,
        "open_history": 1,
        "open_all": 1,
        "states": 1,
        # the reads of the pull request records (`agent_hub.records.routes`), timed as well, are not made here
        "records": 0,
        "findings": 0,
        "repairs": 0,
        "notes": 0,
        "github": 0,
        "github_entries": 0,
    }
    found = desk.fleet.rows("SELECT action FROM hub.audit WHERE action LIKE %s", "read.org.pull%")
    actions = {row[0] for row in found}
    assert actions == {
        "read.org.pulls_summary",
        "read.org.pulls",
        "read.org.pull_changes",
        "read.org.pull",
        "read.org.pull_ignores",
        "read.org.pull_open_counts",
        "read.org.pull_open_list",
        "read.org.pull_open_all",
        "read.org.pull_open_history",
        "read.org.pull_overview",
        "read.org.pull_states",
    }


def _count(route: str) -> int:
    line = next(
        line for line in metrics.READ_SECONDS.lines() if line.startswith(f'{metrics.NAME}_count{{route="{route}"}}')
    )
    return int(line.rsplit(" ", 1)[1])
