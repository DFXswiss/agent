"""The overview page of a GitHub owner (ADR-2895, `agent_hub.pulls.owner`): who may read it, what each figure counts,
what holds a release, how absent and old data is named, and the lists behind the figures. No repository here is real."""

from __future__ import annotations

import importlib
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.http import maximum
from agent_hub.pulls import lists, metrics, owner, read
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import SHA_A, SHA_B, Seed
from tests.platform.hub.pulls.routes.test_pulls_read import _count

Json = dict[str, Any]
HOUR, DAY = timedelta(hours=1), timedelta(days=1)
REFUSED = lists.mark(SHA_B)
SCRIPTS = Path(__file__).resolve().parents[5] / "scripts"


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def get(desk: Desk, path: str = "", status: int = 200, name: str = "Invented", who: Any = None, **params: str) -> Json:
    reader = desk.scene.reader if who is None else who
    extensions = NOT_CONTRACT if status == 400 else {}
    address = f"/v1/orgs/{desk.scene.org}/github/{name}{path}"
    response = reader.browser.get(address, params=params, extensions=extensions)
    assert response.status_code == status, response.text
    return dict(response.json())


def pulls(desk: Desk, **params: str) -> list[Json]:
    response = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls", params=params)
    assert response.status_code == 200, response.text
    return list(response.json()["pulls"])


def repo(
    seed: Seed, name: str = "invented/one", branches: tuple[str, ...] = ("develop", "staging"), **values: Any
) -> str:
    """A listed repository the reader has read a moment ago."""
    facts = {"private": False, "read_at": seed.now, "reconciled_at": seed.now, **values}
    made = seed.repo(name, **facts)
    for branch in branches:
        seed.branch(made, branch, head_sha=SHA_A, ci="success", read_at=seed.now)
    return made


def held(seed: Seed, repo_id: str, name: str = lists.TESTS, branch: str = "develop", **values: Any) -> None:
    """The file of a list, taken over as GitHub names it."""
    row = {
        "repo_id": repo_id,
        "org_id": seed.org,
        "branch": branch,
        "list": name,
        "path": f"docs/{name}.csv",
        "seen_sha": SHA_A,
        "seen_at": seed.now,
        "blob_sha": lists.mark(SHA_A),
        "written_at": seed.now,
        **values,
    }
    seed.insert("core_list", row)


def entry(seed: Seed, repo_id: str, name: str, kind: str = lists.TESTS, branch: str = "develop", **values: Any) -> None:
    """A row of a list: a passed run of an hour ago, or a response time of 5 ms; its file is there unless `held` wrote
    one."""
    seed.run(
        "INSERT INTO hub.core_list (repo_id, org_id, branch, list, path, seen_sha, seen_at, blob_sha, written_at)"
        " VALUES (%(repo)s, %(org)s, %(branch)s, %(list)s, 'docs/list.csv', %(sha)s, %(now)s, %(mark)s, %(now)s)"
        " ON CONFLICT DO NOTHING",
        {
            "repo": repo_id,
            "org": seed.org,
            "branch": branch,
            "list": kind,
            "sha": SHA_A,
            "mark": lists.mark(SHA_A),
            "now": seed.now,
        },
    )
    row = {
        "repo_id": repo_id,
        "org_id": seed.org,
        "branch": branch,
        "list": kind,
        "entry": name,
        "state": "run",
        "at": seed.now - HOUR,
        "duration": 5.0,
        "cores": 1 if kind == lists.TESTS else None,
        "result": "pass" if kind == lists.TESTS else None,
        **values,
    }
    seed.insert("core_list_row", row)


NEVER: Json = {"state": "never", "at": None, "duration": None, "cores": None, "result": None}


def counts(**values: int) -> dict[str, int]:
    return {**dict.fromkeys(("total", *owner.FILTERS), 0), **values}


# --- who may read ---------------------------------------------------------------------------------------------------


def test_the_owner_answers_in_any_case_and_an_unknown_one_not_at_all(desk: Desk, seed: Seed) -> None:
    repo(seed)
    assert get(desk, name="INVENTED")["owner"] == "invented"
    for path in ("", "/entries"):
        unknown = get(desk, path, status=404, name="nobody")
        assert get(desk, path, status=404, name="-out-of-form") == unknown


@pytest.mark.parametrize(
    ("path", "params"),
    [("", {}), ("/entries", {}), ("/entries", {"repo": "secret"}), ("/entries", {"state": "skipped"})],
)
def test_a_non_member_reads_neither_a_name_nor_a_number(desk: Desk, seed: Seed, path: str, params: Json) -> None:
    """ADR-1137 section 8: whoever is no member gets the answer of an unknown owner, asking for the private repository
    itself included, through this organization and through an own one."""
    held(seed, (secret := repo(seed, "invented/secret", private=True)))
    entry(seed, secret, "a private run", ignored_until=seed.now + DAY)
    marked(seed, secret, 1, path="tests/hidden.test.ts")
    stranger = desk.scene.stranger
    other = desk.world.public_org(stranger)
    unknown = get(desk, path, status=404, name="nobody", **params)
    assert get(desk, path, status=404, who=stranger, **params) == unknown
    foreign = stranger.browser.get(f"/v1/orgs/{other.id}/github/invented{path}", params=params)
    assert (foreign.status_code, foreign.json()) == (404, unknown)
    assert "secret" not in foreign.text
    assert "private run" not in foreign.text
    assert "hidden" not in foreign.text
    assert get(desk, path, **params)["repos"][0]["repo"] == "invented/secret"  # a member reads it


@pytest.mark.parametrize("path", ["", "/entries"])
def test_without_a_sign_in_there_is_no_data(desk: Desk, seed: Seed, path: str) -> None:
    repo(seed)
    response = desk.hub.client().get(f"/v1/orgs/{desk.scene.org}/github/invented{path}")
    assert response.status_code == 401
    assert "invented" not in response.text


def test_only_the_listed_repositories_of_the_owner_are_read(desk: Desk, seed: Seed) -> None:
    repo(seed)
    repo(seed, "invented/gone", unlisted_at=seed.now)
    repo(seed, "invented/watched", coordinated=False)
    repo(seed, "elsewhere/one")
    repo(seed, "invented/foreign", org=seed.id())
    seed.repo(None, alias="nameless")
    found = get(desk)
    assert [item["repo"] for item in found["repos"]] == ["invented/one"]
    assert (found["totals"]["repos"], found["missing"]["repos"]) == (1, 1)
    get(desk, "/entries", status=404, repo="gone")
    get(desk, "/entries", status=404, repo="watched")


# --- the pull requests ----------------------------------------------------------------------------------------------


def test_each_open_pull_request_counts_once_by_the_first_state_that_holds(desk: Desk, seed: Seed) -> None:
    one = repo(seed)
    ready = {
        "mergeable": "clean",
        "mergeable_head_sha": SHA_A,
        "mergeable_base_sha": SHA_B,
        "mergeable_current": True,
        "ci": "success",
        "review1_count": 1,
        "review1_result": "no_defect",
        "review1_head_sha": SHA_A,
        "review1_on_head": True,
        "merge_ready": True,
    }
    seed.pull(one, 1, mergeable="conflict", mergeable_head_sha=SHA_A, ci="failure", draft=True)
    seed.pull(one, 2, ci="failure", draft=True)
    seed.pull(one, 3, **ready)
    seed.pull(one, 4)
    seed.pull(one, 5, draft=True, review1_count=1, review1_result="defects", review1_on_head=True)
    seed.pull(one, 6, draft=True)
    seed.pull(one, 7, head="develop", base="staging", counted=False, release=True)
    seed.pull(one, 8, state="closed", closed_at=seed.now)
    seed.judge(one)
    found = get(desk)
    assert found["repos"][0]["pulls"] == {
        "open": 6,
        "conflict": 1,
        "red": 1,
        "ready": 1,
        "review": 2,
        "progress": 1,
    }
    assert found["totals"]["pulls"] == 6
    assert [item["number"] for item in found["repos"][0]["releases"]] == [7]
    # each count leads to exactly its pull requests, also to the ones the reader ignores, which it counts too
    seed.pull(repo(seed, "invented/two"), 1)
    ignore = desk.scene.reader.browser.post(
        f"/v1/orgs/{desk.scene.org}/pulls/ignores", json={"repo": "invented/one", "number": 4}
    )
    assert ignore.status_code == 200, ignore.text
    listed = {name: pulls(desk, repo="invented/one", counted_as=name) for name in read.COUNTED_AS}
    assert {name: [item["number"] for item in items] for name, items in listed.items()} == {
        "open": [6, 5, 4, 3, 2, 1],
        "conflict": [1],
        "red": [2],
        "ready": [3],
        "review": [5, 4],
        "progress": [6],
    }
    counted = get(desk)["repos"][0]["pulls"]
    assert {name: len(items) for name, items in listed.items()} == counted
    assert [item["number"] for item in listed["open"] if item["ignored"]] == [4]
    assert pulls(desk, repo="invented/one", counted_as="open", **{"class": "release"}) == []
    assert [item["number"] for item in pulls(desk, repo="invented/one", counted_as="open", task="none")] == [
        item["number"] for item in listed["open"] if item["task"] is None
    ]


def test_what_was_never_read_is_null_and_named(desk: Desk, seed: Seed) -> None:
    repo(seed, branches=(), read_at=None, reconciled_at=None)
    found = get(desk)
    assert (found["repos"][0]["pulls"], found["repos"][0]["problem"]) == (None, "never_read")
    assert {name: found["totals"][name] for name in ("pulls", "ignored", "tests_red", "times_slow")} == dict.fromkeys(
        ("pulls", "ignored", "tests_red", "times_slow")
    )
    assert found["missing"]["pulls"] == 1


@pytest.mark.parametrize(
    ("values", "problem"),
    [
        ({}, None),
        ({"read_error": "not_installed"}, "not_installed"),
        ({"read_failure": "timeout", "read_failure_at": 0}, "timeout"),
        ({"read_at": -11}, "stale"),
    ],
)
def test_old_facts_keep_their_figures_and_say_why(
    desk: Desk, seed: Seed, values: dict[str, Any], problem: str | None
) -> None:
    """A number in `values` is a time in minutes from now."""
    times = {name: seed.now + timedelta(minutes=at) for name, at in values.items() if isinstance(at, int)}
    one = repo(seed, **{**values, **times})
    held(seed, one)
    seed.pull(one, 1)
    found = get(desk)
    assert (found["repos"][0]["problem"], found["repos"][0]["pulls"]["open"]) == (problem, 1)
    assert found["missing"]["pulls"] == found["missing"][lists.TESTS] == int(problem is not None)


# --- the lists ------------------------------------------------------------------------------------------------------


def test_a_row_is_judged_as_the_checks_of_the_lists_judge_it(desk: Desk, seed: Seed) -> None:
    one, now = repo(seed), seed.now
    held(seed, one)
    held(seed, one, lists.TIMES)
    entry(seed, one, "fresh")
    entry(seed, one, "soon", at=now - 61 * HOUR)
    entry(seed, one, "just old", at=now - 72 * HOUR)
    entry(seed, one, "future", at=now + HOUR)
    entry(seed, one, "red and old", at=now - 90 * HOUR, result="fail")
    entry(seed, one, "never", **NEVER)
    entry(seed, one, "unreadable", state="unreadable", at=None)
    entry(seed, one, "ignored", result="fail", ignored_until=now + 30 * DAY)
    entry(seed, one, "ignored shortly", ignored_until=now + HOUR, **NEVER)
    entry(seed, one, "ignored no more", result="fail", ignored_until=now)
    entry(seed, one, "ignored too far", ignored_until=now + 30 * DAY + HOUR)
    entry(seed, one, "ignored badly", ignored_unreadable=True)
    entry(seed, one, "gone", result="fail", gone_at=now)
    entry(seed, one, "GET /slow", lists.TIMES, duration=500.1)
    entry(seed, one, "GET /bound", lists.TIMES, duration=500.0)
    entry(seed, one, "GET /slow ignored", lists.TIMES, duration=900.0, ignored_until=now + DAY)
    entry(seed, one, "GET /72 hours", lists.TIMES, at=now - 72 * HOUR)  # due only once it is older, unlike a run
    entry(seed, one, "GET /older", lists.TIMES, at=now - 72 * HOUR - timedelta(seconds=1))
    held_lists = get(desk)["repos"][0]["lists"]["develop"]
    assert held_lists[lists.TESTS]["counts"] == counts(
        total=12, red=2, due=4, fresh=4, ignored=2, never=1, expiring=2, invalid=2
    )
    assert held_lists[lists.TIMES]["counts"] == counts(total=5, due=1, fresh=3, ignored=1, slow=1, expiring=1)
    totals = get(desk)["totals"]
    assert totals == {
        "repos": 1,
        "pulls": 0,
        "ignored": 3,
        "tests_red": 2,
        "tests_due": 4,
        "times_due": 1,
        "times_slow": 1,
    }
    rows = {row["entry"]: row for row in get(desk, "/entries")["entries"]}
    assert {name: row["reason"] for name, row in rows.items() if row["reason"] is not None} == {
        "just old": "too_old",
        "future": "future",
        "red and old": "failed",
        "never": "never",
        "unreadable": "unreadable",
        "ignored": "failed",
        "ignored shortly": "never",
        "ignored no more": "failed",
        "GET /older": "too_old",
    }
    assert rows["soon"]["due_at"] == format_time(now + 11 * HOUR)
    assert rows["ignored"]["due_at"] == rows["ignored"]["ignored_until"]
    assert rows["never"]["due_at"] is None
    assert [name for name, row in rows.items() if row["slow"]] == ["GET /slow"]
    assert "gone" not in rows


def test_the_lists_of_a_branch_that_is_no_longer_listed_count_nowhere(desk: Desk, seed: Seed) -> None:
    one = repo(seed, branches=("develop",))
    seed.branch(one, "staging", head_sha=SHA_A, ci="success", read_at=seed.now, unlisted_at=seed.now)
    entry(seed, one, "old", branch="staging", result="fail")
    found = get(desk)["repos"][0]["lists"]["staging"][lists.TESTS]
    assert (found["state"], found["counts"]) == ("none", None)
    assert get(desk, "/entries", branch="staging")["entries"] == []


def test_the_limits_are_those_of_the_checks_of_the_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    heavy_tests, response_times, response_times_check = map(
        importlib.import_module, ("heavy_tests", "response_times", "response_times_check")
    )
    assert heavy_tests.load(SCRIPTS.parent).max_age_hours * HOUR == owner.MAX_AGE
    assert response_times_check.MAX_AGE_HOURS * HOUR == owner.MAX_AGE
    assert response_times.IGNORE_DAYS * DAY == owner.IGNORE_AHEAD


def test_a_row_is_slow_over_the_maximum_it_names_and_one_that_names_none_over_the_default(
    desk: Desk, seed: Seed
) -> None:
    """Also an endpoint this hub has another maximum for: the row is that of another repository."""
    one, default = repo(seed), maximum.DEFAULT_MS
    held(seed, one, lists.TIMES)
    cases = {
        "GET /waits": (900.0, 900.0, False),
        "GET /waits longer": (900.0, 900.1, True),
        "GET /strict": (50.0, 50.1, True),
        "GET /none": (None, default, False),
        "GET /none slow": (None, default + 0.1, True),
        "POST /v1/me/host/poll": (None, default + 0.1, True),
    }
    for name, (limit, duration, _slow) in cases.items():
        entry(seed, one, name, lists.TIMES, duration=duration, maximum=limit)
    rows = {row["entry"]: row["slow"] for row in get(desk, "/entries")["entries"]}
    assert rows == {name: slow for name, (_limit, _duration, slow) in cases.items()}


@pytest.mark.parametrize(
    ("file", "state", "counted"),
    [
        (None, "unread", False),
        ({"seen_sha": None, "blob_sha": None, "written_at": None}, "none", False),
        ({}, "current", True),
        ({"seen_sha": SHA_B}, "waiting", True),
        ({"blob_sha": None, "written_at": None}, "waiting", False),
        ({"seen_sha": SHA_B, "refused_sha": REFUSED, "refused": "unreadable"}, "refused", True),
        # refused, or taken over, by a hub of other rules: this one reads it once more
        ({"seen_sha": SHA_B, "refused_sha": SHA_B, "refused": "unreadable"}, "waiting", True),
        ({"blob_sha": SHA_A}, "waiting", True),
        ({"seen_sha": None}, "gone", True),
        ({"failed_at": 0}, "failed", True),
        (
            {"seen_sha": None, "seen_at": None, "blob_sha": None, "written_at": None, "failed_at": 0},
            "failed",
            False,
        ),
    ],
    ids=[
        "unread",
        "none",
        "current",
        "waiting",
        "first",
        "refused",
        "refused by another hub",
        "read by another hub",
        "gone",
        "failed",
        "never answered",
    ],
)
def test_a_list_says_what_the_hub_holds_of_it(
    desk: Desk, seed: Seed, file: dict[str, Any] | None, state: str, counted: bool
) -> None:
    """The 0 of `failed_at` stands for now."""
    one = repo(seed)
    if file is not None:
        held(seed, one, **{**file, **({"failed_at": seed.now} if "failed_at" in file else {})})
    found = get(desk)
    shown = found["repos"][0]["lists"]["develop"][lists.TESTS]
    assert shown["state"] == state
    assert shown["reason"] == ("unreadable" if state == "refused" else None)
    assert shown["counts"] == (counts() if counted else None)
    assert found["totals"]["tests_red"] == (0 if counted else None)
    assert found["missing"][lists.TESTS] == int(state not in ("none", "current"))


def test_a_repository_without_the_branch_keeps_no_list_there(desk: Desk, seed: Seed) -> None:
    repo(seed, branches=("develop",))
    assert get(desk)["repos"][0]["lists"]["staging"][lists.TIMES]["state"] == "none"


def test_the_ignored_entries_come_soonest_first_with_who_repairs_them(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, two = repo(seed), repo(seed, "invented/two")
    scene = desk.scene
    open_task = seed.task(scene.wg, scene.writer.id)
    closed_task = seed.task(scene.wg, scene.writer.id, state="closed", session=None)
    hidden_task = seed.task(seed.id(), scene.writer.id)
    seed.pull(one, 5)
    seed.pull(one, 6, state="merged", merged_by="someone", merged_at=seed.now, closed_at=seed.now)
    targets: dict[str, Any] = {
        "by a pull": {"number": 5},
        "by a merged pull": {"number": 6},
        "by a task": {"task_id": open_task},
        "by a closed task": {"task_id": closed_task},
        "by a hidden task": {"task_id": hidden_task},
        "by nobody": None,
    }
    for days, (name, target) in enumerate(targets.items(), start=1):
        entry(seed, one, name, ignored_until=seed.now + days * DAY)
        if target is not None:
            row = {"org_id": seed.org, "repo_id": one, "list": lists.TESTS, "entry": name, "assigned_at": seed.now}
            seed.insert("entry_repair", {**row, "asking_task_id": open_task, "operation_id": seed.id(), **target})
    entry(seed, two, "GET /two", lists.TIMES, ignored_until=seed.now + HOUR)
    entry(seed, two, "on staging", branch="staging", ignored_until=seed.now + HOUR)
    shown = get(desk)["ignored"]
    assert [(row["repo"], row["entry"]) for row in shown[:2]] == [
        ("invented/two", "GET /two"),
        ("invented/one", "by a pull"),
    ]
    assert {row["entry"]: row["target"] for row in shown} == {
        "GET /two": None,
        "by a pull": {"kind": "pull", "repo": "invented/one", "number": 5},
        "by a merged pull": None,
        "by a task": {"kind": "task", "task_id": open_task},
        "by a closed task": None,
        "by a hidden task": {"kind": "task", "task_id": None},
        "by nobody": None,
    }
    assert get(desk, "/entries", state="ignored")["entries"] == shown
    monkeypatch.setattr(owner, "IGNORED_MAX", 2)
    assert get(desk)["ignored"] == shown[:2]


# --- what holds a release -------------------------------------------------------------------------------------------


def release(seed: Seed, repo_id: str, base: str = "main", number: int = 9, **values: Any) -> None:
    head = {"main": "staging", "staging": "develop"}[base]
    facts = {
        "mergeable": "clean",
        "mergeable_head_sha": SHA_A,
        "mergeable_base_sha": SHA_B,
        "mergeable_current": True,
        "counted": False,
        "release": True,
        **values,
    }
    seed.pull(repo_id, number, head=head, base=base, **facts)


def check(
    seed: Seed, repo_id: str, name: str, conclusion: str | None, kind: str = "status", *, workflow: str = "ci"
) -> None:
    done = "completed" if conclusion is not None else "in_progress"
    row = {
        "id": seed.id(),
        "org_id": seed.org,
        "repo_id": repo_id,
        "head_sha": SHA_A,
        "kind": kind,
        "workflow": workflow if kind == "check_run" else "",
        "name": name,
        "status": done if kind == "check_run" else (conclusion or "pending"),
        "conclusion": conclusion,
        "github_id": len(name) + 1,
        "read_at": seed.now,
    }
    seed.insert("core_check", row)


def holds(desk: Desk) -> list[Json]:
    return list(get(desk)["repos"][0]["releases"][0]["holds"])


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, []),
        ({"mergeable": "conflict", "mergeable_current": False}, [{"kind": "conflict"}]),
        ({"mergeable_current": False}, [{"kind": "merge_state"}]),
        ({"mergeable": None, "draft": True}, [{"kind": "merge_state"}, {"kind": "draft"}]),
    ],
)
def test_the_release_says_what_its_pull_request_waits_for(
    desk: Desk, seed: Seed, values: dict[str, Any], expected: list[Json]
) -> None:
    release(seed, repo(seed), base="staging", **values)
    assert holds(desk) == expected


def test_the_red_and_running_checks_of_the_head_hold_it(desk: Desk, seed: Seed) -> None:
    one = repo(seed)
    release(seed, one, base="staging")
    check(seed, one, "lint", "failure", "check_run")
    check(seed, one, "types", None, "check_run")
    check(seed, one, "build", "success", "check_run")
    check(seed, one, f"{owner.GATE}keeper", "failure", "check_run")  # not the gate, only a name that starts alike
    assert holds(desk) == [{"kind": "checks", "red": 2, "running": 1}]


def test_the_lists_on_staging_hold_a_release_into_main(desk: Desk, seed: Seed) -> None:
    one = repo(seed)
    release(seed, one)
    held(seed, one, branch="staging")
    entry(seed, one, "red", branch="staging", result="fail")
    entry(seed, one, "never", branch="staging", **NEVER)
    entry(seed, one, "old", branch="staging", at=seed.now - 80 * HOUR)
    entry(seed, one, "red on develop", result="fail")
    held(seed, one, lists.TIMES, "staging", seen_sha=SHA_B)
    entry(seed, one, "GET /a", lists.TIMES, "staging", ignored_unreadable=True)
    assert holds(desk) == [
        {"kind": "entries", "list": lists.TESTS, "red": 1, "due": 2, "never": 1, "invalid": 0},
        {"kind": "list", "list": lists.TIMES, "state": "waiting"},
    ]
    seed.run("UPDATE hub.core_list SET seen_sha = %(sha)s", {"sha": SHA_A})
    assert holds(desk)[1:] == [{"kind": "entries", "list": lists.TIMES, "red": 0, "due": 0, "never": 0, "invalid": 1}]


def test_a_list_that_is_not_current_hides_no_item_of_the_gate(desk: Desk, seed: Seed) -> None:
    """The last figures of a list whose newer file is not read yet say nothing about the gate, which judges that newer
    file: its item stays."""
    one = repo(seed)
    release(seed, one)
    held(seed, one, branch="staging", seen_sha=SHA_B)
    held(seed, one, lists.TIMES, "staging")
    entry(seed, one, "red", branch="staging", result="fail")
    check(seed, one, owner.GATE, None)
    check(seed, one, f"{owner.GATE} / heavy test runs", None)
    assert holds(desk) == [
        {"kind": "list", "list": lists.TESTS, "state": "waiting"},
        {"kind": "gate", "item": "heavy test runs", "state": "running"},
    ]


def test_a_repository_without_lists_has_none_that_holds(desk: Desk, seed: Seed) -> None:
    one = repo(seed)
    release(seed, one)
    for name in lists.LISTS:
        held(seed, one, name, "staging", seen_sha=None, blob_sha=None, written_at=None)
    assert holds(desk) == []


def test_the_items_of_the_gate_are_named_unless_the_hub_says_them_itself(desk: Desk, seed: Seed) -> None:
    """An item no text exists for keeps its name and its state; the item of a list or of the checks is not named a
    second time beside the hub's own figure, but stays when the hub has none."""
    one = repo(seed)
    release(seed, one)
    held(seed, one, branch="staging")
    entry(seed, one, "red", branch="staging", result="fail")
    held(seed, one, lists.TIMES, "staging")
    check(seed, one, "lint", "failure", "check_run")
    for item, conclusion in (
        ("", "failure"),
        (" / light checks", "failure"),
        (" / heavy test runs", "failure"),
        (" / response times", "failure"),
        (" / release review", "success"),
        (" / Cloudflare security review", "failure"),
        (" / something new", None),
    ):
        check(seed, one, owner.GATE + item, conclusion)
    assert holds(desk) == [
        {"kind": "checks", "red": 1, "running": 0},
        {"kind": "entries", "list": lists.TESTS, "red": 1, "due": 0, "never": 0, "invalid": 0},
        {"kind": "gate", "item": "Cloudflare security review", "state": "failed"},
        {"kind": "gate", "item": "response times", "state": "failed"},
        {"kind": "gate", "item": "something new", "state": "running"},
    ]


def test_a_passed_gate_and_a_repository_without_one_hold_nothing(desk: Desk, seed: Seed) -> None:
    one = repo(seed)
    release(seed, one)
    for name in lists.LISTS:
        held(seed, one, name, "staging")
    check(seed, one, f"{owner.GATE} / old item", "failure")
    assert holds(desk) == [{"kind": "gate", "item": "old item", "state": "failed"}]
    check(seed, one, owner.GATE, "success")
    assert holds(desk) == []


@pytest.mark.parametrize(("conclusion", "state"), [(None, "missing"), ("failure", "failed")])
def test_a_named_gate_without_items_is_named_beside_every_other_reason(
    desk: Desk, seed: Seed, conclusion: str | None, state: str
) -> None:
    """This repository posts the gate as one status: only the gate knows all it waits for, so a red row of a list does
    not stand for it."""
    one = repo(seed, "dfxswiss/agent")
    release(seed, one)
    rule = {"repo": "dfxswiss/agent", "base": "main", "merge_after": "release_gate", "pulls": "all"}
    seed.insert("core_merge_rule", {**rule, "org_id": seed.org, "set_at": seed.now})
    for name in lists.LISTS:
        held(seed, one, name, "staging")
    if conclusion is not None:
        check(seed, one, owner.GATE, conclusion)

    def of() -> list[Json]:
        return list(get(desk, name="DFXswiss")["repos"][0]["releases"][0]["holds"])

    gate = {"kind": "gate", "item": owner.GATE, "state": state}
    assert of() == [gate]
    entry(seed, one, "red", branch="staging", result="fail")
    assert [item["kind"] for item in of()] == ["entries", "gate"]
    assert of()[1] == gate


def test_a_gate_the_setting_names_is_missing_without_its_status(desk: Desk, seed: Seed) -> None:
    """The merge waits for the gate the organization's setting names for `main` (`agent_hub.automerge.mergerules`), so
    the page says so; a rule taken back, of another repository or of another organization names none."""
    one = repo(seed)
    release(seed, one)
    for name in lists.LISTS:
        held(seed, one, name, "staging")
    rule = {"base": "main", "pulls": "all", "set_at": seed.now}
    for org, full_name, after in (
        (seed.org, "invented/two", "release_gate"),
        (seed.id(), "invented/one", "release_gate"),
        (seed.org, "invented/one", "both"),
    ):
        seed.insert("core_merge_rule", {**rule, "org_id": org, "repo": full_name, "merge_after": after})
    assert holds(desk) == []
    seed.run(
        "UPDATE hub.core_merge_rule SET merge_after = 'release_gate' WHERE org_id = %(org)s AND repo = 'invented/one'",
        {"org": seed.org},
    )
    assert holds(desk) == [{"kind": "gate", "item": owner.GATE, "state": "missing"}]
    check(seed, one, owner.GATE, "success")
    assert holds(desk) == []


@pytest.mark.parametrize("conclusion", [None, "failure"])
def test_the_own_job_of_the_gate_is_no_item_of_it(desk: Desk, seed: Seed, conclusion: str | None) -> None:
    """The job that posts the gate is a check run of the workflow of that name: while it runs or after it broke, the
    gate stands for itself with its own state."""
    one = repo(seed, "dfxswiss/agent")
    release(seed, one)
    check(seed, one, owner.GATE, "failure")
    check(seed, one, f"{owner.GATE} run", conclusion, "check_run", workflow=owner.GATE)
    found = get(desk, name="DFXswiss")["repos"][0]["releases"][0]["holds"]
    assert [item for item in found if item["kind"] in ("checks", "gate")] == [
        {"kind": "gate", "item": owner.GATE, "state": "failed"}
    ]


# --- the table of the ignored ---------------------------------------------------------------------------------------


def marked(seed: Seed, repo_id: str, *lines: int, path: str = "tests/a.test.ts", **values: Any) -> None:
    """The hub's read of the markers of a repository, with one marker for each line."""
    read = {"head_sha": SHA_A, "read_at": seed.now, **values}
    read["markers"] = None if read["head_sha"] is None else len(lines)
    seed.insert(
        "core_skip_read",
        {"org_id": seed.org, "repo_id": repo_id, "branch": "develop", "started_at": seed.now - HOUR, **read},
    )
    for line in lines:
        row = {"org_id": seed.org, "repo_id": repo_id, "path": path, "line": line, "kind": "skip"}
        seed.insert("core_skip", row)


def cell(state: str, count: int | None, at: datetime | None) -> Json:
    return {"state": state, "count": count, "read_at": None if at is None else format_time(at)}


def test_the_table_of_the_ignored_has_the_most_ignored_first(desk: Desk, seed: Seed) -> None:
    now = seed.now
    bare, few, most, alike = (repo(seed, f"invented/{name}") for name in ("bare", "few", "most", "alike"))
    for name in lists.LISTS:
        held(seed, bare, name, seen_sha=None, blob_sha=None, written_at=None)
        held(seed, few, name)
        held(seed, most, name)
        held(seed, alike, name)
        for index in range(3):
            entry(seed, most, f"ignored {index}", name, ignored_until=now + DAY)
        entry(seed, most, "counts", name)
        entry(seed, most, "elsewhere", name, branch="staging", ignored_until=now + DAY)
    marked(seed, bare)
    marked(seed, few, 4)
    marked(seed, most, 1)
    marked(seed, alike, 4)
    table = get(desk)["ignored_by_repo"]
    assert [row["repo"] for row in table] == [f"invented/{name}" for name in ("most", "alike", "few", "bare")]
    assert table[0] == {
        "repo": "invented/most",
        "measurements": cell("current", 3, now),
        "tests": {**cell("current", 4, now), "runs": 3, "markers": 1},
    }
    # a repository with a list and nothing ignored has a real zero, one that keeps neither has none
    assert table[2]["measurements"] == cell("current", 0, now)
    assert table[3]["measurements"] == cell("none", None, None)
    assert table[3]["tests"] == {**cell("none", None, now), "runs": None, "markers": 0}


def test_the_table_of_the_ignored_holds_only_the_first_rows_asked_for(desk: Desk, seed: Seed) -> None:
    for index in range(12):
        marked(seed, repo(seed, f"invented/repo-{index}"), index + 1)
    every = get(desk)
    assert len(every["ignored_by_repo"]) == 12
    first = get(desk, limit="10")
    assert first["ignored_by_repo"] == every["ignored_by_repo"][:10]
    # the number of all rows and everything else of the page stay the same
    assert first["totals"]["repos"] == 12
    assert {**first, "ignored_by_repo": None, "now": None} == {**every, "ignored_by_repo": None, "now": None}
    for value in ("0", "51", "ten"):
        get(desk, status=400, limit=value)


@pytest.mark.parametrize(
    ("values", "state", "count"),
    [
        ({}, "current", 1),
        ({"started_at": 0}, "current", 1),
        ({"head_sha": SHA_B}, "waiting", 1),  # the branch has a newer head
        ({"read_at": -2, "started_at": 0}, "running", 1),
        ({"read_at": None, "head_sha": None, "started_at": 0}, "running", None),
        ({"read_at": None, "head_sha": None, "started_at": -1}, "failed", None),  # it broke off with its process
        ({"failed_at": 0, "failure": "timeout", "read_at": -9}, "failed", 1),
        ({"failed_at": 0, "failure": "timeout", "read_at": None, "head_sha": None}, "failed", None),
    ],
    ids=str,
)
def test_the_table_says_how_the_read_of_the_markers_stands(
    desk: Desk, seed: Seed, values: Json, state: str, count: int | None
) -> None:
    facts = {
        name: seed.now + value * HOUR if name.endswith("_at") and value is not None else value
        for name, value in values.items()
    }
    marked(seed, repo(seed), *([7] if count else []), **facts)
    [row] = get(desk)["ignored_by_repo"]
    read_at = facts.get("read_at", seed.now)
    unread = cell(state, count, read_at)
    # the list of the runs was never asked for: that matters less than a read that runs or failed
    shown = "unread" if state in ("current", "waiting") else state
    assert row["tests"] == {**unread, "state": shown, "runs": None, "markers": count}


@pytest.mark.parametrize(
    ("values", "facts", "expected"),
    [
        ({}, {}, ("current", 0)),
        ({}, {"read_at": -1}, ("waiting", 0)),
        ({}, {"read_failure": "forbidden", "read_failure_at": 0}, ("failed", 0)),
        ({"seen_sha": SHA_B}, {}, ("waiting", 0)),
        (
            {"seen_sha": SHA_B, "refused_sha": REFUSED, "refused": "unreadable"},
            {},
            ("failed", 0),
        ),
        ({"failed_at": 0}, {}, ("failed", 0)),
        ({"blob_sha": None, "written_at": None}, {}, ("unread", None)),
        ({"seen_sha": None}, {}, ("none", None)),  # the file was removed
    ],
    ids=str,
)
def test_the_table_says_how_the_read_of_a_list_stands(
    desk: Desk, seed: Seed, values: Json, facts: Json, expected: tuple[str, int | None]
) -> None:
    def times(found: Json) -> Json:
        return {
            name: seed.now + value * HOUR if name.endswith("_at") and value is not None else value
            for name, value in found.items()
        }

    held(seed, repo(seed, **times(facts)), lists.TIMES, **times(values))
    [row] = get(desk)["ignored_by_repo"]
    assert (row["measurements"]["state"], row["measurements"]["count"]) == expected


@pytest.mark.parametrize(
    ("values", "facts", "read"),
    [
        ({}, {}, 0),  # GitHub named this file again when it was asked last
        ({}, {"read_at": -1}, -1),
        # the read error moved the time of the repository, not the one of its last complete reconciliation
        ({}, {"read_error": "not_installed", "reconciled_at": -2}, -2),
        ({"seen_at": -1}, {"read_error": "not_installed", "reconciled_at": -2}, -1),
        ({}, {"read_error": "not_installed", "reconciled_at": None}, -5),
        # another failure leaves the time of the last good read, which confirmed a file GitHub named long before
        ({}, {"read_failure": "forbidden", "read_failure_at": 0, "read_at": -1}, -1),
        ({}, {"read_error": "forbidden", "read_failure": "timeout", "read_failure_at": 0, "reconciled_at": -2}, -2),
        ({"seen_sha": SHA_B}, {}, -7),
        ({"failed_at": 0}, {}, -7),
    ],
    ids=str,
)
def test_a_number_never_has_the_time_of_a_read_that_failed(
    desk: Desk, seed: Seed, values: Json, facts: Json, read: int
) -> None:
    def times(found: Json) -> Json:
        return {name: seed.now + value * HOUR if isinstance(value, int) else value for name, value in found.items()}

    held(seed, repo(seed, **times(facts)), lists.TIMES, **times({"seen_at": -5, "written_at": -7, **values}))
    [row] = get(desk)["ignored_by_repo"]
    assert (row["measurements"]["count"], row["measurements"]["read_at"]) == (0, format_time(seed.now + read * HOUR))


def test_the_ignored_tests_of_a_repository_are_the_rows_behind_its_figure(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, two = repo(seed), repo(seed, "invented/two")
    entry(seed, one, "run", ignored_until=seed.now + DAY)
    entry(seed, one, "GET /x", lists.TIMES, ignored_until=seed.now + DAY)
    entry(seed, one, "fresh")
    marked(seed, one, 9, 3)
    marked(seed, two, 1)
    found = get(desk, "/entries", state="skipped", repo="one", list=lists.TESTS)
    shown = next(row for row in get(desk)["ignored_by_repo"] if row["repo"] == "invented/one")
    assert found["total"] == shown["tests"]["count"] == 3
    names = [(row["entry"], row["marker"], row["ignored_until"]) for row in found["entries"]]
    path = "tests/a.test.ts"
    assert names == [
        ("run", None, format_time(seed.now + DAY)),
        (path, {"line": 3, "kind": "skip"}, None),
        (path, {"line": 9, "kind": "skip"}, None),
    ]
    assert found["repos"][0]["markers"] == cell("current", 2, seed.now)
    assert get(desk, "/entries", repo="one")["repos"][0]["markers"] is None  # asked for no marker
    assert get(desk, "/entries", state="skipped")["total"] == 4
    monkeypatch.setattr(owner, "PAGE", 2)
    first = get(desk, "/entries", state="skipped", repo="one")
    rest = get(desk, "/entries", state="skipped", repo="one", after=str(first["next"]))
    assert [*first["entries"], *rest["entries"]] == found["entries"]
    assert (first["total"], rest["next"]) == (3, None)


def test_the_markers_of_an_older_commit_wait_for_the_next_read(desk: Desk, seed: Seed) -> None:
    """The number stays until the next read, but is never called current, also where the read before found no marker:
    its first one may stand in the newer commit. Beside no list such a repository has no number, never a 0."""
    one, listed, bare = repo(seed), repo(seed, "invented/listed"), repo(seed, "invented/bare")
    for made in (one, bare):
        held(seed, made, seen_sha=None, blob_sha=None, written_at=None)
    held(seed, listed)
    marked(seed, one, 7, head_sha=SHA_B)
    marked(seed, listed, head_sha=SHA_B)
    marked(seed, bare, head_sha=SHA_B)
    shown = {row["repo"]: row["tests"] for row in get(desk)["ignored_by_repo"]}
    assert shown == {
        "invented/one": {**cell("waiting", 1, seed.now), "runs": None, "markers": 1},
        "invented/listed": {**cell("waiting", 0, seed.now), "runs": 0, "markers": None},
        "invented/bare": {**cell("waiting", None, None), "runs": None, "markers": None},
    }


def test_no_request_counts_the_markers(desk: Desk, seed: Seed) -> None:
    """The number is the one the read of the code kept, on the page and behind it."""
    one = repo(seed)
    marked(seed, one, 1, 2)
    seed.run("UPDATE hub.core_skip_read SET markers = 40", {})
    assert get(desk)["ignored_by_repo"][0]["tests"]["markers"] == 40
    assert get(desk, "/entries", state="skipped")["total"] == 40


def test_the_ignored_rows_of_a_removed_list_are_neither_counted_nor_shown(desk: Desk, seed: Seed) -> None:
    one = repo(seed)
    held(seed, one, seen_sha=None)
    entry(seed, one, "old", ignored_until=seed.now + DAY)
    marked(seed, one, 3)
    shown = get(desk)["ignored_by_repo"][0]["tests"]
    found = get(desk, "/entries", state="skipped")
    assert (shown["count"], shown["runs"], found["total"]) == (1, None, 1)
    assert [row["marker"]["line"] for row in found["entries"]] == [3]


def test_without_a_read_the_number_of_ignored_tests_is_null(desk: Desk, seed: Seed) -> None:
    one = repo(seed)
    assert get(desk, "/entries", state="skipped")["total"] is None
    marked(seed, one)
    assert get(desk, "/entries", state="skipped")["total"] == 0


# --- the lists behind the figures -----------------------------------------------------------------------------------


@pytest.fixture
def rows(seed: Seed) -> datetime:
    """Two repositories with a row for every filter."""
    one, two, now = repo(seed), repo(seed, "invented/two"), seed.now
    for made in (one, two):
        held(seed, made)
        held(seed, made, lists.TIMES)
    entry(seed, one, "red", result="fail")
    entry(seed, one, "never", **NEVER)
    entry(seed, one, "old", at=now - 80 * HOUR)
    entry(seed, one, "fresh")
    entry(seed, one, "soon", at=now - 65 * HOUR)
    entry(seed, one, "ignored", ignored_until=now + 2 * HOUR)
    entry(seed, one, "badly", ignored_unreadable=True)
    entry(seed, two, "GET /slow", lists.TIMES, duration=640.0)
    entry(seed, one, "staged", branch="staging")
    return now


@pytest.mark.usefixtures("rows")
@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({}, ["red", "never", "old", "badly", "fresh", "soon", "GET /slow", "ignored"]),
        ({"state": "red"}, ["red"]),
        ({"state": "due"}, ["never", "old"]),
        ({"state": "never"}, ["never"]),
        ({"state": "fresh"}, ["badly", "fresh", "soon", "GET /slow"]),
        ({"state": "ignored"}, ["ignored"]),
        ({"state": "slow"}, ["GET /slow"]),
        ({"state": "expiring"}, ["ignored", "soon"]),
        ({"state": "invalid"}, ["badly"]),
        ({"list": "response-times"}, ["GET /slow"]),
        ({"repo": "TWO"}, ["GET /slow"]),
        ({"repo": "two", "list": "test-results"}, []),
        ({"branch": "staging"}, ["staged"]),
    ],
)
def test_the_filters_pick_the_rows_a_figure_counts(desk: Desk, params: Json, expected: list[str]) -> None:
    found = get(desk, "/entries", **params)
    assert [row["entry"] for row in found["entries"]] == expected
    assert (found["total"], found["next"]) == (len(expected), None)
    assert [item["repo"] for item in found["repos"]] == ["invented/one", "invented/two"]
    wanted = [params["list"]] if "list" in params else list(lists.LISTS)
    assert list(found["repos"][0]["lists"]) == wanted


@pytest.mark.usefixtures("rows")
def test_every_figure_is_the_length_of_the_list_behind_it(desk: Desk) -> None:
    shown = get(desk)["repos"][0]["lists"]["develop"][lists.TESTS]["counts"]
    for state in owner.FILTERS:
        found = get(desk, "/entries", repo="one", list=lists.TESTS, state=state)
        assert found["total"] == shown[state], state


@pytest.mark.usefixtures("rows")
def test_the_rows_come_in_pages(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    whole = [row["entry"] for row in get(desk, "/entries")["entries"]]
    monkeypatch.setattr(owner, "PAGE", 3)
    found: list[str] = []
    after: Json = {}
    for _page in range(3):
        page = get(desk, "/entries", **after)
        assert page["total"] == len(whole)
        found += [row["entry"] for row in page["entries"]]
        after = {"after": str(page["next"])}
    assert (found, page["next"]) == (whole, None)


def test_without_a_held_list_the_number_of_rows_is_null(desk: Desk, seed: Seed) -> None:
    one = repo(seed)
    repo(seed, "invented/two")
    assert (found := get(desk, "/entries"))["total"] is None
    assert (found["entries"], found["next"]) == ([], None)
    held(seed, one)
    assert get(desk, "/entries")["total"] == 0
    assert get(desk, "/entries", repo="two")["total"] is None
    assert get(desk, "/entries", list=lists.TIMES)["total"] is None


def test_one_answer_is_one_state_of_the_database(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    """A list written between two statements of an answer: its counts and its rows still agree."""
    one, read = repo(seed), owner._lists_of
    entry(seed, one, "first", ignored_until=seed.now + DAY)
    written: list[str] = []

    def meanwhile(rows: Any, files: Any) -> Any:
        written.append(f"written meanwhile {len(written)}")
        entry(seed, one, written[-1], ignored_until=seed.now + HOUR)
        return read(rows, files)

    monkeypatch.setattr(owner, "_lists_of", meanwhile)
    page = get(desk)
    assert (page["totals"]["ignored"], [row["entry"] for row in page["ignored"]]) == (1, ["first"])
    found = get(desk, "/entries", state="ignored")
    counted = found["repos"][0]["lists"][lists.TESTS]["counts"]["ignored"]
    assert (counted, found["total"], len(found["entries"])) == (2, 2, 2)
    assert len(written) == 2


@pytest.mark.parametrize(
    "params",
    [
        {"list": "x"},
        {"repo": "a/b"},
        {"branch": "main"},
        {"state": "red "},
        {"after": "0"},
        {"after": "x"},
        {"state": "skipped", "list": lists.TIMES},
        {"state": "skipped", "branch": "staging"},
    ],
    ids=str,
)
def test_a_malformed_filter_is_refused(desk: Desk, params: Json) -> None:
    get(desk, "/entries", status=400, **params)


def test_both_reads_are_audited_and_timed(desk: Desk, seed: Seed) -> None:
    repo(seed)
    before = {route: _count(route) for route in ("github", "github_entries")}
    get(desk)
    get(desk, "/entries")
    assert {route: _count(route) - before[route] for route in before} == dict.fromkeys(before, 1)
    assert set(before) <= set(metrics.ROUTES)
    actions = desk.fleet.rows("SELECT DISTINCT action FROM hub.audit WHERE action LIKE %s", "read.org.github%")
    assert {row[0] for row in actions} == {"read.org.github", "read.org.github_entries"}
