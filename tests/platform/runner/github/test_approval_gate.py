"""ADR-871: agent.dfx.swiss as the only approval authority - the gate's verdict on the facts of a pull request, the
check run it publishes on the head, the release of held runs, the repository's override, the identity (only an
organization's GitHub App) and the daemon task behind the feature switch. GitHub is a recorded fake client
(`FakeClient`): every answer form the gate reads is simulated, every request it sends is asserted."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from io import StringIO
from types import SimpleNamespace
from typing import Any

import pytest

from agent_cli import a38_guard, a38_review, pr_guard_config, readme_only
from agent_cli.a38_errors import GuardError
from agent_runner.credentials import identities
from agent_runner.github import app, approval_gate, approval_policy, events, ops
from agent_runner.github.a38 import Transient
from agent_runner.github.client import GitHubError
from agent_runner.orgs import db

REPO = "DFXswiss/app"
HEAD = "a" * 40
OTHER = "b" * 40
POLICY = approval_policy.load()
RULE = POLICY.rule


class Answer:
    def __init__(self, data: Any) -> None:
        self.data = data
        self.status = 200
        self.headers: dict[str, str] = {}


class FakeClient:
    """GitHub as the gate sees it: `routes` maps `(method, path)` (and `("ITEMS", path)` for lists) to an answer or
    an exception; every call is recorded in `calls`."""

    api_url = "https://api.github.com"

    def __init__(self, routes: dict[tuple[str, str], Any] | None = None) -> None:
        self.routes = dict(routes or {})
        self.calls: list[tuple[str, str, Any]] = []
        self.bot_id: int | None = 77
        self.company_app: str | None = "dfx-agent"
        self.graphql: Any = ({"repository": None}, [])

    def _found(self, key: tuple[str, str]) -> Any:
        found = self.routes.get(key)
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
        found = self._found(("ITEMS", path))
        return list(found or [])

    async def graphql_read(self, query: str, variables: Any) -> Any:
        self.calls.append(("GRAPHQL", query, variables))
        if isinstance(self.graphql, BaseException):
            raise self.graphql
        return self.graphql


def pull(*, state: str = "open", draft: bool = False, mergeable: Any = True, base: str = "develop") -> dict[str, Any]:
    return {
        "state": state,
        "merged": False,
        "draft": draft,
        "mergeable": mergeable,
        "head": {"sha": HEAD, "ref": "feature-x"},
        "base": {"ref": base},
    }


def checks(runs: list[dict[str, Any]], statuses: list[dict[str, Any]] | None = None) -> dict[tuple[str, str], Any]:
    return {
        ("ITEMS", f"/repos/{REPO}/commits/{HEAD}/check-runs"): runs,
        ("GET", f"/repos/{REPO}/commits/{HEAD}/status"): {"sha": HEAD, "statuses": statuses or []},
    }


def run(name: str, conclusion: str | None = "success", status: str = "completed") -> dict[str, Any]:
    return {"name": name, "status": status, "conclusion": conclusion}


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
        ({"base_ref": "release"}, "the base release is no base of the approval policy"),
        ({"base_ref": "main", "head_ref": "develop"}, "the release rule does not allow develop -> main"),
        ({"mergeable": False}, approval_gate.CONFLICT),
        ({"mergeable": None}, approval_gate.UNSETTLED),
        ({"checks": "none"}, approval_gate.NO_CHECKS),
        ({"checks": "pending"}, approval_gate.RUNNING),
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


def test_held_runs_need_review_1_but_not_review_2() -> None:
    assert approval_gate.evaluate(RULE, facts(review_reasons=(approval_gate.SECOND_REVIEW_MISSING,))).release_runs
    assert not approval_gate.evaluate(RULE, facts(review_reasons=("review completion comment missing",))).release_runs
    assert not approval_gate.evaluate(RULE, facts(open=False)).release_runs
    assert not approval_gate.evaluate(RULE, facts(base_ref="main", head_ref="feature-x")).release_runs
    off = replace(RULE, release_held_runs=False)
    assert not approval_gate.evaluate(off, facts()).release_runs


def test_the_owner_waiver_lifts_only_review_2() -> None:
    lifted = approval_gate.evaluate(RULE, facts(review_reasons=(approval_gate.SECOND_REVIEW_MISSING,), waiver=True))
    assert lifted.approve
    kept = approval_gate.evaluate(RULE, facts(review_reasons=("blocking second run",), waiver=True))
    assert kept.reasons == ("review: blocking second run",)


def test_a_release_base_asks_no_reviews_and_main_names_a_person() -> None:
    staging = approval_gate.evaluate(
        RULE, facts(base_ref="staging", head_ref="develop", review_reasons=("review completion comment missing",))
    )
    assert staging.approve
    assert staging.merge == "agent"
    main = approval_gate.evaluate(RULE, facts(base_ref="main", head_ref="staging"))
    assert main.approve
    assert main.merge == "human"
    assert "A person merges into this base." in approval_gate.summary(main, facts())[1]


def test_reasons_are_bounded() -> None:
    many = tuple(f"reason {index}" for index in range(40))
    decision = approval_gate.evaluate(RULE, facts(review_reasons=many))
    assert len(decision.reasons) == approval_gate.MAX_REASONS


def test_the_summary_names_the_head_and_is_bounded() -> None:
    approved = approval_gate.summary(approval_gate.evaluate(RULE, facts()), facts())
    assert approved[0] == f"Approved by agent.dfx.swiss for {HEAD[:12]}"
    refused = approval_gate.Decision(False, ("x" * 5000,), False, None)
    title, text = approval_gate.summary(refused, facts())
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


def comment(account: Any, created: str | None, body: Any) -> dict[str, Any]:
    return {"user": {"id": account}, "created_at": created, "body": body}


def test_the_waiver_needs_a_listed_account_after_the_head_commit_and_the_prefix() -> None:
    at = "2026-12-09T10:00:00Z"
    good = comment(42, "2026-12-09T11:00:00Z", "\n  Ohne Review 2: release fix\nmore")
    assert approval_gate.waived(WAIVING, [good], at)
    assert not approval_gate.waived(RULE, [good], at)  # no account listed: no waiver
    assert not approval_gate.waived(WAIVING, [good], None)
    assert not approval_gate.waived(WAIVING, [good], "not a time")
    refused = [
        comment(43, "2026-12-09T11:00:00Z", "ohne review 2: x"),
        comment(True, "2026-12-09T11:00:00Z", "ohne review 2: x"),
        comment(42, "2026-12-09T09:00:00Z", "ohne review 2: x"),
        comment(42, None, "ohne review 2: x"),
        comment(42, "2026-12-09T11:00:00Z", None),
        comment(42, "2026-12-09T11:00:00Z", "please: ohne review 2: x"),
        {"user": None, "created_at": "2026-12-09T11:00:00Z", "body": "ohne review 2: x"},
    ]
    assert not approval_gate.waived(WAIVING, refused, at)


class Snap(SimpleNamespace):
    pass


def guard_helpers(monkeypatch: pytest.MonkeyPatch, *, reasons: list[str], fail: bool = False) -> list[Any]:
    seen: list[Any] = []
    snap = Snap(head_sha=HEAD, base_sha=OTHER, author_id=5, author_login="someone")

    def fetch(api: Any, repo: str, number: int) -> Any:
        if fail:
            raise GuardError("pull request unavailable")
        return snap

    monkeypatch.setattr(a38_guard, "fetch_pull", fetch)
    monkeypatch.setattr(a38_guard, "resolve_trusted_guard_config", lambda api, s: SimpleNamespace(config={}))
    monkeypatch.setattr(
        a38_guard,
        "collect_comments",
        lambda api, repo, number: [comment(42, "2026-12-09T11:00:00Z", "ohne review 2: ok")],
    )
    monkeypatch.setattr(readme_only, "pull_markdown_and_guard_docs", lambda api, repo, number: (False, False))
    monkeypatch.setattr(pr_guard_config, "one_review_for", lambda config, login: False)

    def gate(api: Any, **kwargs: Any) -> tuple[bool, list[str]]:
        seen.append(kwargs)
        return not reasons, list(reasons)

    monkeypatch.setattr(a38_review, "evaluate_review_gate", gate)
    return seen


def test_the_review_rule_is_the_guards_and_a_read_failure_never_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = guard_helpers(monkeypatch, reasons=[approval_gate.SECOND_REVIEW_MISSING])

    class Api:
        def get_json(self, path: str) -> Any:
            assert path == f"/repos/{REPO}/commits/{HEAD}"
            return {"commit": {"committer": {"date": "2026-12-09T10:00:00Z"}}}

    found = approval_gate.reviews_sync(Api(), WAIVING, REPO, 5)  # type: ignore[arg-type]
    assert found == ((approval_gate.SECOND_REVIEW_MISSING,), True)
    assert seen[0]["head"] == HEAD
    assert seen[0]["base_sha"] == OTHER
    assert seen[0]["one_review_author"] is False

    class Broken:
        def get_json(self, path: str) -> Any:
            return {"commit": "odd"}

    assert approval_gate.reviews_sync(Broken(), WAIVING, REPO, 5) == ((approval_gate.SECOND_REVIEW_MISSING,), False)  # type: ignore[arg-type]
    guard_helpers(monkeypatch, reasons=[], fail=True)
    assert approval_gate.reviews_sync(Api(), WAIVING, REPO, 5) == (  # type: ignore[arg-type]
        ("review rule unreadable: pull request unavailable",),
        False,
    )


# --- facts, publication, release ------------------------------------------------------------------------------------


def test_facts_leave_out_the_gates_own_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approval_gate, "reviews_sync", lambda api, rule, repo, number: (("x",), False))
    routes = {
        ("GET", f"/repos/{REPO}/pulls/5"): pull(mergeable="unknown"),
        **checks(
            [run("build"), run("agent/approval", "failure"), run("lint", "cancelled")],
            [{"context": "A38 / report (develop)", "state": "error"}, {"context": "agent/approval", "state": "error"}],
        ),
    }
    client = FakeClient(routes)
    found = asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval"))  # type: ignore[arg-type]
    assert found.checks == "failure"
    assert found.failing == ("lint", "A38 / report (develop)")
    assert found.mergeable is None
    assert found.review_reasons == ("x",)
    assert found.head_ref == "feature-x"


def test_facts_of_a_release_base_read_no_reviews_and_a_transient_failure_is_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def never(*_args: Any) -> Any:
        raise AssertionError("a release base reads no reviews")

    monkeypatch.setattr(approval_gate, "reviews_sync", never)
    client = FakeClient({("GET", f"/repos/{REPO}/pulls/5"): pull(base="staging"), **checks([run("build")])})
    found = asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval"))  # type: ignore[arg-type]
    assert (found.checks, found.review_reasons, found.base_ref) == ("success", (), "staging")

    error = GitHubError("rate_limited", status=403, retryable=True)

    def transient(*_args: Any) -> Any:
        raise Transient(error)

    monkeypatch.setattr(approval_gate, "reviews_sync", transient)
    client = FakeClient({("GET", f"/repos/{REPO}/pulls/5"): pull(), **checks([run("build")])})
    with pytest.raises(GitHubError) as raised:
        asyncio.run(approval_gate.read_facts(client, RULE, REPO, 5, "agent/approval"))  # type: ignore[arg-type]
    assert raised.value is error


def test_a_verdict_is_published_once_per_head_and_again_when_it_changes() -> None:
    gate = approval_gate.Gate()
    client = FakeClient({("POST", f"/repos/{REPO}/check-runs"): {"id": 1}})
    good = approval_gate.evaluate(RULE, facts())
    assert asyncio.run(approval_gate.publish(client, gate, "agent/approval", good, facts()))  # type: ignore[arg-type]
    assert not asyncio.run(approval_gate.publish(client, gate, "agent/approval", good, facts()))  # type: ignore[arg-type]
    bad = approval_gate.evaluate(RULE, facts(checks="pending"))
    assert asyncio.run(approval_gate.publish(client, gate, "agent/approval", bad, facts()))  # type: ignore[arg-type]
    posted = [body for method, _path, body in client.calls if method == "POST"]
    assert [body["conclusion"] for body in posted] == ["success", "failure"]
    assert posted[0]["name"] == "agent/approval"
    assert posted[0]["head_sha"] == HEAD
    assert posted[0]["status"] == "completed"
    assert posted[1]["output"]["summary"].startswith("- " + approval_gate.RUNNING)


def held(run_id: Any, **changes: Any) -> dict[str, Any]:
    found = {
        "id": run_id,
        "path": ".github/workflows/pr.yml",
        "head_sha": HEAD,
        "run_attempt": 1,
        "event": "pull_request",
    }
    found.update(changes)
    return found


def test_only_initial_held_pull_request_runs_of_the_head_are_released() -> None:
    listing = f"/repos/{REPO}/actions/runs?head_sha={HEAD}&status=action_required&event=pull_request"
    runs = [
        held(1),
        held(2, head_sha=OTHER),
        held(3, run_attempt=2),
        held(4, event="push"),
        held(5, path=".github/workflows/test.yml@refs/heads/x"),
        held(6, path=None),
        held("7"),
        held(8, path=".github/workflows/other.yml@refs/pull/5/merge"),
    ]
    client = FakeClient(
        {
            ("ITEMS", listing): runs,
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


def test_judge_reads_releases_and_publishes_and_forgets_a_closed_pull_request(monkeypatch: pytest.MonkeyPatch) -> None:
    async def read(client: Any, rule: Any, repo: str, number: int, check: str) -> approval_gate.Facts:
        return current

    released: list[int] = []

    async def release(client: Any, gate: Any, rule: Any, found: Any) -> list[int]:
        released.append(found.number)
        return []

    monkeypatch.setattr(approval_gate, "read_facts", read)
    monkeypatch.setattr(approval_gate, "release", release)
    client = FakeClient({("POST", f"/repos/{REPO}/check-runs"): {}})
    gate = approval_gate.Gate()
    current = facts()
    decision = asyncio.run(approval_gate.judge(client, gate, POLICY, RULE, repo=REPO, number=5))  # type: ignore[arg-type]
    assert decision.approve
    assert released == [5]
    assert gate.known == {REPO.lower(): {5}}
    assert gate.heads[(REPO.lower(), HEAD)] == 5
    current = facts(open=False)
    asyncio.run(approval_gate.judge(client, gate, POLICY, RULE, repo=REPO, number=5))  # type: ignore[arg-type]
    assert gate.known == {REPO.lower(): set()}
    assert released == [5]
    assert len([call for call in client.calls if call[0] == "POST"]) == 1  # a closed pull request gets no check


# --- the repository's rule ------------------------------------------------------------------------------------------


def contents(data: Any) -> dict[str, Any]:
    return {"content": base64.b64encode(json.dumps(data).encode()).decode()}


def test_the_rule_is_the_central_one_with_the_default_branchs_override() -> None:
    meta = {("GET", f"/repos/{REPO}"): {"default_branch": "develop"}}
    path = f"/repos/{REPO}/contents/{approval_policy.OVERRIDE_PATH}"
    assert asyncio.run(approval_gate.rule_of(FakeClient(meta), POLICY, REPO)) == RULE  # type: ignore[arg-type]
    narrowed = {"schema": approval_policy.SCHEMA, "release_held_runs": {"enabled": False, "never": []}}
    client = FakeClient({**meta, ("GET", path): contents(narrowed)})
    found = asyncio.run(approval_gate.rule_of(client, POLICY, REPO))  # type: ignore[arg-type]
    assert found.release_held_runs is False
    assert client.calls[-1] == ("GET", path, {"ref": "develop"})
    with pytest.raises(approval_policy.PolicyInvalid, match="no file"):
        asyncio.run(approval_gate.rule_of(FakeClient({**meta, ("GET", path): [{"name": "x"}]}), POLICY, REPO))  # type: ignore[arg-type]
    with pytest.raises(approval_policy.PolicyInvalid, match="no file"):
        asyncio.run(approval_gate.rule_of(FakeClient({**meta, ("GET", path): {"content": 1}}), POLICY, REPO))  # type: ignore[arg-type]
    broken = {"content": base64.b64encode(b"{").decode()}
    with pytest.raises(approval_policy.PolicyInvalid, match="no JSON"):
        asyncio.run(approval_gate.rule_of(FakeClient({**meta, ("GET", path): broken}), POLICY, REPO))  # type: ignore[arg-type]
    failing = FakeClient({**meta, ("GET", path): GitHubError("server_error", status=502, retryable=True)})
    with pytest.raises(GitHubError):
        asyncio.run(approval_gate.rule_of(failing, POLICY, REPO))  # type: ignore[arg-type]
    with pytest.raises(GitHubError):
        asyncio.run(approval_gate.rule_of(FakeClient({("GET", f"/repos/{REPO}"): {}}), POLICY, REPO))  # type: ignore[arg-type]


# --- events, targets, identity --------------------------------------------------------------------------------------


def test_events_wake_the_gate_with_what_they_name() -> None:
    context = SimpleNamespace()
    assert approval_gate.wake(context, {"event": "pull_request", "repo": REPO, "number": 5})
    assert approval_gate.wake(context, {"event": "check_suite", "repo": REPO, "head_sha": HEAD, "number": True})
    assert not approval_gate.wake(context, {"event": "push", "repo": REPO, "number": 5})
    assert not approval_gate.wake(context, {"event": "status", "repo": "not a repo", "head_sha": HEAD})
    assert not approval_gate.wake(context, {"event": "status", "repo": REPO, "head_sha": "short"})
    gate = approval_gate.gate_for(context)
    assert gate is approval_gate.gate_for(context)
    assert gate.wanted == {(REPO, 5, None), (REPO, None, HEAD)}
    assert gate.wake.is_set()


def test_the_feed_hands_every_event_to_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    woken: list[Any] = []
    monkeypatch.setattr(approval_gate, "wake", lambda context, item: woken.append(item["event"]))

    class Cache:
        def touch(self, *_args: Any) -> None:
            pass

        def set_live(self, *_args: Any) -> None:
            pass

    settings = SimpleNamespace(cache=Cache(), wall=lambda: 0.0)
    context = SimpleNamespace(log=StringIO())
    answer = {"events": [{"event": "pull_request", "repo": REPO, "number": 5}], "hooks": []}
    feed = events.Feed()
    assert asyncio.run(events.route(context, b"k", feed, settings, answer)) == 1  # type: ignore[arg-type]
    assert woken == ["pull_request"]


def test_targets_keep_served_repositories_and_add_the_known_ones_on_a_sweep() -> None:
    gate = approval_gate.Gate()
    gate.wanted = {(REPO, 5, None), (REPO, None, HEAD), ("someone/else", 1, None), ("DFXswiss/x", None, None)}
    gate.known = {"dfxswiss/agent": {3}}
    numbers, commits = approval_gate.targets_of(gate, POLICY, sweep=True)
    assert numbers == {REPO: {5}, "dfxswiss/agent": set()}
    assert commits == {REPO: {HEAD}}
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


def test_apps_are_only_the_organizations_company_records(monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def session(_pool: Any) -> AsyncIterator[Any]:
        yield None

    async def cached_ids(_conn: Any) -> list[str]:
        return ["gone", "person", "broken", "token", "company"]

    rows = {
        "person": SimpleNamespace(owner_kind="user"),
        "broken": SimpleNamespace(owner_kind="org", body=None),
        "token": SimpleNamespace(owner_kind="org", body={"token": "t"}),
        "company": SimpleNamespace(owner_kind="org", body={"app": "yes"}),
    }

    async def meta(_context: Any, identity_id: str) -> Any:
        return rows.get(identity_id)

    @asynccontextmanager
    async def opened(_context: Any, row: Any) -> AsyncIterator[Any]:
        if row.body is None:
            raise RuntimeError("does not open")
        yield row.body

    record = app_record("DFXswiss")
    monkeypatch.setattr(db, "session", session)
    monkeypatch.setattr(identities, "cached_ids", cached_ids)
    monkeypatch.setattr(identities, "meta", meta)
    monkeypatch.setattr(identities, "opened", opened)
    monkeypatch.setattr(app, "app_of", lambda body: record if body.get("app") else None)
    context = SimpleNamespace(pool=None, log=StringIO())
    assert asyncio.run(approval_gate.apps(context)) == [record]
    assert "record_unusable error=RuntimeError" in context.log.getvalue()


# --- one round, the daemon task -------------------------------------------------------------------------------------


def round_context() -> Any:
    return SimpleNamespace(log=StringIO(), pool=None)


def test_judge_repo_finds_pull_requests_of_commits_and_of_a_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    judged: list[int] = []

    async def judge(client: Any, gate: Any, policy: Any, rule: Any, *, repo: str, number: int) -> Any:
        judged.append(number)
        if number == 9:
            raise GitHubError("server_error", status=502, retryable=True)
        return approval_gate.Decision(number == 5, (), False, "agent")

    monkeypatch.setattr(approval_gate, "judge", judge)
    context = round_context()
    approval_gate.gate_for(context).heads[(REPO.lower(), OTHER)] = 4
    client = FakeClient(
        {
            ("GET", f"/repos/{REPO}"): {"default_branch": "develop"},
            ("ITEMS", f"/repos/{REPO}/commits/{HEAD}/pulls"): [
                {"number": 6, "state": "open"},
                {"number": 7, "state": "closed"},
                {"number": True, "state": "open"},
            ],
            ("ITEMS", f"/repos/{REPO}/pulls?state=open"): [{"number": 9, "state": "open"}],
        }
    )
    count = asyncio.run(
        approval_gate.judge_repo(context, client, POLICY, REPO, numbers={5}, commits={HEAD, OTHER}, sweep=True)  # type: ignore[arg-type]
    )
    assert sorted(judged) == [4, 5, 6, 9]
    assert count == 3
    judged.clear()
    without_sweep = approval_gate.judge_repo(context, client, POLICY, REPO, numbers={5}, commits=set(), sweep=False)  # type: ignore[arg-type]
    assert asyncio.run(without_sweep) == 1
    assert judged == [5]  # no list of open pull requests is read outside a sweep
    log = context.log.getvalue()
    assert f"judged repo={REPO} number=5 approve=true" in log
    assert "judge_failed" in log


def test_a_round_acts_only_through_an_app_of_the_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    context = round_context()
    gate = approval_gate.gate_for(context)
    record = app_record("DFXswiss")

    async def apps(_context: Any) -> list[app.App]:
        return [record]

    outcomes: dict[str, Any] = {
        "DFXswiss/app": 2,
        "DFXswiss/gone": app.NotInstalled("DFXswiss/gone", "dfx-agent"),
        "DFXswiss/odd": approval_policy.PolicyInvalid("override is no JSON"),
        "DFXswiss/down": GitHubError("server_error", status=502, retryable=True),
        "DFXswiss/cut": ops.NotConnected(),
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
        "no_app repo=Elsewhere/x",
        "not_installed repo=DFXswiss/gone",
        "override_invalid repo=DFXswiss/odd reason=override is no JSON",
        "round_failed repo=DFXswiss/down error=server_error",
        "round_failed repo=DFXswiss/cut error=NotConnected",
    ):
        assert line in log
    assert "Other/app" not in log  # a repository the policy does not serve is not even looked at


class Stopping:
    def __init__(self, rounds: int) -> None:
        self.left = rounds

    def is_set(self) -> bool:
        self.left -= 1
        return self.left < 0


def daemon(hub_url: str | None, rounds: int) -> Any:
    async def sleep(_seconds: float) -> None:
        await asyncio.sleep(0)

    return SimpleNamespace(
        log=StringIO(),
        config=SimpleNamespace(hub_url=hub_url),
        stopping=Stopping(rounds),
        host=SimpleNamespace(sleep=sleep),
    )


def test_the_task_is_off_without_a_valid_policy_or_outside_dev(monkeypatch: pytest.MonkeyPatch) -> None:
    context = daemon("https://agent.dfx.swiss", 1)
    asyncio.run(approval_gate.run(context))
    assert "approval_gate off environment=prd" in context.log.getvalue()
    context = daemon(None, 1)
    asyncio.run(approval_gate.run(context))
    assert "off environment=None" in context.log.getvalue()

    def broken() -> Any:
        raise approval_policy.PolicyInvalid("schema must be approval-policy/v1")

    monkeypatch.setattr(approval_policy, "load", broken)
    context = daemon("https://dev-agent.dfx.swiss", 1)
    asyncio.run(approval_gate.run(context))
    assert "policy_invalid reason=schema must be approval-policy/v1" in context.log.getvalue()


def test_the_task_runs_rounds_on_events_and_sweeps_in_dev(monkeypatch: pytest.MonkeyPatch) -> None:
    sweeps: list[bool] = []

    async def run_once(context: Any, policy: Any, *, sweep: bool) -> int:
        sweeps.append(sweep)
        if len(sweeps) == 2:
            raise RuntimeError("boom")
        return 0

    woke = iter([True, False])

    async def until(context: Any, event: Any, seconds: float) -> bool:
        assert seconds == approval_gate.SWEEP_S
        return next(woke)

    monkeypatch.setattr(approval_gate, "run_once", run_once)
    monkeypatch.setattr(events, "until", until)
    context = daemon("https://dev-agent.dfx.swiss", 2)
    asyncio.run(approval_gate.run(context))
    assert sweeps == [False, True]
    log = context.log.getvalue()
    assert "approval_gate on environment=dev" in log
    assert "round_crashed error=RuntimeError" in log


def test_the_app_token_of_the_gate_holds_exactly_what_it_needs() -> None:
    assert app.wanted(approval_gate.TYPE) == {
        "metadata": "read",
        "contents": "read",
        "pull_requests": "read",
        "checks": "write",
        "statuses": "read",
        "actions": "write",
    }
