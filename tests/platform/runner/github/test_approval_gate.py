"""ADR-871: agent.dfx.swiss as the only approval authority - the gate's verdict on the facts of a pull request, the
check run it publishes on the head and its withdrawal, the release of held runs, the repository's override, the
identity (only an organization's GitHub App, read from the real store), where it runs and the daemon task behind the
feature switch. GitHub is a recorded fake client (`FakeClient`): every answer form the gate reads is simulated, every
request it sends is asserted."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from io import StringIO
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_cli import a38_guard, a38_review, pr_guard_config, readme_only
from agent_cli.a38_errors import GuardError
from agent_runner.credentials import identities
from agent_runner.github import app, approval_gate, approval_policy, attribution, events, ops
from agent_runner.github.a38 import Transient
from agent_runner.github.client import GitHubError
from agent_runner.github.quota import ResponseCache

from ..credentials.kit import kit_env, pid
from .run10_kit import NoGit

REPO = "DFXswiss/app"
HEAD = "a" * 40
OTHER = "b" * 40
POLICY = approval_policy.load()
RULE = replace(POLICY.rule, release_held_runs=True)
"""The shipped rule with the release of held runs switched on, as after ADR-871 section 8 step 5."""
A38 = "A38 / report (develop)"
ACCOUNTS = POLICY.a38_accounts
GUARD = "github-actions[bot]"
PATTERNS = '{"tool_tokens": ["t"], "session_headers": ["h"], "noreply_emails": ["n"]}'
ANSWERS = object()
"""`[ANSWERS, [a, b, ...]]` as a route: GitHub answers a, then b, ...; the last answer stays."""


class Answer:
    def __init__(self, data: Any) -> None:
        self.data = data
        self.status = 200
        self.headers: dict[str, str] = {}


class FakeClient(NoGit):
    """GitHub as the gate sees it: `routes` maps `(method, path)` (and `("ITEMS", path)` for lists) to an answer or
    an exception; every call is recorded in `calls`."""

    api_url = "https://api.github.com"

    def __init__(self, routes: dict[tuple[str, str], Any] | None = None) -> None:
        self.routes = dict(routes or {})
        self.calls: list[tuple[str, str, Any]] = []
        self.bot_id: int | None = 77
        self.company_app: str | None = "dfx-agent"
        self.graphql: Any = ({"repository": None}, [])
        self.cache_key = "key"
        self.cache = ResponseCache()

    def _found(self, key: tuple[str, str]) -> Any:
        found = self.routes.get(key)
        if isinstance(found, list) and found and found[0] is ANSWERS:
            found = found[1].pop(0) if len(found[1]) > 1 else found[1][0]  # answers in turn, the last one stays
        if isinstance(found, BaseException):
            raise found
        return found

    async def request(self, method: str, path: str, *, body: Any = None, params: Any = None, **_: Any) -> Answer:
        self.calls.append((method, path, body if body is not None else params))
        if (method, path) not in self.routes:
            raise GitHubError("not_found", status=404)
        return Answer(self._found((method, path)))

    async def items(self, path: str, *, key: str | None = None, max_pages: int = 100) -> list[Any]:
        self.calls.append(("ITEMS", path, key))
        return list(self._found(("ITEMS", path)) or [])

    async def graphql_read(self, query: str, variables: Any) -> Any:
        self.calls.append(("GRAPHQL", query, variables))
        if isinstance(self.graphql, BaseException):
            raise self.graphql
        return self.graphql

    def posted(self) -> list[Any]:
        return [body for method, _path, body in self.calls if method == "POST"]


def pull(
    *, state: str = "open", draft: bool = False, mergeable: Any = True, base: str = "develop", fork: bool = False
) -> dict[str, Any]:
    head_repo = {"full_name": "someone/app" if fork else REPO}
    return {
        "state": state,
        "merged": False,
        "draft": draft,
        "mergeable": mergeable,
        "head": {"sha": HEAD, "ref": "feature-x", "repo": head_repo},
        "base": {"ref": base, "repo": {"full_name": REPO}},
    }


def run(name: str, conclusion: str | None = "success", status: str = "completed") -> dict[str, Any]:
    return {"name": name, "status": status, "conclusion": conclusion}


def routes_of(
    data: dict[str, Any],
    runs: list[dict[str, Any]],
    statuses: list[dict[str, Any]] | None = None,
    *,
    rules: list[Any] | None = None,
    sharing: list[Any] | None = None,
    files: list[Any] | None = None,
    creator: str = GUARD,
) -> dict[tuple[str, str], Any]:
    base = data["base"]["ref"]
    posted = [{**status, "creator": {"login": creator}} for status in statuses or []]
    return {
        ("ITEMS", f"/repos/{REPO}/commits/{HEAD}/statuses"): posted,
        ("ITEMS", f"/repos/{REPO}/pulls/5/files"): files or [{"filename": "src/app.py"}],
        ("GET", f"/repos/{REPO}/pulls/5"): data,
        ("ITEMS", f"/repos/{REPO}/commits/{HEAD}/check-runs"): runs,
        ("GET", f"/repos/{REPO}/commits/{HEAD}/status"): {"sha": HEAD, "statuses": statuses or []},
        ("ITEMS", f"/repos/{REPO}/rules/branches/{base}"): rules or [],
        ("ITEMS", f"/repos/{REPO}/commits/{HEAD}/pulls"): sharing or [listed(5)],
    }


def listed(number: Any, state: str = "open", head: str = HEAD) -> dict[str, Any]:
    return {"number": number, "state": state, "head": {"sha": head}}


def facts(**changes: Any) -> approval_gate.Facts:
    base = approval_gate.Facts(
        repo=REPO,
        number=5,
        open=True,
        draft=False,
        head_sha=HEAD,
        head_ref="feature-x",
        base_ref="develop",
        mergeable=True,
        checks="success",
        report_ok=True,
        head_repo=REPO,
    )
    return replace(base, **changes)


# --- the verdict ---------------------------------------------------------------------------------------------------


def test_every_condition_met_approves_and_releases() -> None:
    decision = approval_gate.evaluate(RULE, facts())
    assert (decision.approve, decision.reasons, decision.release_runs, decision.merge) == (True, (), True, "agent")
    assert decision.conclusion == "success"


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"open": False}, approval_gate.CLOSED),
        ({"draft": True}, approval_gate.DRAFT),
        ({"shared": True}, approval_gate.SHARED),
        ({"ci_changed": True}, approval_gate.CI_CHANGED),
        ({"ci_changed": None}, approval_gate.FILES_UNREAD),
        ({"base_ref": "release"}, "the base release is no base of the approval policy"),
        ({"base_ref": "main", "head_ref": "develop"}, "the release rule does not allow develop -> main"),
        (
            {"base_ref": "staging", "head_ref": "develop", "same_repo": False},
            "the release rule does not allow develop from a fork -> staging",
        ),
        ({"mergeable": False}, approval_gate.CONFLICT),
        ({"mergeable": None}, approval_gate.UNSETTLED),
        ({"checks": "none"}, approval_gate.NO_CHECKS),
        ({"checks": "pending"}, approval_gate.RUNNING),
        ({"truncated": True}, approval_gate.TRUNCATED),
        ({"missing": (A38,)}, f"required check missing on the head: {A38}"),
        ({"checks": "failure", "failing": ("build", "test")}, "CI on the head is not green: build, test"),
        ({"checks": "failure"}, "CI on the head is not green: a check"),
        ({"review_reasons": ("review completion comment missing",)}, "review: review completion comment missing"),
        ({"review_reasons": (approval_gate.SECOND_REVIEW_MISSING,)}, "review: second review comment missing"),
    ],
)
def test_each_open_condition_refuses_with_its_reason(changes: dict[str, Any], reason: str) -> None:
    decision = approval_gate.evaluate(RULE, facts(**changes))
    assert decision.approve is False
    assert decision.conclusion == "failure"
    assert reason in decision.reasons


def test_held_runs_need_the_report_gate_and_the_full_review_rule() -> None:
    """The guard's own rule (docs/a38-guard.md, step 5): an accepted report and the reviews the Ready rule asks."""
    assert approval_gate.evaluate(RULE, facts()).release_runs
    assert not approval_gate.evaluate(RULE, facts(report_ok=False)).release_runs
    second = (approval_gate.SECOND_REVIEW_MISSING,)
    assert not approval_gate.evaluate(RULE, facts(review_reasons=second)).release_runs
    assert approval_gate.evaluate(RULE, facts(review_reasons=second, waiver=True)).release_runs
    assert not approval_gate.evaluate(RULE, facts(review_reasons=("review completion comment missing",))).release_runs
    assert approval_gate.evaluate(
        RULE, facts(base_ref="staging", head_ref="develop", review_reasons=second)
    ).release_runs
    assert not approval_gate.evaluate(RULE, facts(open=False)).release_runs
    assert not approval_gate.evaluate(RULE, facts(shared=True)).release_runs
    assert not approval_gate.evaluate(RULE, facts(ci_changed=True)).release_runs
    assert not approval_gate.evaluate(RULE, facts(ci_changed=None)).release_runs
    assert not approval_gate.evaluate(RULE, facts(base_ref="main", head_ref="feature-x")).release_runs
    off = replace(POLICY.rule, release_held_runs=False)
    assert not approval_gate.evaluate(off, facts()).release_runs
    # on in the shipped policy since the hub-only merge (2026-12-18); `judge` scopes it to `a38.guard_removed`
    assert approval_gate.evaluate(POLICY.rule, facts()).release_runs


def test_the_owner_waiver_lifts_only_review_2() -> None:
    lifted = approval_gate.evaluate(RULE, facts(review_reasons=(approval_gate.SECOND_REVIEW_MISSING,), waiver=True))
    assert lifted.approve
    kept = approval_gate.evaluate(RULE, facts(review_reasons=("blocking second run",), waiver=True))
    assert kept.reasons == ("review: blocking second run",)
    # in the gate's own A38 assessment as well: only the Review 2 reason goes, every other A38 reason stays
    inline = approval_gate.evaluate(
        RULE, facts(a38_reasons=(approval_gate.SECOND_REVIEW_MISSING, "author report missing"), waiver=True)
    )
    assert inline.reasons == ("A38: author report missing",)
    unwaived = approval_gate.evaluate(RULE, facts(a38_reasons=(approval_gate.SECOND_REVIEW_MISSING,)))
    assert unwaived.reasons == (f"A38: {approval_gate.SECOND_REVIEW_MISSING}",)


def test_a_release_base_asks_no_reviews_and_main_names_a_person() -> None:
    staging = approval_gate.evaluate(
        RULE, facts(base_ref="staging", head_ref="develop", review_reasons=("review completion comment missing",))
    )
    assert staging.approve
    assert staging.merge == "agent"
    main = approval_gate.evaluate(RULE, facts(base_ref="main", head_ref="staging"))
    assert main.approve
    assert main.merge == "human"
    # who merges is no fact of the code: the check run on GitHub does not name it
    assert "merges" not in approval_gate.summary(main, HEAD)[1]


def test_reasons_are_bounded() -> None:
    many = tuple(f"reason {index}" for index in range(40))
    decision = approval_gate.evaluate(RULE, facts(review_reasons=many))
    assert len(decision.reasons) == approval_gate.MAX_REASONS


def test_the_summary_names_the_head_and_is_bounded() -> None:
    approved = approval_gate.summary(approval_gate.evaluate(RULE, facts()), HEAD)
    assert approved[0] == f"Approved by agent.dfx.swiss for {HEAD[:12]}"
    refused = approval_gate.Decision(False, ("x" * 5000,), False, None)
    title, text = approval_gate.summary(refused, HEAD)
    assert title.startswith("Not approved for")
    assert len(text) == approval_gate.SUMMARY_LIMIT
    assert text.endswith("...")


# --- the guard's interface on the App client ------------------------------------------------------------------------


def test_the_guard_interface_answers_on_the_app_client() -> None:
    async def main() -> None:
        client = FakeClient({("GET", "/repos/x/y"): {"ok": 1}, ("ITEMS", "/repos/x/y/issues/1/comments"): [{"id": 1}]})
        api = approval_gate.GateApi(client, asyncio.get_running_loop())  # type: ignore[arg-type]
        assert await asyncio.to_thread(api.get_json, "https://api.github.com/repos/x/y") == {"ok": 1}
        with pytest.raises(GuardError, match="HTTP 404"):
            await asyncio.to_thread(api.get_json, "/repos/x/z")
        assert await asyncio.to_thread(api.get_optional, "/repos/x/z") == (404, None)
        client.routes[("GET", "/repos/x/denied")] = GitHubError("forbidden", status=403)
        with pytest.raises(GuardError, match="denied"):
            await asyncio.to_thread(api.get_optional, "/repos/x/denied")
        assert await asyncio.to_thread(api.paginate, "/repos/x/y/issues/1/comments") == [{"id": 1}]
        assert api.resolve_own_user() == (77, "dfx-agent[bot]")
        client.bot_id = None
        with pytest.raises(GuardError, match="identity unavailable"):
            api.resolve_own_user()

        body = {"query": "query { x }", "variables": {"n": 1}}
        client.graphql = ({"x": 1}, [])
        assert await asyncio.to_thread(api.request, "POST", "/graphql", body=body) == (200, {"data": {"x": 1}}, {})
        client.graphql = ({"x": 1}, [{"type": "NOT_FOUND"}])
        found = await asyncio.to_thread(api.request, "POST", "https://api.github.com/graphql", body=body)
        assert found == (200, {"data": {"x": 1}, "errors": [{"type": "NOT_FOUND"}]}, {})
        assert await asyncio.to_thread(api.request, "POST", "/graphql", body={"query": 1}) == (422, None, {})
        client.graphql = GitHubError("forbidden", status=403)
        assert await asyncio.to_thread(api.request, "POST", "/graphql", body=body) == (403, None, {})
        client.graphql = GitHubError("invalid_response")
        with pytest.raises(GuardError, match="invalid_response"):
            await asyncio.to_thread(api.request, "POST", "/graphql", body=body)

    asyncio.run(main())


# --- the owner's waiver and the guard's review rule -----------------------------------------------------------------


WAIVING = replace(RULE, waiver_accounts=frozenset({42}))


def comment(account: Any, body: Any) -> dict[str, Any]:
    return {"user": {"id": account}, "body": body}


def test_the_waiver_needs_a_listed_account_the_prefix_and_the_head_commit() -> None:
    good = comment(42, f"\n  Ohne Review 2: {HEAD[:7]} release fix\nmore")
    assert approval_gate.waived(WAIVING, [good], HEAD)
    assert approval_gate.waived(WAIVING, [comment(42, f"ohne review 2: {HEAD.upper()}")], HEAD)
    assert not approval_gate.waived(RULE, [good], HEAD)  # no account listed: no waiver
    assert not approval_gate.waived(WAIVING, [good], OTHER)  # a line for another head
    refused = [
        comment(43, f"ohne review 2: {HEAD}"),
        comment(True, f"ohne review 2: {HEAD}"),
        comment(42, None),
        comment(42, "   "),
        comment(42, f"please: ohne review 2: {HEAD}"),
        comment(42, "ohne review 2:"),
        comment(42, f"ohne review 2: {HEAD[:6]}"),
        {"user": None, "body": f"ohne review 2: {HEAD}"},
    ]
    assert not approval_gate.waived(WAIVING, refused, HEAD)


def guard_helpers(
    monkeypatch: pytest.MonkeyPatch, *, reasons: list[str], fail: BaseException | None = None
) -> list[Any]:
    seen: list[Any] = []
    snap = SimpleNamespace(head_sha=HEAD, base_sha=OTHER, author_id=5, author_login="someone", review_base_sha="")

    def fetch(api: Any, repo: str, number: int) -> Any:
        if fail is not None:
            raise fail
        return snap

    monkeypatch.setattr(a38_guard, "fetch_pull", fetch)
    monkeypatch.setattr(a38_guard, "resolve_trusted_guard_config", lambda api, s: SimpleNamespace(config={}))
    monkeypatch.setattr(
        a38_guard, "collect_comments", lambda api, repo, number: [comment(42, f"ohne review 2: {HEAD}")]
    )
    monkeypatch.setattr(readme_only, "pull_markdown_and_guard_docs", lambda api, repo, number: (False, False))
    monkeypatch.setattr(pr_guard_config, "one_review_for", lambda config, login: False)

    def gate(api: Any, **kwargs: Any) -> tuple[bool, list[str]]:
        seen.append(kwargs)
        return not reasons, list(reasons)

    monkeypatch.setattr(a38_review, "evaluate_review_gate", gate)
    return seen


def test_the_review_rule_is_the_guards_and_any_failure_of_it_never_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = guard_helpers(monkeypatch, reasons=[approval_gate.SECOND_REVIEW_MISSING])
    api: Any = object()
    assert approval_gate.reviews_sync(api, WAIVING, REPO, 5) == ((approval_gate.SECOND_REVIEW_MISSING,), True, HEAD)
    assert seen[0]["head"] == HEAD
    assert seen[0]["base_sha"] == OTHER
    assert seen[0]["rules_base_sha"] == OTHER
    assert seen[0]["one_review_author"] is False
    guard_helpers(monkeypatch, reasons=[], fail=GuardError("pull request unavailable"))
    assert approval_gate.reviews_sync(api, WAIVING, REPO, 5) == (
        ("review rule unreadable: GuardError: pull request unavailable",),
        False,
        None,
    )
    guard_helpers(monkeypatch, reasons=[], fail=KeyError("head"))
    assert approval_gate.reviews_sync(api, WAIVING, REPO, 5)[0][0].startswith("review rule unreadable: KeyError")
    error = GitHubError("rate_limited", status=403, retryable=True)
    guard_helpers(monkeypatch, reasons=[], fail=Transient(error))
    with pytest.raises(Transient):
        approval_gate.reviews_sync(api, WAIVING, REPO, 5)


# --- facts, publication, withdrawal, release ------------------------------------------------------------------------


def test_facts_read_required_checks_forks_and_shared_heads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approval_gate, "reviews_sync", lambda api, rule, repo, number, current: (("x",), False, HEAD))
    rules = [
        {"type": "pull_request", "parameters": {}},
        {
            "type": "required_status_checks",
            "parameters": {
                "required_status_checks": [
                    {"context": "build"},
                    {"context": "agent/approval"},
                    {"context": "build"},
                    {"context": 7},
                    {"context": "e2e"},
                ]
            },
        },
        {"type": "required_status_checks", "parameters": {}},
    ]
    routes = routes_of(
        pull(mergeable="unknown", fork=True),
        [run("build"), run("agent/approval", "failure"), run("lint", "cancelled")],
        [{"context": A38, "state": "error"}, {"context": "agent/approval", "state": "error"}],
        rules=rules,
        sharing=[
            listed(5),
            listed(6),
            listed(9, head=OTHER),
            listed(7, state="closed"),
            listed(True),
            {"number": 8, "state": "open"},
        ],
    )
    client = FakeClient(routes)
    found = asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))  # type: ignore[arg-type]
    assert found.checks == "failure"
    assert found.failing == ("lint", A38, f"{A38} (error)")  # the combined status and the guard's own
    assert found.missing == ("e2e",)
    assert found.mergeable is None
    assert found.review_reasons == ("x",)
    assert found.head_ref == "feature-x"
    assert found.same_repo is False
    assert found.shared is True
    assert found.truncated is False


def test_facts_of_a_release_base_read_no_reviews_and_a_transient_failure_is_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def never(*_args: Any) -> Any:
        raise AssertionError("a release base reads no reviews")

    monkeypatch.setattr(approval_gate, "reviews_sync", never)
    data = pull(base="staging")
    data["head"]["repo"] = None  # a deleted fork
    status = [{"context": "A38 / report (staging)", "state": "success"}]
    stacked = [listed(5), listed(9, head=OTHER)]  # a pull request that only contains the head commit
    client = FakeClient(routes_of(data, [run("build")], status, sharing=stacked))
    found = asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))  # type: ignore[arg-type]
    assert (found.checks, found.review_reasons, found.base_ref, found.missing) == ("success", (), "staging", ())
    assert found.same_repo is False
    assert found.shared is False

    error = GitHubError("rate_limited", status=403, retryable=True)

    def transient(*_args: Any) -> Any:
        raise Transient(error)

    monkeypatch.setattr(approval_gate, "reviews_sync", transient)
    client = FakeClient(routes_of(pull(), [run("build")]))
    with pytest.raises(GitHubError) as raised:
        asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))  # type: ignore[arg-type]
    assert raised.value is error


@pytest.mark.parametrize("context", ["agent/hub", "agent/light-checks"])
@pytest.mark.parametrize("state", ["pending", "failure", "error"])
def test_the_hub_s_explaining_status_never_turns_the_gate_red(
    monkeypatch: pytest.MonkeyPatch, state: str, context: str
) -> None:
    """ADR-1661 step 5, ADR-2915: the hub's statuses explain the head; the gate counts them neither as failing nor
    pending."""
    monkeypatch.setattr(approval_gate, "reviews_sync", lambda api, rule, repo, number, current: ((), False, HEAD))
    statuses = [{"context": A38, "state": "success"}, {"context": context, "state": state}]
    client = FakeClient(routes_of(pull(), [run("build")], statuses))
    found = asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))  # type: ignore[arg-type]
    assert (found.checks, found.failing) == ("success", ())


def test_facts_of_a_list_of_checks_read_only_in_part_are_marked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approval_gate, "reviews_sync", lambda api, rule, repo, number, current: ((), False, HEAD))
    many = [run(f"job {index}") for index in range(1001)] + [run(A38)]
    client = FakeClient(routes_of(pull(), many))
    found = asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))  # type: ignore[arg-type]
    assert found.truncated is True
    assert approval_gate.TRUNCATED in approval_gate.evaluate(RULE, found).reasons


def test_a_commit_with_more_statuses_than_listed_is_marked(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub's combined status lists a page of contexts; a red one beyond it must not leave the head green."""
    monkeypatch.setattr(approval_gate, "reviews_sync", lambda api, rule, repo, number, current: ((), False, HEAD))
    routes = routes_of(pull(), [run("build")], [{"context": A38, "state": "success"}])
    routes[("GET", f"/repos/{REPO}/commits/{HEAD}/status")] = {
        "sha": HEAD,
        "total_count": 101,
        "statuses": [{"context": A38, "state": "success"}],
    }
    client: Any = FakeClient(routes)
    found = asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))
    assert found.truncated is True
    assert ("GET", f"/repos/{REPO}/commits/{HEAD}/status", {"per_page": 100}) in client.calls


def test_facts_of_a_head_that_moved_while_they_were_read_count_for_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    status = [{"context": A38, "state": "success"}]
    moved = pull()
    moved["head"] = {**moved["head"], "sha": OTHER}
    # the pull request moves between the first read and the read after the facts
    monkeypatch.setattr(approval_gate, "reviews_sync", lambda api, rule, repo, number, current: ((), False, HEAD))
    routes = routes_of(pull(), [run("build")], status)
    routes[("GET", f"/repos/{REPO}/pulls/5")] = [ANSWERS, [pull(), moved]]
    client: Any = FakeClient(routes)
    with pytest.raises(approval_gate.HeadMoved):
        asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))
    # its base moves meanwhile: the rule, the checks and the reviews were read for the base before
    retargeted = pull()
    retargeted["base"] = {**retargeted["base"], "ref": "another"}
    routes[("GET", f"/repos/{REPO}/pulls/5")] = [ANSWERS, [pull(), retargeted]]
    client = FakeClient(routes)
    with pytest.raises(approval_gate.HeadMoved):
        asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))
    # the guard judged another head than the commit whose checks were read
    monkeypatch.setattr(approval_gate, "reviews_sync", lambda api, rule, repo, number, current: ((), False, OTHER))
    client = FakeClient(routes_of(pull(), [run("build")], status))
    with pytest.raises(approval_gate.HeadMoved):
        asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))
    # a guard that could not read any head gives its reason and no head: the facts stay the commit's
    monkeypatch.setattr(
        approval_gate, "reviews_sync", lambda api, rule, repo, number, current: (("unreadable",), False, None)
    )
    client = FakeClient(routes_of(pull(), [run("build")], status))
    found = asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))
    assert found.review_reasons == ("unreadable",)


@pytest.mark.parametrize("moved", [("head", "sha", OTHER), ("base", "ref", "another")])
@pytest.mark.parametrize("inline", [False, True])
def test_a_head_or_base_that_is_back_after_the_guard_read_another_one_counts_for_nothing(
    monkeypatch: pytest.MonkeyPatch, inline: bool, moved: tuple[str, str, str]
) -> None:
    """Moved from A to B and back to A, the first and the last read of the gate name A: what the guard read of B in
    between (its review rule, or its own assessment) must not count for A, and neither does the guard's failure after
    that read - the double answers none of its further reads."""
    side, key, value = moved
    there = pull()
    there[side] = {**there[side], key: value}
    path = f"/repos/{REPO}/pulls/5"
    asked: list[str] = []
    name = "assess_sync" if inline else "reviews_sync"
    real = getattr(approval_gate, name)

    def guard(*args: Any, **named: Any) -> Any:
        asked.append(name)
        return real(*args, **named)

    if inline:  # the review rule read A: the guard's own assessment is the read of B
        monkeypatch.setattr(approval_gate, "reviews_sync", lambda api, rule, repo, number, current: ((), False, HEAD))
    monkeypatch.setattr(approval_gate, name, guard)
    routes = routes_of(pull(), [run("build")], [{"context": A38, "state": "success"}])
    routes[("GET", path)] = [ANSWERS, [pull(), there, pull()]]
    client: Any = FakeClient(routes)
    with pytest.raises(approval_gate.HeadMoved):
        asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS, inline=inline))
    assert asked == [name]
    assert [called for _method, called, _ in client.calls].count(path) == 2  # the guard's read ended the round


@pytest.mark.parametrize("ref", [None, 7, ""])
def test_a_pull_request_without_a_base_branch_is_an_invalid_answer(ref: object) -> None:
    """Never the branch its text would name (`None`, `7`)."""
    nowhere = pull()
    nowhere["base"] = {**nowhere["base"], "ref": ref}
    client: Any = FakeClient(routes_of(nowhere, [run("build")], []))
    with pytest.raises(GitHubError) as raised:
        asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))
    assert raised.value.kind == "invalid_response"


def test_the_guards_own_assessment_is_made_read_only_and_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    monkeypatch.setenv(a38_guard.ATTRIBUTION_PATTERNS_ENV, "before")
    current = SimpleNamespace(head_sha=HEAD, base_sha=OTHER)
    monkeypatch.setattr(approval_gate, "current_pull", lambda api, repo, number: current)

    def assessed(result: Any) -> Any:
        def assess(api: Any, repo: str, number: int, *, dry_run: bool, pull: Any, runtime_revision: str) -> Any:
            # judged against the current base (`current_pull`, tested on its own); the revision only fills links
            assert (pull, runtime_revision) == (current, OTHER)
            calls.append((dry_run, os.environ.get(a38_guard.ATTRIBUTION_PATTERNS_ENV)))
            if isinstance(result, BaseException):
                raise result
            return result

        return assess

    api: Any = object()
    passing = SimpleNamespace(ok=True, status="pass", reasons=[], head_sha=HEAD)
    monkeypatch.setattr(a38_guard, "assess_pull", assessed(passing))
    assert approval_gate.assess_sync(api, REPO, 5, PATTERNS) == ((), HEAD)
    failing = SimpleNamespace(ok=False, status="fail", reasons=["author report missing"], head_sha=HEAD)
    monkeypatch.setattr(a38_guard, "assess_pull", assessed(failing))
    assert approval_gate.assess_sync(api, REPO, 5, PATTERNS) == (("author report missing",), HEAD)
    silent = SimpleNamespace(ok=False, status="error", reasons=[], head_sha="")
    monkeypatch.setattr(a38_guard, "assess_pull", assessed(silent))
    assert approval_gate.assess_sync(api, REPO, 5, PATTERNS) == (("status error",), None)
    # only Review 2 named, the report gate failed without a reason: a reason of its own, which no waiver lifts
    second = approval_gate.SECOND_REVIEW_MISSING
    unnamed = SimpleNamespace(ok=False, status="fail", reasons=[second], head_sha=HEAD, report_gate_ok=False)
    monkeypatch.setattr(a38_guard, "assess_pull", assessed(unnamed))
    assert approval_gate.assess_sync(api, REPO, 5, PATTERNS) == (
        (second, f"{approval_gate.REPORT_GATE_UNNAMED}: status fail"),
        HEAD,
    )
    named = SimpleNamespace(ok=False, status="fail", reasons=[second], head_sha=HEAD, report_gate_ok=True)
    monkeypatch.setattr(a38_guard, "assess_pull", assessed(named))
    assert approval_gate.assess_sync(api, REPO, 5, PATTERNS) == ((second,), HEAD)
    monkeypatch.setattr(a38_guard, "assess_pull", assessed(GuardError("policy unreadable")))
    assert approval_gate.assess_sync(api, REPO, 5, PATTERNS) == (
        ("assessment unreadable: GuardError: policy unreadable",),
        None,
    )
    monkeypatch.setattr(a38_guard, "assess_pull", assessed(Transient(GitHubError("rate_limited", retryable=True))))
    with pytest.raises(Transient):
        approval_gate.assess_sync(api, REPO, 5, PATTERNS)
    assert set(calls) == {(True, PATTERNS)}  # never a write; the guard saw the repository's patterns
    assert os.environ[a38_guard.ATTRIBUTION_PATTERNS_ENV] == "before"  # and the process's value is back
    monkeypatch.delenv(a38_guard.ATTRIBUTION_PATTERNS_ENV)
    monkeypatch.setattr(a38_guard, "assess_pull", assessed(passing))
    assert approval_gate.assess_sync(api, REPO, 5, None) == ((), HEAD)
    assert calls[-1] == (True, "")  # no patterns: the guard's scan fails closed
    assert a38_guard.ATTRIBUTION_PATTERNS_ENV not in os.environ


def test_the_patterns_are_the_trusted_ones_with_the_repositorys_variable_else_the_organizations() -> None:
    repo_path = f"/repos/{REPO}/actions/variables/{approval_gate.PATTERNS_VARIABLE}"
    org_path = f"/orgs/DFXswiss/actions/variables/{approval_gate.PATTERNS_VARIABLE}"
    own_value = json.dumps(
        {"tool_tokens": ["own"], "session_headers": ["Own-Session"], "noreply_emails": ["o@x.example"]}
    )
    org_value = json.dumps(
        {"tool_tokens": ["org"], "session_headers": ["Org-Session"], "noreply_emails": ["g@x.example"]}
    )
    absent = GitHubError("not_found", status=404)
    denied = GitHubError("forbidden", status=403)
    trusted = attribution.TRUSTED_PATTERNS
    verified = trusted.version

    def patterns(routes: dict[tuple[str, str], Any], covered: str | None = None) -> attribution.Patterns:
        fake: Any = FakeClient(routes)
        return asyncio.run(approval_gate.patterns_of(fake, REPO, covered))

    # the repository's variable wins, as `vars.` in a workflow; the organization's is then not read
    own = {("GET", repo_path): {"name": "x", "value": own_value}, ("GET", org_path): denied}
    assert patterns(own) == attribution.merged(own_value)
    assert patterns({("GET", repo_path): absent, ("GET", org_path): {"value": org_value}}) == attribution.merged(
        org_value
    )
    # both verified absent (404): the trusted patterns alone pass
    assert patterns({("GET", repo_path): absent, ("GET", org_path): absent}) == trusted
    # the organization's variable may exist but cannot be read: fail closed without the policy's acknowledgement
    hidden = {("GET", repo_path): absent, ("GET", org_path): denied}
    found = patterns(hidden)
    assert (found.value, found.unverifiable) == (
        trusted.value,
        f"{approval_gate.UNVERIFIABLE}: the organization variable {approval_gate.PATTERNS_VARIABLE} answered 403; "
        "no a38.attribution covers it",
    )
    assert found.version != verified
    acknowledged = patterns(hidden, verified)
    assert (acknowledged.value, acknowledged.unverifiable) == (trusted.value, "")
    assert acknowledged.version not in (verified, found.version)  # its own state, never the trusted set's digest
    stale = patterns(hidden, "0" * 64)  # verified for another trusted set: the question is open again
    assert stale.unverifiable.endswith("; a38.attribution names another trusted set")
    # a 401 says nothing about the variable: never covered by the acknowledgement, which is about a 403
    unauthorized_org = {("GET", repo_path): absent, ("GET", org_path): GitHubError("unauthorized", status=401)}
    for covered in (verified, "0" * 64):
        assert patterns(unauthorized_org, covered).unverifiable == (
            f"{approval_gate.UNVERIFIABLE}: the organization variable {approval_gate.PATTERNS_VARIABLE} answered 401; "
            "a38.attribution covers a 403 only"
        )
    assert patterns(unauthorized_org).unverifiable.endswith("answered 401; no a38.attribution covers it")
    # the repository's own variable is never covered by an acknowledgement of the organization's
    for code in (denied, GitHubError("unauthorized", status=401)):
        found = patterns({("GET", repo_path): code, ("GET", org_path): absent}, verified)
        assert found.unverifiable.startswith(f"{approval_gate.UNVERIFIABLE}: the repository variable")
    odd = patterns({("GET", repo_path): absent, ("GET", org_path): {"value": 3}}, verified)
    assert odd.unverifiable.endswith("answered without a value")
    # a readable variable is used even with an acknowledgement; an invalid one is handed on as it is
    assert patterns({("GET", repo_path): {"value": "repo"}}, verified).value == "repo"
    for transient in (GitHubError("server_error", status=502, retryable=True), GitHubError("rate_limited", status=403)):
        with pytest.raises(GitHubError):
            patterns({("GET", repo_path): absent, ("GET", org_path): transient}, verified)


def test_an_inline_assessment_scans_with_the_trusted_patterns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approval_gate, "reviews_sync", lambda api, rule, repo, number, current: ((), False, HEAD))
    seen: list[str | None] = []

    def assess(api: Any, repo: str, number: int, patterns: str | None, local_ci: Any = None) -> Any:
        assert local_ci is None  # no hub connection: the comments decide
        seen.append(patterns)
        return (), HEAD

    monkeypatch.setattr(approval_gate, "assess_sync", assess)
    client: Any = FakeClient(routes_of(pull(), [run("build")]))  # no variable readable
    found = asyncio.run(
        approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS, inline=True)
    )
    assert seen == [attribution.TRUSTED_PATTERNS.value]
    assert found.a38_reasons == ()
    client = FakeClient(routes_of(pull(), [run("build")], [{"context": A38, "state": "success"}]))
    asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))
    assert seen == [attribution.TRUSTED_PATTERNS.value]  # no assessment of its own, no patterns read
    assert not [path for _method, path, _ in client.calls if "/actions/variables/" in path]
    # the organization's variable cannot be read: its reason joins the assessment's, the head is never approved
    routes = routes_of(pull(), [run("build")])
    routes[("GET", f"/orgs/DFXswiss/actions/variables/{approval_gate.PATTERNS_VARIABLE}")] = GitHubError(
        "forbidden", status=403
    )

    def inline(covered: str | None) -> approval_gate.Facts:
        fake: Any = FakeClient(routes)
        return asyncio.run(
            approval_gate.read_facts(
                fake,
                RULE,
                REPO,
                5,
                "agent/approval",
                accounts=ACCOUNTS,
                inline=True,
                guard_removed=True,
                covered=covered,
            )
        )

    found = inline(None)
    (reason,) = found.a38_reasons
    assert reason.startswith(approval_gate.UNVERIFIABLE)
    assert found.report_ok is False
    assert not approval_gate.evaluate(RULE, found).approve
    assert approval_gate.evaluate(RULE, inline(attribution.TRUSTED_PATTERNS.version)).approve
    assert not approval_gate.evaluate(RULE, inline("0" * 64)).approve


def _sweep_of(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    """A gate at 10'000 s whose `judge` only records the numbers, and a sweep of `REPO` on a fake client with the
    open pull requests 5 and 6 and no other route: the judged numbers and the client's calls."""
    judged: list[int] = []

    async def judge(client: Any, gate: Any, policy: Any, rule: Any, *, repo: str, number: int, context: Any) -> Any:
        judged.append(number)
        return approval_gate.Decision(True, (), False, "agent")

    monkeypatch.setattr(approval_gate, "judge", judge)
    context = round_context()
    gate = approval_gate.gate_for(context)
    gate.clock = lambda: 10_000.0
    routes: dict[tuple[str, str], Any] = {
        ("GET", f"/repos/{REPO}"): {"default_branch": "develop"},
        ("ITEMS", f"/repos/{REPO}/pulls"): [listed(5), listed(6)],
    }

    def sweep() -> tuple[list[int], list[tuple[str, str, Any]]]:
        judged.clear()
        fake: Any = FakeClient(routes)
        asyncio.run(approval_gate.judge_repo(context, fake, POLICY, REPO, numbers=set(), commits=set(), sweep=True))
        return sorted(judged), fake.calls

    return gate, sweep


def test_the_sweep_reads_no_attribution_variable_and_rejudges_after_rejudge_s(monkeypatch: pytest.MonkeyPatch) -> None:
    """KONZEPT E-93: the sweep reads only the list of open pull requests, never a variable, and keeps no version of
    the patterns; a change of them is noticed at the next judgment an event starts or after `REJUDGE_S`: the sweep
    judges a head not judged yet, another head, or a verdict older than `REJUDGE_S`, nothing else."""
    gate, sweep = _sweep_of(monkeypatch)
    gate.judged[(REPO.lower(), 5)] = (HEAD, 9_900.0)
    gate.judged[(REPO.lower(), 6)] = (HEAD, 10_000.0 - approval_gate.REJUDGE_S)
    judged, calls = sweep()
    assert judged == [6]  # only the verdict older than `REJUDGE_S`; 5 is left within it
    assert not [path for _method, path, _ in calls if "/actions/variables/" in path]
    gate.judged[(REPO.lower(), 6)] = (HEAD, 9_950.0)
    assert sweep()[0] == []  # both judged lately on their head: left until `REJUDGE_S`
    gate.judged[(REPO.lower(), 5)] = (OTHER, 9_990.0)  # judged lately, but on another head
    assert sweep()[0] == [5]
    gate.judged.clear()
    assert sweep()[0] == [5, 6]  # never judged: judged


def test_the_guards_status_counts_only_from_the_guards_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approval_gate, "reviews_sync", lambda api, rule, repo, number, current: ((), False, HEAD))
    status = [{"context": A38, "state": "success"}]
    forged: Any = FakeClient(routes_of(pull(), [run("build")], status, creator="someone"))
    found = asyncio.run(approval_gate.read_facts(forged, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))
    assert found.missing == (A38,)
    assert found.report_ok is False
    routes = routes_of(pull(), [run("build")], status)
    # the guard said failure; a newer success of somebody else is what the combined status shows
    routes[("ITEMS", f"/repos/{REPO}/commits/{HEAD}/statuses")] = [
        {"context": A38, "state": "success", "creator": {"login": "someone"}},
        {"context": A38, "state": "failure", "creator": {"login": GUARD}},
        {"context": A38, "state": "success", "creator": {"login": GUARD}},  # older
    ]
    hidden: Any = FakeClient(routes)
    found = asyncio.run(approval_gate.read_facts(hidden, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))
    assert found.checks == "failure"
    assert f"{A38} (failure)" in found.failing
    assert found.report_ok is False
    good: Any = FakeClient(routes_of(pull(), [run("build")], status))
    found = asyncio.run(approval_gate.read_facts(good, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))
    assert (found.missing, found.report_ok, found.checks) == ((), True, "success")


def test_facts_of_an_inline_repository_carry_the_assessment_and_a_removed_guard_is_not_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(approval_gate, "reviews_sync", lambda api, rule, repo, number, current: ((), False, HEAD))
    monkeypatch.setattr(
        approval_gate, "assess_sync", lambda api, repo, number, patterns: (("author report missing",), HEAD)
    )
    client: Any = FakeClient(routes_of(pull(), [run("build")]))  # no guard status any more
    found = asyncio.run(
        approval_gate.read_facts(
            client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS, inline=True, guard_removed=True
        )
    )
    assert found.missing == ()
    assert found.a38_reasons == ("author report missing",)
    assert approval_gate.evaluate(RULE, found).reasons == ("A38: author report missing",)
    client = FakeClient(routes_of(pull(), [run("build")]))
    found = asyncio.run(
        approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS, inline=True)
    )
    assert found.missing == (A38,)  # inline alone keeps the guard's status required: both judge until the removal
    monkeypatch.setattr(approval_gate, "assess_sync", lambda api, repo, number, patterns: ((), OTHER))
    client = FakeClient(routes_of(pull(), [run("build")]))
    with pytest.raises(approval_gate.HeadMoved):
        asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS, inline=True))
    monkeypatch.setattr(approval_gate, "assess_sync", lambda api, repo, number, patterns: (("unreadable",), None))
    client = FakeClient(routes_of(pull(), [run("build")]))
    found = asyncio.run(
        approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS, inline=True)
    )
    assert found.a38_reasons == ("unreadable",)
    error = GitHubError("rate_limited", status=403, retryable=True)

    def transient(*_args: Any) -> Any:
        raise Transient(error)

    monkeypatch.setattr(approval_gate, "assess_sync", transient)
    client = FakeClient(routes_of(pull(), [run("build")]))
    with pytest.raises(GitHubError) as raised:
        asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS, inline=True))
    assert raised.value is error


def test_the_guard_interface_walks_a_list_newest_first() -> None:
    async def main() -> None:
        client = FakeClient({("ITEMS", "/repos/x/y/issues/1/comments"): [{"id": 1}, {"id": 2}]})
        api = approval_gate.GateApi(client, asyncio.get_running_loop())  # type: ignore[arg-type]
        found = await asyncio.to_thread(lambda: list(api.iter_pages_newest_first("/repos/x/y/issues/1/comments")))
        assert found == [{"id": 2}, {"id": 1}]

    asyncio.run(main())


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ([{"filename": "src/app.py"}, {"filename": "README.md"}], False),
        ([{"filename": ".github/workflows/ci.yml"}], True),
        ([{"filename": ".github/actions/setup/action.yml"}], True),
        ([{"filename": "ci/old.yml", "previous_filename": ".github/workflows/old.yml"}], True),
        ([{"filename": 7}], False),
        ([{"filename": f"f{index}"} for index in range(approval_gate.MAX_FILES)], None),
    ],
)
def test_a_change_of_ci_workflows_is_found_and_a_cut_list_is_unread(files: list[Any], expected: bool | None) -> None:
    client: Any = FakeClient({("ITEMS", f"/repos/{REPO}/pulls/5/files"): files})
    assert asyncio.run(approval_gate.changes_ci(client, REPO, 5)) is expected


def test_facts_of_a_reviewed_base_read_the_workflow_change(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approval_gate, "reviews_sync", lambda api, rule, repo, number, current: ((), False, HEAD))
    workflows = [{"filename": ".github/workflows/ci.yml"}]
    status = [{"context": A38, "state": "success"}]
    client: Any = FakeClient(routes_of(pull(), [run("build")], status, files=workflows))
    found = asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))
    assert found.ci_changed is True
    assert approval_gate.evaluate(RULE, found).reasons == (approval_gate.CI_CHANGED,)


def test_a_policy_check_counts_only_as_a_commit_status(monkeypatch: pytest.MonkeyPatch) -> None:
    """A workflow of the pull request can name a check run like the A38 guard's report; only its status counts."""
    monkeypatch.setattr(approval_gate, "reviews_sync", lambda api, rule, repo, number, current: ((), False, HEAD))
    named = FakeClient(routes_of(pull(), [run("build"), run(A38)]))
    found = asyncio.run(approval_gate.read_facts(named, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))  # type: ignore[arg-type]
    assert found.missing == (A38,)
    posted = FakeClient(routes_of(pull(), [run("build")], [{"context": A38, "state": "success"}]))
    found = asyncio.run(approval_gate.read_facts(posted, RULE, REPO, 5, "agent/approval", accounts=ACCOUNTS))  # type: ignore[arg-type]
    assert found.missing == ()


def test_a_verdict_is_published_once_per_head_and_again_when_it_changes() -> None:
    gate = approval_gate.Gate(clock=lambda: 100.0)
    client = FakeClient({("POST", f"/repos/{REPO}/check-runs"): {"id": 1}})
    good = approval_gate.evaluate(RULE, facts())
    assert asyncio.run(approval_gate.publish(client, gate, "agent/approval", good, facts()))  # type: ignore[arg-type]
    assert not asyncio.run(approval_gate.publish(client, gate, "agent/approval", good, facts()))  # type: ignore[arg-type]
    bad = approval_gate.evaluate(RULE, facts(checks="pending"))
    assert asyncio.run(approval_gate.publish(client, gate, "agent/approval", bad, facts()))  # type: ignore[arg-type]
    posted = client.posted()
    assert [body["conclusion"] for body in posted] == ["success", "failure"]
    assert posted[0]["name"] == "agent/approval"
    assert posted[0]["head_sha"] == HEAD
    assert posted[0]["status"] == "completed"
    assert posted[1]["output"]["summary"].startswith("- " + approval_gate.RUNNING)
    assert gate.quiet[(REPO.lower(), HEAD)] == 100.0 + approval_gate.QUIET_S


def test_a_success_is_withdrawn_when_its_pull_request_cannot_be_judged() -> None:
    gate = approval_gate.Gate()
    client = FakeClient({("POST", f"/repos/{REPO}/check-runs"): {"id": 1}})
    fake: Any = client

    def withdraw() -> bool:
        return asyncio.run(
            approval_gate.withdraw(fake, gate, "agent/approval", repo=REPO, number=5, why="server_error")
        )

    assert not withdraw()  # never judged
    gate.judged[(REPO.lower(), 5)] = (HEAD, 0.0)
    assert not withdraw()  # judged, but no success published
    good = approval_gate.evaluate(RULE, facts())
    asyncio.run(approval_gate.publish(fake, gate, "agent/approval", good, facts()))
    assert withdraw()
    last = client.posted()[-1]
    assert last["conclusion"] == "failure"
    assert last["head_sha"] == HEAD
    assert f"{approval_gate.UNREADABLE}: server_error" in last["output"]["summary"]


def held(run_id: Any, **changes: Any) -> dict[str, Any]:
    found = {
        "id": run_id,
        "path": ".github/workflows/pr.yml",
        "head_sha": HEAD,
        "run_attempt": 1,
        "event": "pull_request",
        "status": "completed",
        "conclusion": "action_required",
        "head_repository": {"full_name": REPO},
        "head_branch": "feature-x",
    }
    found.update(changes)
    return found


def test_only_initial_held_pull_request_runs_of_the_head_are_released() -> None:
    listing = f"/repos/{REPO}/actions/runs"
    runs = [
        held(1),
        held(2, head_sha=OTHER),
        held(3, run_attempt=2),
        held(4, event="push"),
        held(5, path=".github/workflows/test.yml@refs/heads/x"),
        held(6, path=None),
        held("7"),
        held(8, path=".github/workflows/other.yml@refs/pull/5/merge"),
        held(11, head_repository={"full_name": "someone/app"}),  # another fork's branch at the same commit
        held(12, head_branch="other-branch"),
        held(13, head_repository=None),
        held(9, status="in_progress", conclusion=None),  # not held, whatever the listing says
        held(10, conclusion="success"),
    ]
    client = FakeClient(
        {
            ("GET", listing): {"total_count": len(runs), "workflow_runs": runs},
            ("POST", f"/repos/{REPO}/actions/runs/1/approve"): {},
            ("POST", f"/repos/{REPO}/actions/runs/8/approve"): {},
        }
    )
    gate = approval_gate.Gate()
    rule = replace(RULE, never_release=frozenset({".github/workflows/test.yml"}))
    assert asyncio.run(approval_gate.release(client, gate, rule, facts())) == [1, 8]  # type: ignore[arg-type]
    assert asyncio.run(approval_gate.release(client, gate, rule, facts())) == []  # type: ignore[arg-type]
    assert [path for method, path, _ in client.calls if method == "POST"] == [
        f"/repos/{REPO}/actions/runs/1/approve",
        f"/repos/{REPO}/actions/runs/8/approve",
    ]
    # the filters go as parameters (a query inside the path would be replaced by the client's `per_page`)
    assert client.calls[0] == (
        "GET",
        listing,
        {"head_sha": HEAD, "status": "action_required", "event": "pull_request", "per_page": 100},
    )
    odd: Any = FakeClient({("GET", listing): {"workflow_runs": None}})
    with pytest.raises(GitHubError):
        asyncio.run(approval_gate.release(odd, gate, rule, facts()))


def test_judge_reads_releases_and_publishes_and_a_closed_pull_request_gets_no_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def read(client: Any, rule: Any, repo: str, number: int, check: str, **flags: Any) -> approval_gate.Facts:
        # the shipped policy since the hub-only merge: the gate judges A38 itself, no guard status is required
        assert flags == {"inline": True, "guard_removed": True, "accounts": ACCOUNTS, "covered": None, "context": None}
        return current

    released: list[int] = []

    async def release(client: Any, gate: Any, rule: Any, found: Any) -> list[int]:
        released.append(found.number)
        return []

    monkeypatch.setattr(approval_gate, "read_facts", read)
    monkeypatch.setattr(approval_gate, "release", release)
    client = FakeClient({("POST", f"/repos/{REPO}/check-runs"): {}})
    gate = approval_gate.Gate(clock=lambda: 50.0)
    current = facts()
    decision = asyncio.run(approval_gate.judge(client, gate, POLICY, RULE, repo=REPO, number=5))  # type: ignore[arg-type]
    assert decision.approve
    assert released == [5]
    assert gate.judged == {(REPO.lower(), 5): (HEAD, 50.0)}
    assert gate.heads[(REPO.lower(), HEAD)] == 5
    current = facts(open=False)
    asyncio.run(approval_gate.judge(client, gate, POLICY, RULE, repo=REPO, number=5))  # type: ignore[arg-type]
    assert released == [5]
    assert len(client.posted()) == 1


def test_judge_releases_held_runs_only_where_the_guard_is_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A repository whose guard still runs keeps its guard's `workflow_approval` as the only approver of its held runs:
    the gate never becomes a second one there, also with `release_held_runs` on (hub-only merge, 2026-12-18)."""
    flags_seen: list[dict[str, Any]] = []

    async def read(client: Any, rule: Any, repo: str, number: int, check: str, **flags: Any) -> approval_gate.Facts:
        flags_seen.append(flags)
        return facts()

    released: list[int] = []

    async def release(client: Any, gate: Any, rule: Any, found: Any) -> list[int]:
        released.append(found.number)
        return []

    monkeypatch.setattr(approval_gate, "read_facts", read)
    monkeypatch.setattr(approval_gate, "release", release)
    client = FakeClient({("POST", f"/repos/{REPO}/check-runs"): {}})
    guarded = replace(POLICY, a38_inline=("DFXswiss/agent",), a38_guard_removed=("DFXswiss/agent",))
    decision = asyncio.run(approval_gate.judge(client, approval_gate.Gate(), guarded, RULE, repo=REPO, number=5))  # type: ignore[arg-type]
    assert decision.release_runs  # the rule would release ...
    assert released == []  # ... but the guard of this repository still approves its held runs
    assert flags_seen[-1]["guard_removed"] is False
    asyncio.run(approval_gate.judge(client, approval_gate.Gate(), POLICY, RULE, repo=REPO, number=5))  # type: ignore[arg-type]
    assert released == [5]


@pytest.mark.parametrize(
    "repo",
    [
        "DFXswiss/agent",
        "DFXswiss/app",
        "DFXswiss/backend",
        "DFXswiss/front-api",
        "DFXswiss/wallet-api",
        "DFXswiss/packages",
        "DFXswiss/docs",
        "DFXswiss/wdk-protocol-fiat-dfx",
        "DFXswiss/agent-core",
    ],
)
def test_the_shipped_policy_judges_the_repositories_without_the_guard_inline(repo: str) -> None:
    """The repositories whose guard workflows are retired and this one: the gate makes the A38 assessment itself and
    demands no `A38 / report` status any more; another repository keeps the guard."""
    assert POLICY.a38_for(repo) == (True, True)
    assert POLICY.a38_for("DFXswiss/other") == (False, False)
    assert POLICY.rule.release_held_runs is True


def test_the_state_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approval_gate, "MAX_KEPT", 3)
    found: dict[int, None] = {}
    for key in range(5):
        approval_gate._keep(found, key, None)
    approval_gate._keep(found, 3, None)  # a key set again becomes the newest
    assert list(found) == [2, 4, 3]


# --- the repository's rule ------------------------------------------------------------------------------------------


def contents(data: Any) -> dict[str, Any]:
    return {"content": base64.b64encode(json.dumps(data).encode()).decode()}


def test_the_rule_is_the_central_one_narrowed_by_the_default_branchs_override() -> None:
    meta = {("GET", f"/repos/{REPO}"): {"default_branch": "develop"}}
    path = f"/repos/{REPO}/contents/{approval_policy.OVERRIDE_PATH}"
    rule_of = approval_gate.rule_of
    assert asyncio.run(rule_of(FakeClient(meta), POLICY, REPO)) == POLICY.rule  # type: ignore[arg-type]
    narrowed = {"schema": approval_policy.SCHEMA, "required_checks": ["A38 / report ({base})", "build"]}
    client = FakeClient({**meta, ("GET", path): contents(narrowed)})
    found = asyncio.run(rule_of(client, POLICY, REPO))  # type: ignore[arg-type]
    assert found.checks_for("develop") == (A38, "build")
    assert client.calls[-1] == ("GET", path, {"ref": "develop"})
    wider = {"schema": approval_policy.SCHEMA, "release_held_runs": {"enabled": True, "never": []}}
    held_off = replace(POLICY, rule=replace(POLICY.rule, release_held_runs=False))
    with pytest.raises(approval_policy.PolicyInvalid, match="widens"):
        asyncio.run(rule_of(FakeClient({**meta, ("GET", path): contents(wider)}), held_off, REPO))  # type: ignore[arg-type]
    for odd in ([{"name": "x"}], {"content": 1}):
        with pytest.raises(approval_policy.PolicyInvalid, match="no file"):
            asyncio.run(rule_of(FakeClient({**meta, ("GET", path): odd}), POLICY, REPO))  # type: ignore[arg-type]
    broken = {"content": base64.b64encode(b"{").decode()}
    with pytest.raises(approval_policy.PolicyInvalid, match="no JSON"):
        asyncio.run(rule_of(FakeClient({**meta, ("GET", path): broken}), POLICY, REPO))  # type: ignore[arg-type]
    failing = FakeClient({**meta, ("GET", path): GitHubError("server_error", status=502, retryable=True)})
    with pytest.raises(GitHubError):
        asyncio.run(rule_of(failing, POLICY, REPO))  # type: ignore[arg-type]
    with pytest.raises(GitHubError):
        asyncio.run(rule_of(FakeClient({("GET", f"/repos/{REPO}"): {}}), POLICY, REPO))  # type: ignore[arg-type]


# --- events, targets, identity --------------------------------------------------------------------------------------


def test_events_wake_the_gate_with_what_they_name_but_not_its_own_check() -> None:
    context = SimpleNamespace()
    gate = approval_gate.gate_for(context)
    assert gate is approval_gate.gate_for(context)
    # where the gate does not run, nothing is queued: nothing would ever take the queue
    assert not approval_gate.wake(context, {"event": "pull_request", "repo": REPO, "number": 5})
    assert gate.wanted == set()
    gate.active = True
    now = [10.0]
    gate.clock = lambda: now[0]
    gate.quiet[(REPO.lower(), OTHER)] = 20.0
    assert approval_gate.wake(context, {"event": "pull_request", "repo": REPO, "number": 5})
    assert approval_gate.wake(context, {"event": "check_suite", "repo": REPO, "head_sha": HEAD, "number": True})
    assert not approval_gate.wake(context, {"event": "check_suite", "repo": REPO, "head_sha": OTHER})  # its own
    # GitHub names the same-repository pull request in its own suite's event too: still its own
    assert not approval_gate.wake(context, {"event": "check_suite", "repo": REPO, "head_sha": OTHER, "number": 6})
    assert approval_gate.wake(context, {"event": "status", "repo": REPO, "head_sha": OTHER})  # another service's
    assert approval_gate.wake(context, {"event": "workflow_run", "repo": REPO, "head_sha": OTHER})
    assert approval_gate.wake(context, {"event": "status", "repo": REPO, "head_sha": OTHER, "number": 6})
    assert not approval_gate.wake(context, {"event": "check_run", "repo": REPO, "number": 5})
    assert not approval_gate.wake(context, {"event": "push", "repo": REPO, "number": 5})
    assert not approval_gate.wake(context, {"event": "status", "repo": "not a repo", "head_sha": HEAD})
    assert not approval_gate.wake(context, {"event": "status", "repo": REPO, "head_sha": "short"})
    now[0] = 30.0
    assert approval_gate.wake(context, {"event": "check_suite", "repo": REPO, "head_sha": OTHER})  # quiet ended
    assert gate.wanted == {(REPO, 5, None), (REPO, None, HEAD), (REPO, 6, OTHER), (REPO, None, OTHER)}
    assert gate.known == {REPO.lower(): None}
    assert gate.wake.is_set()
    # the suite events inside the window were not dropped: agent CI shares the App's suite, so they are judged once
    # the window ended
    assert gate.deferred == {(REPO, None, OTHER): 20.0, (REPO, 6, OTHER): 20.0}


def test_a_suite_event_deferred_while_the_daemon_waits_ends_that_wait() -> None:
    """The daemon may be waiting for the next sweep when the suite event arrives: the deferral wakes it, the round
    that follows finds nothing due (no request), and the next wait ends when the event is due."""

    async def main() -> None:
        context = SimpleNamespace(host=SimpleNamespace(sleep=asyncio.sleep))
        gate = approval_gate.gate_for(context)
        gate.active = True
        now = [10.0]
        gate.clock = lambda: now[0]
        gate.quiet[(REPO.lower(), OTHER)] = 40.0
        waiting = asyncio.ensure_future(events.until(context, gate.wake, approval_gate.SWEEP_S))
        await asyncio.sleep(0)
        assert not approval_gate.wake(context, {"event": "check_suite", "repo": REPO, "head_sha": OTHER})
        assert await asyncio.wait_for(waiting, 1.0) is True
        gate.wake.clear()
        assert approval_gate.targets_of(gate, POLICY, sweep=False) == ({}, {})
        assert approval_gate.pause(gate, swept=10.0) == 30.0

    asyncio.run(main())


def test_a_deferred_suite_event_is_judged_once_its_window_ended() -> None:
    gate = approval_gate.Gate()
    now = [10.0]
    gate.clock = lambda: now[0]
    gate.deferred = {(REPO, 6, OTHER): 20.0, (REPO, None, HEAD): 70.0}
    assert approval_gate.pause(gate, swept=10.0) == 10.0  # the daemon wakes when the first window ends
    assert approval_gate.targets_of(gate, POLICY, sweep=False) == ({}, {})  # nothing is due yet
    now[0] = 20.0
    numbers, _commits = approval_gate.targets_of(gate, POLICY, sweep=False)
    assert numbers == {REPO.lower(): {6}}
    assert gate.deferred == {(REPO, None, HEAD): 70.0}
    gate.deferred = {}
    assert approval_gate.pause(gate, swept=0.0) == approval_gate.SWEEP_S - 20.0
    now[0] = 2_000.0
    assert approval_gate.pause(gate, swept=0.0) == 0.0


def test_the_queue_of_named_pull_requests_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approval_gate, "MAX_KEPT", 2)
    context = SimpleNamespace()
    approval_gate.gate_for(context).active = True
    assert approval_gate.wake(context, {"event": "pull_request", "repo": REPO, "number": 1})
    assert approval_gate.wake(context, {"event": "pull_request", "repo": REPO, "number": 2})
    assert not approval_gate.wake(context, {"event": "pull_request", "repo": REPO, "number": 3})  # the sweep finds it
    assert len(approval_gate.gate_for(context).wanted) == 2


def test_the_feed_hands_every_event_to_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    woken: list[Any] = []
    monkeypatch.setattr(approval_gate, "wake", lambda context, item: woken.append(item["event"]))

    class Cache:
        def touch(self, *_args: Any) -> None:
            pass

    settings = SimpleNamespace(cache=Cache(), wall=lambda: 0.0)
    context = SimpleNamespace(log=StringIO())
    answer = {"events": [{"event": "pull_request", "repo": REPO, "number": 5}], "hooks": []}
    assert asyncio.run(events.route(context, b"k", events.Feed(), settings, answer)) == 1  # type: ignore[arg-type]
    assert woken == ["pull_request"]


def test_targets_keep_the_repositories_the_rule_applies_to_and_add_the_known_ones_on_a_sweep() -> None:
    """The inventory says where the rule applies; access is the record's decision in the round (`run_once`)."""
    gate = approval_gate.Gate()
    gate.wanted = {(REPO, 5, None), (REPO, None, HEAD), ("someone/else", 1, None), ("DFXswiss/x", None, None)}
    gate.known = {"dfxswiss/agent": None, "someone/else": None}
    numbers, commits = approval_gate.targets_of(gate, POLICY, sweep=True)
    assert numbers == {REPO.lower(): {5}, "dfxswiss/agent": set()}
    assert commits == {REPO.lower(): {HEAD}}
    assert gate.wanted == set()
    assert approval_gate.targets_of(gate, POLICY, sweep=False) == ({}, {})


def app_record(account: str) -> app.App:
    return app.App(
        app_id=1, slug="dfx-agent", private_key="k", installations=((9, account),), login="dfx-agent[bot]", user_id=77
    )


def test_only_an_app_installed_for_the_owner_serves_it() -> None:
    found = [app_record("other"), app_record("DFXswiss")]
    assert approval_gate.app_for(found, "dfxswiss") is found[1]
    assert approval_gate.app_for(found, "nobody") is None


def test_apps_are_only_the_organizations_company_records(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The records come from the device's real store (`runner.github_identity_cache`); only the opening of a sealed
    record is replaced, by a stand-in that reads the record's test marker."""
    record = app_record("DFXswiss")

    @asynccontextmanager
    async def opened(_context: Any, row: identities.Identity) -> AsyncIterator[Any]:
        if row.record["name"] == "broken":
            raise RuntimeError("does not open")
        yield {"app": row.record["name"] == "company"}

    monkeypatch.setattr(identities, "opened", opened)
    monkeypatch.setattr(app, "app_of", lambda body: record if body.get("app") else None)

    async def main() -> None:
        async with kit_env(store_dsn, verified=False) as env:
            async with env.pool.connection() as conn:
                for name, kind in (("person", "user"), ("broken", "org"), ("token", "org"), ("company", "org")):
                    await conn.execute(
                        "INSERT INTO runner.github_identity_cache"
                        " (id, owner_id, owner_kind, is_primary, version, record)"
                        " VALUES (%s, %s, %s, false, 1, %s)",
                        (pid(name), pid("owner"), kind, Jsonb({"name": name})),
                    )
            assert await approval_gate.apps(env.context) == [record]
            assert "record_unusable error=RuntimeError" in env.log()

    asyncio.run(main())


# --- one round, where it runs, the daemon task ----------------------------------------------------------------------


def round_context() -> Any:
    return SimpleNamespace(log=StringIO(), pool=None)


def test_judge_repo_finds_pull_requests_of_commits_and_of_a_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    judged: list[int] = []
    withdrawn: list[int] = []

    async def judge(client: Any, gate: Any, policy: Any, rule: Any, *, repo: str, number: int, context: Any) -> Any:
        judged.append(number)
        if number in (9, 10):
            raise GitHubError("server_error", status=502, retryable=True)
        if number == 12:
            raise approval_gate.HeadMoved
        return approval_gate.Decision(number == 5, (), False, "agent")

    async def withdraw(client: Any, gate: Any, check: str, *, repo: str, number: int, why: str) -> bool:
        withdrawn.append(number)
        if number == 10:
            raise GitHubError("forbidden", status=403)
        return True

    monkeypatch.setattr(approval_gate, "judge", judge)
    monkeypatch.setattr(approval_gate, "withdraw", withdraw)
    context = round_context()
    gate = approval_gate.gate_for(context)
    gate.clock = lambda: 10_000.0
    gate.heads[(REPO.lower(), OTHER)] = 4
    gate.judged[(REPO.lower(), 11)] = (HEAD, 9_000.0)  # judged on this head lately: the sweep leaves it
    gate.judged[(REPO.lower(), 12)] = (HEAD, 1_000.0)  # long ago: judged again
    gate.judged[(REPO.lower(), 10)] = (OTHER, 9_500.0)  # another head: judged again
    client = FakeClient(
        {
            ("GET", f"/repos/{REPO}"): {"default_branch": "develop"},
            ("ITEMS", f"/repos/{REPO}/commits/{HEAD}/pulls"): [listed(6), listed(7, state="closed"), listed(True)],
            ("ITEMS", f"/repos/{REPO}/pulls"): [listed(9), listed(10), listed(11), listed(12)],
        }
    )
    count = asyncio.run(
        approval_gate.judge_repo(context, client, POLICY, REPO, numbers={5}, commits={HEAD, OTHER}, sweep=True)  # type: ignore[arg-type]
    )
    assert sorted(judged) == [4, 5, 6, 9, 10, 12]
    assert count == 3
    assert withdrawn == [9, 10]
    assert (REPO, 12, None) in gate.wanted  # a head that moved is judged again in the next round
    assert f"head_moved repo={REPO} number=12" in context.log.getvalue()
    log = context.log.getvalue()
    assert f"judged repo={REPO} number=5 approve=true" in log
    assert "judge_failed" in log
    assert f"withdraw_failed repo={REPO} number=10 error=forbidden" in log
    judged.clear()
    fake: Any = client
    without_sweep = approval_gate.judge_repo(context, fake, POLICY, REPO, numbers={5}, commits=set(), sweep=False)
    assert asyncio.run(without_sweep) == 1
    assert judged == [5]  # no list of open pull requests is read outside a sweep


def test_a_repository_whose_rule_cannot_be_read_loses_its_successes(monkeypatch: pytest.MonkeyPatch) -> None:
    withdrawn: list[tuple[str, str]] = []

    async def withdraw_repo(client: Any, gate: Any, check: str, *, repo: str, why: str) -> list[int]:
        withdrawn.append((repo, why))
        return []

    monkeypatch.setattr(approval_gate, "withdraw_repo", withdraw_repo)
    context = round_context()
    meta = {("GET", f"/repos/{REPO}"): {"default_branch": "develop"}}
    path = f"/repos/{REPO}/contents/{approval_policy.OVERRIDE_PATH}"
    cases: list[tuple[Any, type[Exception], str]] = [
        (FakeClient({**meta, ("GET", path): {"content": 1}}), approval_policy.PolicyInvalid, "invalid"),
        (FakeClient({("GET", f"/repos/{REPO}"): GitHubError("server_error", status=502)}), GitHubError, "server_error"),
    ]
    for client, raised, why in cases:
        with pytest.raises(raised):
            asyncio.run(
                approval_gate.judge_repo(context, client, POLICY, REPO, numbers={5}, commits=set(), sweep=False)
            )
        assert withdrawn[-1][0] == REPO
        assert why in withdrawn[-1][1]


def test_withdraw_repo_withdraws_every_judged_pull_request_of_the_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    async def withdraw(client: Any, gate: Any, check: str, *, repo: str, number: int, why: str) -> bool:
        calls.append(number)
        if number == 2:
            raise GitHubError("forbidden", status=403)
        return number == 1

    monkeypatch.setattr(approval_gate, "withdraw", withdraw)
    gate = approval_gate.Gate()
    for key in ((REPO.lower(), 1), (REPO.lower(), 2), (REPO.lower(), 3), ("dfxswiss/other", 4)):
        gate.judged[key] = (HEAD, 0.0)
    client: Any = FakeClient()
    found = asyncio.run(approval_gate.withdraw_repo(client, gate, "agent/approval", repo=REPO, why="x"))
    assert found == [1]
    assert calls == [1, 2, 3]  # one failed write does not stop the others; another repository is left alone


def test_a_round_acts_only_through_an_app_of_the_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    context = round_context()
    gate = approval_gate.gate_for(context)
    record = app_record("DFXswiss")

    async def apps(_context: Any) -> list[app.App]:
        return [record]

    outcomes: dict[str, Any] = {
        "dfxswiss/app": 2,
        "dfxswiss/gone": app.NotInstalled("DFXswiss/gone", "dfx-agent"),
        "dfxswiss/odd": approval_policy.PolicyInvalid("override is no JSON"),
        "dfxswiss/down": GitHubError("server_error", status=502, retryable=True),
        "dfxswiss/cut": ops.NotConnected(),
    }

    @asynccontextmanager
    async def app_client(_context: Any, found: app.App, scope: app.Scope) -> AsyncIterator[Any]:
        assert found is record
        assert scope.type == approval_gate.TYPE
        yield scope.repo

    async def judge_repo(_context: Any, repo: Any, policy: Any, name: str, **_kwargs: Any) -> int:
        outcome = outcomes[name]
        if isinstance(outcome, BaseException):
            raise outcome
        return int(outcome)

    monkeypatch.setattr(approval_gate, "apps", apps)
    monkeypatch.setattr(ops, "app_client", app_client)
    monkeypatch.setattr(approval_gate, "judge_repo", judge_repo)
    assert asyncio.run(approval_gate.run_once(context, POLICY, sweep=False)) == 0  # nothing named: no request
    gate.wanted = {(name, 1, None) for name in outcomes} | {("Other/app", 1, None), ("Elsewhere/x", None, HEAD)}
    policy = replace(POLICY, repositories=("DFXswiss/*", "Elsewhere/*"))
    assert asyncio.run(approval_gate.run_once(context, policy, sweep=False)) == 2
    log = context.log.getvalue()
    for line in (
        "no_app repo=elsewhere/x",
        "not_installed repo=dfxswiss/gone",
        "override_invalid repo=dfxswiss/odd reason=override is no JSON",
        "round_failed repo=dfxswiss/down error=server_error",
        "round_failed repo=dfxswiss/cut error=NotConnected",
    ):
        assert line in log
    assert "other/app" not in log  # the rule does not apply to it: not even looked at


class Stopping:
    def __init__(self, rounds: int) -> None:
        self.left = rounds

    def is_set(self) -> bool:
        self.left -= 1
        return self.left < 0


def daemon(hub_url: str | None, rounds: int, *, gate: bool = True, kind: str = "platform") -> Any:
    async def sleep(_seconds: float) -> None:
        await asyncio.sleep(0)

    return SimpleNamespace(
        log=StringIO(),
        config=SimpleNamespace(hub_url=hub_url, approval_gate=gate),
        identity=SimpleNamespace(device=SimpleNamespace(kind=kind)),
        stopping=Stopping(rounds),
        host=SimpleNamespace(sleep=sleep),
    )


def switched(monkeypatch: pytest.MonkeyPatch, *on: str) -> None:
    """The daemon's policy with environment switches of the test's own: the shipped policy with exactly the
    environments `on` switched on. Which environment the shipped file switches on is never a test's business
    (CONTRIBUTING.md, "Switching a feature on or off is a one-line change")."""
    own = replace(POLICY, environments={name: name in on for name in approval_policy.ENVIRONMENTS})
    monkeypatch.setattr(approval_policy, "load", lambda: own)


def test_the_organizations_record_decides_access_never_a_name_in_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner clarification of 2026-12-19: the same code and the same inventory on devices whose hubs released other
    organizations' records. The inventory names all three organizations, so the rule applies to each; each device acts
    only through its own organization's installation and is denied every other organization's repository (`no_app`,
    nothing read or written) although the inventory names it, and no organization is denied by its name. A round takes
    no environment at all: an environment is isolated by the records its hub holds, not by the gate."""
    inventory = replace(POLICY, repositories=("DFXswiss/*", "example-org/*", "other-org/*"))
    acted: list[tuple[str, str | None]] = []

    @asynccontextmanager
    async def app_client(_context: Any, found: app.App, scope: app.Scope) -> AsyncIterator[Any]:
        acted.append((found.installations[0][1], scope.repo))
        yield scope.repo

    async def judge_repo(_context: Any, _client: Any, _policy: Any, _name: str, **_kwargs: Any) -> int:
        return 1

    monkeypatch.setattr(ops, "app_client", app_client)
    monkeypatch.setattr(approval_gate, "judge_repo", judge_repo)
    named = ["DFXswiss/agent", "example-org/app", "other-org/app"]
    for held in (["DFXswiss"], ["example-org"], ["example-org", "other-org"], []):
        records = [app_record(account) for account in held]

        async def apps(_context: Any, records: list[app.App] = records) -> list[app.App]:
            return records

        monkeypatch.setattr(approval_gate, "apps", apps)
        context = round_context()
        approval_gate.gate_for(context).wanted = {(name, 1, None) for name in named}
        acted.clear()
        judged = asyncio.run(approval_gate.run_once(context, inventory, sweep=False))
        owners = {owner.lower() for owner in held}
        assert judged == len(owners)
        expected = [(repo.split("/")[0], repo.lower()) for repo in named if repo.split("/")[0].lower() in owners]
        assert sorted(acted) == sorted(expected)
        log = context.log.getvalue()
        for repo in named:
            denied = f"no_app repo={repo.lower()}" in log
            assert denied is (repo.split("/")[0].lower() not in owners), (held, repo)
    # a record never widens the rule: a repository outside the inventory is not judged even where a record reaches it
    narrow = replace(POLICY, repositories=("example-org/*",))

    async def every(_context: Any) -> list[app.App]:
        return [app_record("example-org"), app_record("other-org")]

    monkeypatch.setattr(approval_gate, "apps", every)
    context = round_context()
    approval_gate.gate_for(context).wanted = {(name, 1, None) for name in named}
    acted.clear()
    assert asyncio.run(approval_gate.run_once(context, narrow, sweep=False)) == 1
    assert acted == [("example-org", "example-org/app")]


def test_the_gate_runs_only_where_the_operator_placed_it(monkeypatch: pytest.MonkeyPatch) -> None:
    switched(monkeypatch, *approval_policy.ENVIRONMENTS)
    assert approval_gate.placed(daemon("https://dev-agent.dfx.swiss", 0))
    assert not approval_gate.placed(daemon("https://dev-agent.dfx.swiss", 0, gate=False))
    assert not approval_gate.placed(daemon("https://dev-agent.dfx.swiss", 0, kind="org"))
    unenrolled = daemon("https://dev-agent.dfx.swiss", 0)
    unenrolled.identity = None
    assert not approval_gate.placed(unenrolled)
    context = daemon("https://dev-agent.dfx.swiss", 1, gate=False)
    asyncio.run(approval_gate.run(context))
    assert "approval_gate off device" in context.log.getvalue()


def test_the_task_is_off_without_a_valid_policy_or_where_its_switch_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    switched(monkeypatch, "dev", "stg")
    context = daemon("https://agent.dfx.swiss", 1)
    asyncio.run(approval_gate.run(context))
    assert "approval_gate off environment=prd" in context.log.getvalue()
    switched(monkeypatch, "prd")
    context = daemon("https://stg-agent.dfx.swiss", 1)
    asyncio.run(approval_gate.run(context))
    assert "approval_gate off environment=stg" in context.log.getvalue()
    switched(monkeypatch, *approval_policy.ENVIRONMENTS)
    context = daemon(None, 1)
    asyncio.run(approval_gate.run(context))
    assert "off environment=None" in context.log.getvalue()

    def broken() -> Any:
        raise approval_policy.PolicyInvalid("schema must be approval-policy/v1")

    monkeypatch.setattr(approval_policy, "load", broken)
    context = daemon("https://dev-agent.dfx.swiss", 1)
    asyncio.run(approval_gate.run(context))
    assert "policy_invalid reason=schema must be approval-policy/v1" in context.log.getvalue()


@pytest.mark.parametrize("environment", approval_policy.ENVIRONMENTS)
def test_the_task_runs_rounds_on_events_and_sweeps_where_its_switch_is_on(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    switched(monkeypatch, environment)
    sweeps: list[bool] = []

    async def run_once(context: Any, policy: Any, *, sweep: bool) -> int:
        sweeps.append(sweep)
        if len(sweeps) == 2:
            raise RuntimeError("boom")
        return 0

    woke = iter([True, False])
    now = [0.0]

    async def until(context: Any, event: Any, seconds: float) -> bool:
        assert seconds == approval_gate.SWEEP_S - now[0]
        found = next(woke)
        now[0] += 1.0 if found else approval_gate.SWEEP_S  # an event soon; then nothing until the sweep is due
        return found

    monkeypatch.setattr(approval_gate, "run_once", run_once)
    monkeypatch.setattr(events, "until", until)
    hosts = {"dev": "dev-agent.dfx.swiss", "stg": "stg-agent.dfx.swiss", "prd": "agent.dfx.swiss"}
    context = daemon(f"https://{hosts[environment]}", 2)
    approval_gate.gate_for(context).clock = lambda: now[0]
    asyncio.run(approval_gate.run(context))
    assert sweeps == [False, True]
    assert approval_gate.gate_for(context).active is True
    log = context.log.getvalue()
    assert f"approval_gate on environment={environment}" in log
    assert "round_crashed error=RuntimeError" in log


def test_the_app_token_of_the_gate_holds_exactly_what_it_needs() -> None:
    assert app.wanted(approval_gate.TYPE) == {
        "metadata": "read",
        "contents": "read",
        "pull_requests": "read",
        "checks": "write",
        "statuses": "read",
        "actions": "write",
        "actions_variables": "read",
        "organization_actions_variables": "read",
    }
