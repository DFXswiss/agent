"""U-HUB-release (ADR-1821 section 12): what a release brings is read in the background once per pair of the head and
the head of `main` and answered only for exactly that pair, with the checks as the hub holds them now and the one reason
that locks the approval - the reason `POST release-approvals` refuses with as well.

Red on the old state: no route, no read; the approval of a head nobody could look at was taken."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import github_access
from agent_hub.automerge import release_hold
from agent_hub.crypto.ids import uuid7
from agent_hub.mergepolicy import constraints
from agent_hub.merging.policy import Pinned
from agent_hub.pulls.github_app import GitHubAppError, GraphQLAnswer, GraphQLIssue
from agent_hub.release import exception, overview, rules
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import freeze_path, grant, manage, pull
from tests.platform.hub.merging.test_merge_constraints import keep, settings_event
from tests.platform.hub.release.support import (
    BASE,
    HEAD,
    NUMBER,
    RED,
    approve,
    check,
    configure_mailbox,
    enroll,
    facts,
    overview_row,
    pull_facts,
    red_checks,
    release_pull,
    release_text,
    scene_release,
)

ROOT = Path(__file__).parents[4]
OTHER = "1" * 40


def view(checkpoints: Checkpoints, actor: Any = None, **query: Any) -> tuple[int, Any]:
    browser = (actor or checkpoints.scene.writer).browser
    asked = {"repo": "DFXswiss/agent", "number": NUMBER, **query}
    return error(browser.get(f"/v1/workgroups/{checkpoints.scene.wg}/release-overview", params=asked))


def found(checkpoints: Checkpoints) -> dict[str, Any]:
    status, body = view(checkpoints)
    assert status == 200, body
    return dict(body)


def given(checkpoints: Checkpoints) -> tuple[int, Any]:
    """The approval route's answer to a fresh proposal of the current head."""
    writer = checkpoints.scene.writer
    grant(checkpoints, writer.id, base="main", release=True)
    _mailbox, device = configure_mailbox(checkpoints)
    release = release_text(checkpoints.outbox.hub.clock())
    return approve(checkpoints, writer, device, enroll(checkpoints, writer.id), release)


def refused(checkpoints: Checkpoints) -> str:
    """The reason the approval route refuses a fresh proposal of the current head with."""
    status, body = given(checkpoints)
    assert status == 409, body
    return str(body["detail"]["reason"])


# --- the answer ---


def test_the_overview_names_what_the_release_brings(checkpoints: Checkpoints) -> None:
    scene_release(checkpoints)
    pull(checkpoints, 1829)
    check(checkpoints, "unit", "success")
    body = found(checkpoints)
    [(title,)] = checkpoints.outbox.desk.rows("SELECT title FROM hub.core_pull WHERE number = 1829")
    assert (body["pull"], body["head"], body["base"]) == (NUMBER, HEAD, BASE)
    assert body["pulls"] == [{"number": 1829, "title": title}, {"number": 1828, "title": None}]
    assert body["pulls_total"] == 2
    assert body["migrations"] == [
        {"series": "hub", "names": ["20261224111936_release_page"]},
        {"series": "runner", "names": []},
    ]
    assert body["switches"] == ["merge_requests"]
    assert body["checks"] == [{"name": "platform / unit", "state": "passed", "run": 7}]
    assert (body["checks_state"], body["open"], body["exception"], body["lock"]) == ("green", [], None, None)
    assert body["read_at"] is not None


@pytest.mark.parametrize("pair", [(OTHER, BASE), (HEAD, OTHER)], ids=["another head", "another base"])
def test_what_another_pair_brings_is_never_shown(checkpoints: Checkpoints, pair: tuple[str, str]) -> None:
    scene_release(checkpoints)
    overview_row(checkpoints, head=pair[0], base=pair[1])
    body = found(checkpoints)
    assert [body[name] for name in ("read_at", "pulls", "pulls_total", "migrations", "switches")] == [None] * 5
    assert body["lock"] == "overview_missing"
    assert refused(checkpoints) == "overview_missing"


def test_red_checks_are_named_and_lock_the_approval(checkpoints: Checkpoints) -> None:
    scene_release(checkpoints)
    red_checks(checkpoints)
    body = found(checkpoints)
    assert (body["checks_state"], body["open"], body["lock"]) == ("red", list(RED), "checks_red")
    assert body["exception"] == {"reason": "exception_not_admin", "checks": []}  # the scene's writer is a member
    assert [item["name"] for item in body["checks"]] == [*RED, "platform / lint"]
    assert refused(checkpoints) == "checks_red"


def _frozen(checkpoints: Checkpoints) -> None:
    manage(checkpoints)
    assert checkpoints.scene.admin.browser.put(freeze_path(checkpoints), json={"frozen": True}).status_code == 200


def _old_facts(checkpoints: Checkpoints) -> None:
    facts(checkpoints, read_at=checkpoints.outbox.hub.clock() - timedelta(minutes=10))


LOCKS: dict[str, Any] = {
    "frozen": _frozen,
    "facts_missing": _old_facts,
    "checks_running": lambda c: check(c, "e2e", None, status="queued"),
    "checks_missing": lambda c: pull_facts(c, gate="missing"),
    "checks_unread": lambda c: pull_facts(c, head=OTHER),
    "changes_requested": lambda c: pull_facts(c, changes_requested=True),
    "draft": lambda c: pull_facts(c, draft=True),
    "fork": lambda c: pull_facts(c, fork=True),
    "merge_method": lambda c: pull_facts(c, merge_methods=()),
    "release_blocked": lambda c: pull_facts(c, open=False),
    "not_mergeable": lambda c: pull_facts(c, github=(False, "dirty")),
    "github_unclear": lambda c: pull_facts(c, github=(None, "unknown")),
    "github_behind": lambda c: pull_facts(c, github=(True, "behind")),
    "github_blocked": lambda c: pull_facts(c, github=(True, "blocked")),
    # the workgroup's own merge constraints, which the executor would refuse the order for
    constraints.CRITERIA: settings_event,  # the settings were saved since the kept constraints
    constraints.PROTECTED: lambda c: keep(c, protected_branches=["ma*"]),
    constraints.VERDICTS: lambda c: keep(c, merge_criteria={"passed_verdicts": 1}),
    constraints.DUTIES: lambda c: keep(c, separate_duties=True),
    constraints.NOT_GREEN: lambda c: keep(c, merge_criteria={"checks_green": True}),  # the head has no check at all
}


@pytest.mark.parametrize("reason", LOCKS)
def test_the_page_and_the_route_name_the_same_reason(checkpoints: Checkpoints, reason: str) -> None:
    scene_release(checkpoints)
    LOCKS[reason](checkpoints)
    assert found(checkpoints)["lock"] == reason
    assert refused(checkpoints) == reason


@pytest.mark.parametrize("rule", ["release_reviews", "release_head", "fork", "merge_method"])
def test_a_failing_rule_of_the_release_is_its_own_reason(rule: str) -> None:
    """Red without the change: each of them was only `release_blocked`, "another rule"."""
    found = exception.Found(HEAD, exception.GREEN, blockers=(rule,))
    assert exception.refusal(found) == rule


def test_the_missing_review_locks_neither_the_page_nor_the_route(checkpoints: Checkpoints) -> None:
    """The approval gives it: neither the review `main` asks for nor the workgroup's own criterion on approvals holds
    the click. Red without the change: `review_missing` or `approvals_missing`, so no release could ever be clicked."""
    scene_release(checkpoints)
    keep(checkpoints, merge_criteria={"github_approvals": 1})
    assert found(checkpoints)["lock"] is None
    for hold in sorted(release_hold.OWN):
        pull_facts(checkpoints, github=(True, "blocked"), approvals=0, hold=hold)
        assert found(checkpoints)["lock"] is None
    status, body = given(checkpoints)
    assert (status, body["state"]) == (200, "ordered"), body


@pytest.mark.parametrize("change", ["none kept", "disputed"])
def test_a_workgroup_without_valid_merge_constraints_releases_nothing(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], change: str
) -> None:
    """Red without the change: the page offered the click, and the executor refused the order it made."""
    scene_release(checkpoints)
    if change == "none kept":
        owner.execute("DELETE FROM hub.wg_merge_constraints")
    else:
        owner.execute("UPDATE hub.wg_merge_constraints SET disputed_at = now()")
    assert found(checkpoints)["lock"] == constraints.CRITERIA
    assert refused(checkpoints) == constraints.CRITERIA


def test_what_the_workgroup_asks_for_is_judged_on_fresh_facts_alone(checkpoints: Checkpoints) -> None:
    """The page says `checks_unread` before it asks the workgroup; the same judgement alone names `facts_unread`."""
    scene_release(checkpoints)
    keep(checkpoints, merge_criteria={"github_approvals": 1})
    pull_facts(checkpoints, head=OTHER)
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    org = str(desk.org)
    pinned = Pinned("", "dfxswiss/agent", NUMBER, "main", HEAD, "v1", 0, origin="release", person=True, org=org)
    with hub.pool.connection() as connection:
        wg, now = UUID(str(desk.wg)), hub.clock()
        reason = constraints.hold_before_order(connection, wg, pinned, now, green=False)
        assert reason == constraints.UNREAD
        elsewhere = replace(pinned, org=str(uuid7()))  # another organization's request never meets these constraints
        assert constraints.hold_before_order(connection, wg, elsewhere, now, green=False) == constraints.CRITERIA


@pytest.mark.parametrize(
    ("github", "lock"), [((None, "unknown"), "github_unclear"), ((False, "dirty"), "not_mergeable")]
)
def test_no_computed_merge_locks_the_page_and_is_a_conflict_only_when_github_says_so(
    checkpoints: Checkpoints, github: tuple[bool | None, str], lock: str
) -> None:
    scene_release(checkpoints)
    facts(checkpoints, parents=None)
    pull_facts(checkpoints, github=github)
    assert found(checkpoints)["lock"] == lock
    # the route compares the text's tree with the hub's facts first (`facts.check`), and there is none to compare
    assert refused(checkpoints) == "stale_tree"


def test_a_closed_release_keeps_its_answer_and_is_locked(checkpoints: Checkpoints) -> None:
    scene_release(checkpoints)
    release_pull(checkpoints, state="closed")
    body = found(checkpoints)
    assert (body["lock"], body["checks"], body["checks_state"]) == ("not_open", [], "unread")


def test_only_the_release_pull_request_of_this_repository_answers(checkpoints: Checkpoints) -> None:
    scene_release(checkpoints)
    pull(checkpoints, 1829)
    assert view(checkpoints, number=1829)[0] == 404
    assert view(checkpoints, number=9999)[0] == 404
    status, body = view(checkpoints, repo="DFXswiss/app")
    assert (status, body["detail"]["pointers"]) == (400, ["/repo"])


def test_a_person_without_the_workgroup_reads_nothing(checkpoints: Checkpoints) -> None:
    scene_release(checkpoints)
    assert view(checkpoints, checkpoints.scene.stranger)[0] in (403, 404)


# --- the background read ---


def commit(*numbers: int, state: str = "MERGED", head: str = "a-branch", repo: str = "DFXswiss/agent") -> Any:
    nodes = [
        {"number": n, "state": state, "headRefName": head, "baseRepository": {"nameWithOwner": repo}} for n in numbers
    ]
    return {"associatedPullRequests": {"nodes": nodes}}


def page(*commits: Any, base: str = BASE, after: str | None = None) -> dict[str, Any]:
    info = {"hasNextPage": after is not None, "endCursor": after}
    ref = {"target": {"oid": base}, "compare": {"commits": {"pageInfo": info, "nodes": list(commits)}}}
    return {"repository": {"ref": ref}}


def switches(**prd: bool) -> dict[str, Any]:
    features = {name: {"environments": {"dev": True, "prd": on}} for name, on in prd.items()}
    return {"text": json.dumps({"features": features}), "isTruncated": False}


def tree(*names: str) -> dict[str, Any]:
    return {"entries": [{"name": name} for name in names]}


FILES = {
    "repository": {
        "head_switches": switches(a=True, b=True, c=False),
        "base_switches": switches(a=True, b=False),
        "head_hub": tree("0001_a.sql", "0002_b.sql", "released.txt"),
        "base_hub": tree("0001_a.sql"),
        "head_runner": tree("0001_a.sql"),
        "base_runner": None,
    }
}


UNPROTECTED = {
    "name": "main",
    "protected": False,
    "rules_files": "none",
    "protection": {
        "enabled": False,
        "required_status_checks": {"enforcement_level": "off", "contexts": [], "checks": []},
    },
}


class App:
    """The App client as `overview.App`: answers in order, the queries it was asked, its guard's state; its REST reads
    (`rest`) of the rules of `main`, which require nothing."""

    def __init__(self, *answers: Any, guard: str = "ok") -> None:
        self.answers = list(answers)
        self.asked: list[Mapping[str, Any]] = []
        self.paths: list[str] = []
        self.guard = SimpleNamespace(state=lambda _now: guard)

    async def rest(self, path: str, params: Mapping[str, Any] | None = None, *, keep: bool = True) -> Any:
        self.paths.append(path)
        return SimpleNamespace(data=[] if path == rules.rules_path() else UNPROTECTED, has_next=False)

    async def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> GraphQLAnswer:
        self.asked.append(dict(variables or {}))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, GraphQLAnswer) else GraphQLAnswer(answer)


def read(*answers: Any) -> overview.Brought:
    return asyncio.run(overview.read_one(App(*answers), HEAD, BASE))


def test_the_read_collects_merged_pull_requests_migrations_and_switches() -> None:
    app = App(
        page(commit(7, 9), commit(8, state="OPEN"), commit(6, repo="someone/agent"), after="next"),
        page(commit(7), commit(5, head="staging"), commit(4, head="develop"), {"associatedPullRequests": None}),
        FILES,
    )
    brought = asyncio.run(overview.read_one(app, HEAD, BASE))
    assert brought.pulls == (9, 7)
    assert brought.migrations == {"hub": ["0002_b"], "runner": ["0001_a"]}
    assert brought.switches == ("b",)
    assert [asked.get("after") for asked in app.asked] == [None, "next", None]
    assert {asked["owner"] + "/" + asked["name"] for asked in app.asked} == {"dfxswiss/agent"}


@pytest.mark.parametrize(
    ("answers", "code"),
    [
        ([page(base=OTHER)], "moved"),
        ([{"repository": None}], "graphql_error"),
        ([GraphQLAnswer(page(), (GraphQLIssue("NOT_FOUND", ()),))], "graphql_error"),
        ([{"repository": {"ref": {"target": {"oid": BASE}, "compare": None}}}], "invalid_answer"),
        ([page(after="x")] * overview.PAGES, "too_many_commits"),
        ([page(), {"repository": {**FILES["repository"], "head_hub": None}}], "invalid_answer"),
        ([page(), {"repository": {**FILES["repository"], "head_hub": {}}}], "invalid_answer"),
        (
            [page(), {"repository": {**FILES["repository"], "head_switches": {"text": "{", "isTruncated": False}}}],
            "invalid_answer",
        ),
        (
            [page(), {"repository": {**FILES["repository"], "head_switches": {"text": "{}", "isTruncated": False}}}],
            "invalid_answer",
        ),
        (
            [page(), {"repository": {**FILES["repository"], "head_switches": {"text": "{}", "isTruncated": True}}}],
            "invalid_answer",
        ),
    ],
)
def test_an_answer_out_of_form_gives_no_overview(answers: list[Any], code: str) -> None:
    with pytest.raises(overview.Unread) as raised:
        read(*answers)
    assert raised.value.code == code


def test_the_queries_take_only_commits() -> None:
    with pytest.raises(ValueError, match="a commit out of form"):
        overview.commits_query('x") {')
    with pytest.raises(ValueError, match="a commit out of form"):
        overview.files_query(HEAD, "main")


def test_the_series_are_those_of_the_repository() -> None:
    declared = json.loads((ROOT / ".agent" / "migrations.json").read_text())["series"]
    assert {item["name"]: item["dir"] for item in declared} == dict(overview.SERIES)


def once(checkpoints: Checkpoints, app: App) -> int:
    hub, org = checkpoints.outbox.hub, UUID(str(checkpoints.outbox.desk.org))
    return overview.run_pass(hub.pool, hub.clock, app, [(org, NUMBER)], asyncio.run)


def test_a_pass_keeps_one_pair_once(checkpoints: Checkpoints) -> None:
    release_pull(checkpoints)
    facts(checkpoints)
    pull_facts(checkpoints)
    app = App(page(commit(7)), FILES)
    assert once(checkpoints, app) == 1
    body = found(checkpoints)
    assert (body["pulls"], body["switches"], body["lock"]) == ([{"number": 7, "title": None}], ["b"], None)
    assert once(checkpoints, app) == 0  # the pair is read: GitHub is not asked again
    facts(checkpoints, main=OTHER)  # main moved: a new pair
    assert once(checkpoints, App(page(commit(8), base=OTHER), FILES)) == 1
    assert found(checkpoints)["pulls"] == [{"number": 8, "title": None}]


def test_a_failed_read_keeps_its_code_and_waits(checkpoints: Checkpoints) -> None:
    scene_release(checkpoints)
    release_pull(checkpoints, head=OTHER)
    facts(checkpoints, head=OTHER, parents=(BASE, OTHER))
    assert once(checkpoints, App(GitHubAppError("server_error", 502))) == 0
    rows = "SELECT head_sha, read_error FROM hub.release_overview WHERE number = %s"
    assert checkpoints.outbox.desk.rows(rows, NUMBER) == [(HEAD, "server_error")]
    assert once(checkpoints, App()) == 0  # not asked again yet
    checkpoints.outbox.hub.clock.advance(overview.RETRY.total_seconds() + 1)
    facts(checkpoints, head=OTHER, parents=(BASE, OTHER))
    assert once(checkpoints, App(page(commit(7)), FILES)) == 1
    assert checkpoints.outbox.desk.rows(rows, NUMBER) == [(OTHER, None)]


def test_a_first_failed_read_leaves_no_overview(checkpoints: Checkpoints) -> None:
    release_pull(checkpoints)
    facts(checkpoints)
    assert once(checkpoints, App(page(base=OTHER))) == 0
    body = found(checkpoints)
    assert (body["pulls"], body["lock"]) == (None, "overview_missing")


def test_nothing_is_asked_without_fresh_facts_or_with_a_low_budget(checkpoints: Checkpoints) -> None:
    release_pull(checkpoints)
    assert once(checkpoints, App()) == 0  # no facts of the pull request
    _old_facts(checkpoints)
    assert once(checkpoints, App()) == 0
    facts(checkpoints)
    app = App(guard="slow")
    assert once(checkpoints, app) == 0
    assert app.asked == []


class Scope:
    """The installation's scope of the job: one organization, whether it permits the repository."""

    def __init__(self, org: str, permitted: bool = True) -> None:
        self.org_id, self.permitted, self.read = org, permitted, 0

    def refresh_installed(self) -> None:
        self.read += 1

    def refresh(self, _connection: Any) -> None:
        self.read += 1

    def permits(self, _org: Any, repo: str) -> bool:
        assert repo == "dfxswiss/agent"
        return self.permitted


@pytest.fixture
def process(monkeypatch: pytest.MonkeyPatch) -> Any:
    made = overview._Process()
    monkeypatch.setattr(overview, "PROCESS", made)
    yield made
    made.loop.close()


def test_the_job_reads_only_what_the_installation_permits(checkpoints: Checkpoints, process: Any) -> None:
    hub, org = checkpoints.outbox.hub, checkpoints.outbox.desk.org
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=hub.config)
    process.made, process.app, process.scope = True, App(), Scope(org)
    context.config = SimpleNamespace(features=hub.config.features)
    assert overview.collect(context) == 0  # no open release pull request: GitHub is not asked
    assert process.scope.read == 0
    release_pull(checkpoints)
    facts(checkpoints)
    process.scope = Scope(org, permitted=False)
    assert overview.collect(context) == 0
    assert process.app.paths == []
    process.app, process.scope = App(page(commit(7)), FILES), Scope(org)
    assert overview.collect(context) == 1
    assert process.app.paths == [rules.rules_path(), rules.branch_path()]
    with hub.pool.connection() as connection:
        kept = rules.kept(connection, UUID(str(org)), NUMBER, hub.clock())
    assert kept == rules.Rules((), hub.clock())  # GitHub requires nothing on main: a fact read, no assumption
    assert overview.collect(context) == 0  # the pair is read already, the rules are read again every pass
    assert len(process.app.paths) == 4
    with hub.pool.connection() as other, hub.pool.connection():
        other.execute("SELECT pg_advisory_lock(%s)", (overview.LOCK_KEY,))
        assert overview.collect(context) == 0  # another hub process runs the pass
        other.execute("SELECT pg_advisory_unlock(%s)", (overview.LOCK_KEY,))


def test_the_job_does_nothing_without_the_feature_or_an_app(process: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    off = SimpleNamespace(config=SimpleNamespace(features=SimpleNamespace(enabled=lambda _name: False)))
    assert overview.collect(off) == 0
    on = SimpleNamespace(config=SimpleNamespace(features=SimpleNamespace(enabled=lambda _name: True)))
    asked: list[Any] = []
    monkeypatch.setattr(overview, "reader_app_of", asked.append)
    monkeypatch.setattr(github_access, "scope_of", lambda _context: None)
    assert overview.collect(on) == 0
    assert overview.collect(on) == 0
    assert len(asked) == 1  # made once per process


def test_every_reason_of_the_checks_is_a_lock() -> None:
    states = (exception.RUNNING, exception.MISSING, exception.UNCLEAR, exception.RED)
    for state in states:
        assert exception.refusal(exception.Found(HEAD, state, (), (), (), None)) == f"checks_{state}"
    assert exception.refusal(exception.Found(HEAD, exception.GREEN, (), (), (), "merge")) is None
    assert exception.refusal(None) == "not_open"
