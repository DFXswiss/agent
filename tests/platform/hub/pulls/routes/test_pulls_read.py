"""U-HUB-pulls-read (ADR-1137 section 7): the four reads of the core pull requests for a member of the organization -
the summary with its counts, totals, branches and reader states, the filtered and paged list with every field and the
task, one pull request with its checks and review comments, the change feed - each answer within its contract, read
audited, a stranger refused, a malformed value refused, and each read's time in the histogram."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.contexts.watch import WORKING_ROLES
from agent_hub.pulls import metrics, read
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


def test_the_summary_chooses_and_orders_the_repositories_of_a_page(desk: Desk, seed: Seed) -> None:
    """A page that shows the first repositories only (`read.View`): the search, the filter, the order and the limit
    choose the rows, `repos_total` counts them before the limit, and every figure stays that of all repositories."""
    estate(desk, seed)
    whole = get(desk, "/summary")
    figures = ("totals", "blocked", "blocked_names", "reader", "ignored")

    def rows(**params: str) -> tuple[list[str], int]:
        body = get(desk, "/summary", **params)
        assert [body[name] for name in figures] == [whole[name] for name in figures], params
        return [repo["repo"] for repo in body["repos"]], body["repos_total"]

    agent, invented, uncounted = "dfxswiss/agent", "dfxswiss/invented", "dfxswiss/uncounted"
    assert whole["repos_total"] == 3
    assert whole["blocked_names"] == [agent]
    assert whole["reader"] == {"state": "throttled", "reconcile_seconds": None, "reset_at": "2026-11-21T12:00:00.123Z"}
    assert rows(limit="2") == ([agent, invented], 3)
    assert rows(q="INVENT") == ([invented], 1)
    assert rows(q="no such") == ([], 0)
    assert rows(show="blocked") == ([agent], 1)
    assert rows(show="superseded") == ([agent], 1)
    assert rows(sort="repo", desc="1") == ([uncounted, invented, agent], 3)
    assert rows(sort="open") == ([uncounted, invented, agent], 3)
    assert rows(sort="open", desc="1", limit="1") == ([agent], 3)
    # equal counts keep the listed order, and a repository without the count stands last in both directions
    assert rows(sort="draft", desc="1") == ([agent, invented, uncounted], 3)
    for desc in ("0", "1"):
        assert rows(sort="open_issues", desc=desc) == ([agent, invented, uncounted], 3)


def test_the_summary_names_ten_blocked_repositories(desk: Desk, seed: Seed) -> None:
    for index in range(12):
        repo = seed.repo(f"dfxswiss/r{index:02}")
        seed.branch(repo, "staging", ci="failure")
    body = get(desk, "/summary", limit="1")
    assert body["blocked"] == 12
    assert len(body["blocked_names"]) == read.NAMES_MAX
    assert (len(body["repos"]), body["repos_total"], body["reader"]) == (1, 12, None)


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


def test_a_page_of_a_limit_names_the_authors_of_the_whole_list(desk: Desk, seed: Seed) -> None:
    """`limit` cuts the page and never the authors to filter by; they are named on the first page only, by the filters
    beside the author, and a request without `limit` answers as before."""
    estate(desk, seed)
    assert "authors" not in get(desk)
    first = get(desk, repo="dfxswiss/agent", limit="2")
    assert ([item["number"] for item in first["pulls"]], first["more"]) == ([8, 6], True)
    assert "dfx-agent[bot]" in first["authors"]
    assert first["authors"] == sorted(first["authors"], key=str.lower)
    assert len(first["authors"]) == len({item["author"] for item in get(desk, repo="dfxswiss/agent")["pulls"]})
    second = get(desk, repo="dfxswiss/agent", limit="2", after=first["next"])
    assert [item["number"] for item in second["pulls"]] == [5, 4]
    assert "authors" not in second
    # another author stays to choose from while one is chosen; the other filters narrow them
    chosen = get(desk, repo="dfxswiss/agent", author="dfx-agent[bot]", limit="50")
    assert [item["number"] for item in chosen["pulls"]] == [5]
    assert chosen["authors"] == first["authors"]
    assert get(desk, repo="api", limit="50")["authors"] == ["other"]
    assert get(desk, repo="dfxswiss/agent", task="none", limit="1")["authors"]
    assert "authors" not in get(desk, repo="dfxswiss/agent", state="merged", limit="1")
    assert "authors" not in get(desk, limit="1")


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
        ("/changes", {"since": "yesterday"}),
        ("/changes", {"after": "x"}),
        ("/summary", {"repo": "api"}),
        ("", {"limit": "0"}),
        ("", {"limit": "1001"}),
        ("/summary", {"limit": "51"}),
        ("/summary", {"limit": "ten"}),
        ("/summary", {"show": "red"}),
        ("/summary", {"sort": "release"}),
        ("/summary", {"desc": "yes"}),
        ("/summary", {"q": ""}),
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
        # the reads of the pull request records (`agent_hub.records.routes`), timed as well, are not made here
        "records": 0,
        "findings": 0,
        "repairs": 0,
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
    }


def _count(route: str) -> int:
    line = next(
        line for line in metrics.READ_SECONDS.lines() if line.startswith(f'{metrics.NAME}_count{{route="{route}"}}')
    )
    return int(line.rsplit(" ", 1)[1])
