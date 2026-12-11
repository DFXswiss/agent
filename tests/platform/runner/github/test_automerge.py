"""ADR-695 section 10 points 3 and 5: the watching device measures the facts of an auto-merge candidate and carries out
the merge the hub ordered (`agent_runner.github.automerge`). GitHub is a recorded fake client (`FakeClient`): every
answer form the reader takes is simulated and every request it sends is asserted; the attempts are kept in the real
store (PostgreSQL). Each fact is read fail closed: a fact that cannot be read is its failing value, never a pass.

Red on the old state: the device read no facts, carried out no merge and the module did not exist."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_cli import a38_guard, a38_review, readme_only
from agent_cli.a38_errors import GuardError
from agent_runner.credentials import acting, identities
from agent_runner.crypto import prnotice
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.github import app, approval_policy, automerge, migration_numbers, ops
from agent_runner.github.a38 import Transient
from agent_runner.github.client import GitHubError
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.settings import MergeCriteria, WorkgroupSettings
from agent_runner.orgs.db import session as store_session
from agent_runner.reviews import store
from agent_runner.sessions import records
from agent_runner.store.pool import open_pool

REPO = "DFXswiss/app"
HEAD = "a" * 40
OTHER = "b" * 40
MERGE = "c" * 40
WG = "01930005-0000-7000-8000-00000000000a"
TASK = "01930005-0000-7000-8000-00000000000b"
SESSION = "01930005-0000-7000-8000-00000000000c"
IDENTITY = "01930005-0000-7000-8000-00000000000d"
OWNER = "01930005-0000-7000-8000-00000000000e"
TAG = "t" * 43
WORKGROUP_KEY = bytes(range(32))
KEYS = automerge.keys_of(WORKGROUP_KEY)
GUARD = "github-actions[bot]"
A38 = "A38 / report (develop)"
SETTINGS = WorkgroupSettings(frozenset(), (), False)
ANSWERS = object()
"""`[ANSWERS, [a, b, ...]]` as a route: GitHub answers a, then b, ...; the last answer stays."""
SENTINEL: Any = object()
GUARD_SYNC = automerge.guard_sync
"""The guard's readers themselves (the facts' tests replace them, `_guard_read`)."""


def key_of(byte: int) -> str:
    """A b64u key of 32 bytes (43 characters) as the contract's `b64u_32`."""
    return base64.urlsafe_b64encode(bytes([byte]) * 32).decode().rstrip("=")


ATTEMPT_ID = "01930005-0000-7000-8000-0000000000f1"


class Answer:
    def __init__(self, data: Any, status: int = 200) -> None:
        self.data = data
        self.status = status
        self.headers: dict[str, str] = {}


class FakeClient:
    """GitHub as the reader sees it: `routes` maps `(method, path)` (and `("ITEMS", path)` for lists) to an answer or
    an exception; every call is recorded in `calls`."""

    api_url = "https://api.github.com"

    def __init__(self, routes: dict[tuple[str, str], Any] | None = None) -> None:
        self.routes = dict(routes or {})
        self.calls: list[tuple[str, str, Any]] = []
        self.bot_id: int | None = None
        self.company_app: str | None = None

    def _found(self, key: tuple[str, str]) -> Any:
        found = self.routes.get(key)
        if isinstance(found, list) and found and found[0] is ANSWERS:
            found = found[1].pop(0) if len(found[1]) > 1 else found[1][0]
        if isinstance(found, BaseException):
            raise found
        return found

    async def request(self, method: str, path: str, *, body: Any = None, params: Any = None, **_: Any) -> Answer:
        self.calls.append((method, path, body if body is not None else params))
        if (method, path) not in self.routes:
            raise GitHubError("not_found", status=404)
        return Answer(self._found((method, path)))

    async def items(self, path: str, *, key: str | None = None, max_pages: int = 100, query: Any = None) -> list[Any]:
        self.calls.append(("ITEMS", path, key))
        if ("ITEMS", path) not in self.routes:
            raise GitHubError("not_found", status=404)
        return list(self._found(("ITEMS", path)) or [])

    def paths(self, method: str) -> list[str]:
        return [path for found, path, _ in self.calls if found == method]


def pull_data(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "state": "open",
        "merged": False,
        "draft": False,
        "mergeable": True,
        "mergeable_state": "clean",
        "changed_files": 1,
        "merge_commit_sha": MERGE,
        "head": {"sha": HEAD, "ref": "feature-x", "repo": {"full_name": REPO}},
        "base": {"ref": "develop", "repo": {"full_name": REPO, "default_branch": "main"}},
    }
    data.update(changes)
    return data


def contents(data: Any) -> dict[str, Any]:
    return {"content": base64.b64encode(json.dumps(data).encode()).decode()}


CONFIG: dict[str, Any] = {
    "schema": "pr-guard/v1",
    "a38": {"enforce": [], "exclude": ["main"], "default": "enforce"},
    "auto_merge": {"bases": ["develop"], "protected_paths": ["deploy/**"]},
    "one_review_authors": ["solo"],
}


def run(name: str, conclusion: str | None = "success", status: str = "completed") -> dict[str, Any]:
    return {"name": name, "status": status, "conclusion": conclusion}


def status(context: str, state: str = "success", creator: str = GUARD) -> dict[str, Any]:
    return {"context": context, "state": state, "creator": {"login": creator}}


def commit_routes(
    sha: str, runs: list[dict[str, Any]], statuses: list[dict[str, Any]], *, total: int | None = None
) -> dict[tuple[str, str], Any]:
    return {
        ("ITEMS", f"/repos/{REPO}/commits/{sha}/check-runs"): runs,
        ("GET", f"/repos/{REPO}/commits/{sha}/status"): {
            "sha": sha,
            "statuses": [{"context": s["context"], "state": s["state"]} for s in statuses],
            "total_count": len(statuses) if total is None else total,
        },
        ("ITEMS", f"/repos/{REPO}/commits/{sha}/statuses"): statuses,
    }


def review(user: str | None, state: str, commit: str = HEAD, ident: int = 1) -> dict[str, Any]:
    return {"id": ident, "user": None if user is None else {"login": user}, "state": state, "commit_id": commit}


def routes(
    *,
    pull: dict[str, Any] | None = None,
    config: Any = CONFIG,
    runs: list[dict[str, Any]] | None = None,
    statuses: list[dict[str, Any]] | None = None,
    merge_runs: list[dict[str, Any]] | None = None,
    reviews: list[dict[str, Any]] | None = None,
    files: list[dict[str, Any]] | None = None,
) -> dict[tuple[str, str], Any]:
    """Every answer of one read of the facts of a pull request whose every condition holds."""
    found: dict[tuple[str, str], Any] = {
        ("GET", f"/repos/{REPO}/pulls/5"): pull or pull_data(),
        ("GET", f"/repos/{REPO}/contents/.github/pr-guard.json"): contents(config),
        ("ITEMS", f"/repos/{REPO}/pulls/5/reviews"): reviews if reviews is not None else [review("person", "APPROVED")],
        ("ITEMS", f"/repos/{REPO}/pulls/5/files"): files if files is not None else [{"filename": "src/app.py"}],
        ("GET", f"/repos/{REPO}/commits/{HEAD}"): {"commit": {"committer": {"date": "2026-12-11T10:00:00Z"}}},
    }
    found.update(
        commit_routes(
            HEAD,
            runs if runs is not None else [run("lint")],
            statuses if statuses is not None else [status(A38), status("agent/migrations")],
        )
    )
    found.update(commit_routes(MERGE, merge_runs if merge_runs is not None else [run("test")], []))
    return found


TARGET = automerge.Target(WG, 1, TAG, TASK, SESSION, REPO, 5, KEYS)
ORDER = automerge.Order(IDENTITY, (".github/workflows/**",), frozenset({"main", "staging"}), (), None)


@pytest.fixture(autouse=True)
def _guard_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard's own readers (`guard_sync`) are proved on their own below; here they answer a pull request without a
    hold and a clean Review 2, and the base declares migration series."""
    monkeypatch.setattr(automerge, "guard_sync", lambda api, repo, number, head, config: ("none", "clean"))

    async def declared(client: Any, repo: str, ref: str) -> tuple[Any, ...]:
        return ("runner",)

    monkeypatch.setattr(migration_numbers, "read_series", declared)


def facts_read(client: Any, order: automerge.Order = ORDER, settings: WorkgroupSettings = SETTINGS) -> Any:
    async def body() -> automerge.Read:
        return await automerge.read_facts(client, pool=None, settings=settings, target=TARGET, order=order)

    return asyncio.run(body())


PASSING = {
    "open": True,
    "draft": False,
    "fork": False,
    "draft_hold": "none",
    "base_listed": True,
    "base_release": False,
    "base_default": False,
    "base_excluded": False,
    "base_release_rule": False,
    "guard": "success",
    "review2": "clean",
    "checks": "success",
    "migrations": "success",
    "mergeable": True,
    "changes_requested": False,
    "criteria": True,
    "protected": False,
    "approvals": 1,
    "named_checks": "none",
    "head_at": "2026-12-11T10:00:00.000Z",
}


# --- the order ------------------------------------------------------------------------------------------------------


def order_json(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "identity_id": IDENTITY,
        "protected_paths": [".github/workflows/**"],
        "release_bases": ["staging", "main"],
        "checks": [],
        "attempt": None,
    }
    found.update(changes)
    return {key: value for key, value in found.items() if value is not ...}


def test_an_order_in_its_form_is_read_with_its_attempt() -> None:
    assert automerge.order_of(order_json()) == ORDER
    attempt = {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": key_of(2)}
    found = automerge.order_of(order_json(checks=["e2e"], attempt=attempt))
    assert found is not None
    assert found.checks == ("e2e",)
    assert found.attempt == automerge.Attempt(ATTEMPT_ID, key_of(1), key_of(2))


@pytest.mark.parametrize(
    "changes",
    [
        {"identity_id": ...},
        {"identity_id": "not-a-uuid"},
        {"identity_id": 5},
        {"protected_paths": ...},
        {"protected_paths": []},
        {"protected_paths": ["x"] * 65},
        {"protected_paths": [""]},
        {"protected_paths": [1]},
        {"release_bases": ...},
        {"release_bases": []},
        {"release_bases": ["x"] * 17},
        {"checks": ...},
        {"checks": ["x"] * 21},
        {"checks": "e2e"},
        {"attempt": ...},
        {"attempt": {"id": ATTEMPT_ID}},
        {"attempt": "x"},
    ],
)
def test_an_order_that_misses_a_field_or_holds_one_out_of_form_is_no_order(changes: dict[str, Any]) -> None:
    """ADR-820 section 4: the device fills in no default of its own (`decision_missing`)."""
    assert automerge.order_of(order_json(**changes)) is None


def test_no_mapping_is_no_order() -> None:
    assert automerge.order_of(None) is None
    assert automerge.order_of([order_json()]) is None


@pytest.mark.parametrize(
    "value",
    [
        None,
        "x",
        {"id": "x", "head_key": key_of(1), "facts_key": key_of(2)},
        {"id": ATTEMPT_ID, "head_key": "short", "facts_key": key_of(2)},
        {"id": ATTEMPT_ID, "head_key": 5, "facts_key": key_of(2)},
        {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": 5},
        {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": "short"},
        {"id": 7, "head_key": key_of(1), "facts_key": key_of(2)},
    ],
)
def test_an_attempt_out_of_form_is_none(value: Any) -> None:
    assert automerge.attempt_of(value) is None


# --- the keys -------------------------------------------------------------------------------------------------------


def test_the_keys_are_opaque_and_bind_head_facts_and_link() -> None:
    """04-crypto.md section 4.11b as the conflict key: each under its own key of the epoch."""
    head = prnotice.head_key(KEYS.head, head_sha=HEAD, tag=TAG)
    assert automerge.KEY_RE.fullmatch(head)
    assert head == prnotice.head_key(KEYS.head, head_sha=HEAD, tag=TAG)
    assert head != prnotice.head_key(KEYS.head, head_sha=OTHER, tag=TAG)
    assert head != prnotice.head_key(KEYS.head, head_sha=HEAD, tag="u" * 43)
    assert head != prnotice.head_key(KEYS.facts, head_sha=HEAD, tag=TAG)  # each key has its own label
    assert KEYS.head != prnotice.conflict_mac_key(WORKGROUP_KEY)
    facts = prnotice.facts_key(KEYS.facts, facts=PASSING, head_sha=HEAD, tag=TAG)
    assert automerge.KEY_RE.fullmatch(facts)
    assert facts == prnotice.facts_key(KEYS.facts, facts=dict(PASSING), head_sha=HEAD, tag=TAG)
    assert facts != prnotice.facts_key(KEYS.facts, facts={**PASSING, "approvals": 2}, head_sha=HEAD, tag=TAG)
    assert facts != prnotice.facts_key(KEYS.facts, facts=PASSING, head_sha=OTHER, tag=TAG)
    with pytest.raises(CryptoError):
        prnotice.head_key(KEYS.head, head_sha="not-a-sha", tag=TAG)
    with pytest.raises(CryptoError):
        prnotice.facts_key(KEYS.facts, facts={"x": 0.5}, head_sha=HEAD, tag=TAG)


# --- the facts ------------------------------------------------------------------------------------------------------


def test_every_fact_of_a_pull_request_whose_conditions_hold() -> None:
    client = FakeClient(routes())
    found = facts_read(client)
    assert found.head_sha == HEAD
    facts = dict(found.facts)
    head_key, facts_key = facts.pop("head_key"), facts.pop("facts_key")
    assert facts == PASSING
    assert head_key == prnotice.head_key(KEYS.head, head_sha=HEAD, tag=TAG)
    assert facts_key == prnotice.facts_key(KEYS.facts, facts=PASSING, head_sha=HEAD, tag=TAG)
    # the trusted file of the default branch's tip, and the head read again after every other read
    assert ("GET", f"/repos/{REPO}/contents/.github/pr-guard.json", {"ref": "main"}) in client.calls
    assert client.paths("GET").count(f"/repos/{REPO}/pulls/5") == 2
    assert client.paths("PUT") == []  # reading the facts never merges


def test_the_same_head_and_facts_read_twice_give_the_same_keys() -> None:
    assert facts_read(FakeClient(routes())).facts == facts_read(FakeClient(routes())).facts


@pytest.mark.parametrize(
    ("pull", "expected"),
    [
        ({"state": "closed"}, {"open": False}),
        ({"merged": True}, {"open": False}),
        ({"draft": True}, {"draft": True}),
        ({"mergeable": None}, {"mergeable": False}),
        ({"mergeable": False, "mergeable_state": "dirty"}, {"mergeable": False}),
        ({"mergeable_state": "blocked"}, {"mergeable": False}),
        ({"mergeable_state": "unstable"}, {"mergeable": False}),
    ],
)
def test_the_state_of_the_pull_request(pull: dict[str, Any], expected: dict[str, Any]) -> None:
    facts = facts_read(FakeClient(routes(pull=pull_data(**pull)))).facts
    assert {key: facts[key] for key in expected} == expected


@pytest.mark.parametrize(
    "head_repo",
    [{"full_name": "someone/app"}, None, {"full_name": None}],
)
def test_a_fork_and_a_deleted_fork_are_forks(head_repo: Any) -> None:
    pull = pull_data(head={"sha": HEAD, "ref": "feature-x", "repo": head_repo})
    assert facts_read(FakeClient(routes(pull=pull))).facts["fork"] is True


def test_the_same_repository_in_another_case_is_no_fork() -> None:
    pull = pull_data(head={"sha": HEAD, "ref": "feature-x", "repo": {"full_name": REPO.lower()}})
    assert facts_read(FakeClient(routes(pull=pull))).facts["fork"] is False


def base(ref: str, default: str = "main") -> dict[str, Any]:
    return {"ref": ref, "repo": {"full_name": REPO, "default_branch": default}}


@pytest.mark.parametrize(
    ("base_part", "expected"),
    [
        (
            base("main"),
            {
                "base_listed": False,
                "base_release": True,
                "base_default": True,
                "base_excluded": True,
                "base_release_rule": True,
            },
        ),
        (base("staging"), {"base_listed": False, "base_release": True, "base_release_rule": True}),
        (base("develop", "develop"), {"base_listed": True, "base_default": True, "base_release": False}),
        (base("other"), {"base_listed": False, "base_release": False, "base_release_rule": False}),
    ],
)
def test_the_base_facts(base_part: dict[str, Any], expected: dict[str, Any]) -> None:
    """A release base the hub names, the default branch, a base of `a38.exclude` and of the release rule, and the bases
    the trusted file lists."""
    facts = facts_read(FakeClient(routes(pull=pull_data(base=base_part)))).facts
    assert {key: facts[key] for key in expected} == expected


def test_without_a_trusted_file_only_develop_is_listed() -> None:
    client = FakeClient(routes())
    del client.routes[("GET", f"/repos/{REPO}/contents/.github/pr-guard.json")]
    facts = facts_read(client).facts
    assert (facts["base_listed"], facts["base_excluded"]) == (True, False)
    client = FakeClient(routes(pull=pull_data(base=base("feature-base"))))
    del client.routes[("GET", f"/repos/{REPO}/contents/.github/pr-guard.json")]
    assert facts_read(client).facts["base_listed"] is False
    sections = FakeClient(routes(config={**CONFIG, "auto_merge": {}}))
    assert facts_read(sections).facts["base_listed"] is True
    no_section = FakeClient(routes(config={key: value for key, value in CONFIG.items() if key != "auto_merge"}))
    facts = facts_read(no_section).facts
    assert (facts["base_listed"], facts["base_excluded"]) == (True, False)
    protected = FakeClient(routes(files=[{"filename": "deploy/a.yaml"}], config={**CONFIG, "auto_merge": {}}))
    assert facts_read(protected).facts["protected"] is False  # the repository names no protected path of its own


def test_the_default_branch_is_read_when_the_pull_request_names_none() -> None:
    client = FakeClient(routes(pull=pull_data(base={"ref": "develop", "repo": {"full_name": REPO}})))
    client.routes[("GET", f"/repos/{REPO}")] = {"default_branch": "develop"}
    assert facts_read(client).facts["base_default"] is True
    client.routes[("GET", f"/repos/{REPO}")] = {"default_branch": None}
    with pytest.raises(GitHubError):
        facts_read(client)


def test_a_base_ref_out_of_form_is_no_facts() -> None:
    with pytest.raises(GitHubError):
        facts_read(FakeClient(routes(pull=pull_data(base={"ref": None, "repo": {"default_branch": "main"}}))))


@pytest.mark.parametrize(
    "config",
    [
        [1],
        {**CONFIG, "auto_merge": []},
        {**CONFIG, "auto_merge": {"bases": "develop"}},
        {**CONFIG, "auto_merge": {"protected_paths": [1]}},
        {**CONFIG, "auto_merge": {"bases": ["develop"], "merge": True}},
        {**CONFIG, "a38": {**CONFIG["a38"], "exclude": "main"}},
        {**CONFIG, "schema": "pr-guard/v2"},
        {key: value for key, value in CONFIG.items() if key != "schema"},
    ],
)
def test_a_trusted_file_out_of_form_is_no_facts(config: Any) -> None:
    """The guard's own schema (`load_pr_guard_config`) reads the file: what the guard refuses gives no facts."""
    with pytest.raises(automerge.Unread):
        facts_read(FakeClient(routes(config=config)))


@pytest.mark.parametrize("content", [{"content": "!!!"}, {"content": base64.b64encode(b"\xff").decode()}, {}, []])
def test_a_trusted_file_that_is_no_json_file_is_no_facts(content: Any) -> None:
    client = FakeClient(routes())
    client.routes[("GET", f"/repos/{REPO}/contents/.github/pr-guard.json")] = content
    with pytest.raises(automerge.Unread):
        facts_read(client)


def test_a_trusted_file_github_does_not_answer_is_no_facts() -> None:
    client = FakeClient(routes())
    client.routes[("GET", f"/repos/{REPO}/contents/.github/pr-guard.json")] = GitHubError("server_error", status=502)
    with pytest.raises(GitHubError):
        facts_read(client)


def test_the_release_rule_bases_are_the_policys_bases_with_named_heads(monkeypatch: pytest.MonkeyPatch) -> None:
    assert automerge.release_rule_bases() == frozenset({"staging", "main"})

    def broken() -> Any:
        raise approval_policy.PolicyInvalid("gone")

    monkeypatch.setattr(approval_policy, "load", broken)
    assert automerge.release_rule_bases() is None
    facts = facts_read(FakeClient(routes())).facts
    assert (facts["base_release_rule"], facts["guard"]) == (True, "failure")  # unread: the failing values


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ([status(A38)], "success"),
        ([status(A38, "failure")], "failure"),
        ([status(A38, "error")], "failure"),
        ([status(A38, "pending")], "pending"),
        ([], "missing"),
        ([status(A38, creator="someone")], "missing"),
        ([status(A38, "pending"), status(A38)], "pending"),
        ([status("A38 / report (main)")], "missing"),
    ],
)
def test_the_guards_status_counts_only_from_its_accounts_and_the_newest_first(
    statuses: list[dict[str, Any]], expected: str
) -> None:
    assert facts_read(FakeClient(routes(statuses=statuses))).facts["guard"] == expected


def test_a_guard_status_github_does_not_answer_is_a_failure() -> None:
    client = FakeClient(routes())
    client.routes[("ITEMS", f"/repos/{REPO}/commits/{HEAD}/statuses")] = GitHubError("server_error", status=500)
    assert facts_read(client).facts["guard"] == "failure"


@pytest.mark.parametrize(
    ("runs", "merge_runs", "expected"),
    [
        ([run("lint")], [run("test")], "success"),
        ([run("lint", "failure")], [run("test")], "failure"),
        ([run("lint", "cancelled")], [run("test")], "failure"),
        ([run("lint", "timed_out")], [run("test")], "failure"),
        ([run("lint", None, "in_progress")], [run("test")], "pending"),
        ([run("lint", None, "queued")], [run("test")], "pending"),
        ([run("lint")], [run("test", "failure")], "failure"),
        ([run("lint")], [run("test", None, "in_progress")], "pending"),
        ([run("lint", "skipped")], [], "success"),
    ],
)
def test_the_checks_of_the_head_and_of_the_merge_commit(
    runs: list[dict[str, Any]], merge_runs: list[dict[str, Any]], expected: str
) -> None:
    """Red, cancelled and running checks on either commit keep the merge away (Ready's reading)."""
    assert facts_read(FakeClient(routes(runs=runs, merge_runs=merge_runs))).facts["checks"] == expected


def test_no_check_at_all_is_none_and_a_red_status_fails() -> None:
    assert facts_read(FakeClient(routes(runs=[], statuses=[], merge_runs=[]))).facts["checks"] == "none"
    red = facts_read(FakeClient(routes(statuses=[status(A38), status("ci", "error")]))).facts
    assert red["checks"] == "failure"


def test_without_a_merge_commit_only_the_heads_checks_count() -> None:
    for merge_sha in (None, HEAD, "nonsense"):
        client = FakeClient(routes(pull=pull_data(merge_commit_sha=merge_sha), merge_runs=[run("test", "failure")]))
        assert facts_read(client).facts["checks"] == "success"
        assert f"/repos/{REPO}/commits/{MERGE}/status" not in client.paths("GET")


def test_checks_read_in_part_or_not_at_all_are_a_failure() -> None:
    cut = FakeClient(routes())
    cut.routes.update(commit_routes(HEAD, [run("lint")], [status(A38)], total=500))
    facts = facts_read(cut).facts
    assert (facts["checks"], facts["migrations"]) == ("failure", "failure")
    gone = FakeClient(routes())
    gone.routes[("GET", f"/repos/{REPO}/commits/{MERGE}/status")] = GitHubError("server_error", status=500)
    facts = facts_read(gone).facts
    assert (facts["checks"], facts["migrations"]) == ("failure", "success")
    named = replace(ORDER, checks=("lint",))
    assert facts_read(gone, named).facts["named_checks"] == "failure"


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ([status(A38), status("agent/migrations")], "success"),
        ([status(A38), status("agent/migrations", "failure")], "failure"),
        ([status(A38), status("agent/migrations", "error")], "failure"),
        ([status(A38), status("agent/migrations", "pending")], "pending"),
        ([status(A38)], "missing"),
    ],
)
def test_the_migration_status_of_a_declaring_base(statuses: list[dict[str, Any]], expected: str) -> None:
    assert facts_read(FakeClient(routes(statuses=statuses))).facts["migrations"] == expected


def test_a_base_without_a_declaration_is_undeclared_and_one_out_of_form_needs_the_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def none(client: Any, repo: str, ref: str) -> tuple[Any, ...]:
        return ()

    monkeypatch.setattr(migration_numbers, "read_series", none)
    assert facts_read(FakeClient(routes(statuses=[status(A38)]))).facts["migrations"] == "undeclared"

    async def broken(client: Any, repo: str, ref: str) -> tuple[Any, ...]:
        raise migration_numbers.SeriesError("/series")

    monkeypatch.setattr(migration_numbers, "read_series", broken)
    assert facts_read(FakeClient(routes(statuses=[status(A38)]))).facts["migrations"] == "missing"

    async def unread(client: Any, repo: str, ref: str) -> tuple[Any, ...]:
        raise GitHubError("server_error", status=500)

    monkeypatch.setattr(migration_numbers, "read_series", unread)
    assert facts_read(FakeClient(routes())).facts["migrations"] == "failure"


@pytest.mark.parametrize(
    ("names", "runs", "statuses", "expected"),
    [
        (("e2e",), [run("e2e")], [], "success"),
        (("e2e",), [], [status("e2e")], "success"),
        (("e2e",), [run("lint")], [], "missing"),
        (("e2e",), [run("e2e", "failure")], [], "failure"),
        (("e2e",), [run("e2e", None, "in_progress")], [], "pending"),
        (("e2e", "deploy"), [run("e2e", None, "in_progress")], [], "missing"),
        (("e2e", "deploy"), [run("e2e", "failure")], [], "failure"),
        (("e2e", "deploy"), [run("e2e"), run("deploy")], [], "success"),
        (("e2e",), [run("e2e"), run("e2e", "failure")], [], "failure"),
    ],
)
def test_the_named_checks(
    names: tuple[str, ...], runs: list[dict[str, Any]], statuses: list[dict[str, Any]], expected: str
) -> None:
    assert automerge.named_state(names, runs, statuses) == expected
    assert automerge.named_state((), runs, statuses) == "none"


def test_the_named_checks_are_read_on_the_head_and_the_merge_commit() -> None:
    order = replace(ORDER, checks=("test",))
    assert facts_read(FakeClient(routes()), order).facts["named_checks"] == "success"  # the merge commit's run
    assert facts_read(FakeClient(routes(merge_runs=[])), order).facts["named_checks"] == "missing"


@pytest.mark.parametrize(
    ("reviews", "expected"),
    [
        ([], False),
        ([("a", "CHANGES_REQUESTED", HEAD)], True),
        ([("a", "CHANGES_REQUESTED", OTHER)], True),
        ([("a", "CHANGES_REQUESTED", HEAD), ("a", "COMMENTED", HEAD)], True),
        ([("a", "CHANGES_REQUESTED", HEAD), ("a", "APPROVED", HEAD)], False),
        ([("a", "CHANGES_REQUESTED", HEAD), ("a", "DISMISSED", HEAD)], False),
        ([("a", "CHANGES_REQUESTED", HEAD), ("b", "APPROVED", HEAD)], True),
        ([(None, "CHANGES_REQUESTED", HEAD)], True),
        ([("a", "PENDING", HEAD)], False),
    ],
)
def test_a_request_for_changes_counts_while_it_is_its_authors_newest(
    reviews: list[tuple[str | None, str, str | None]], expected: bool
) -> None:
    assert automerge.changes_requested(reviews) is expected


def test_reviews_give_the_request_for_changes_and_the_approvals_of_the_head() -> None:
    reviews = [
        review("a", "APPROVED", ident=1),
        review("b", "APPROVED", OTHER, ident=2),
        review("c", "CHANGES_REQUESTED", ident=3),
        review("c", "COMMENTED", ident=4),
    ]
    facts = facts_read(FakeClient(routes(reviews=reviews))).facts
    assert (facts["approvals"], facts["changes_requested"]) == (1, True)
    many = [review(f"p{n}", "APPROVED", ident=n + 1) for n in range(120)]
    assert facts_read(FakeClient(routes(reviews=many))).facts["approvals"] == automerge.MAX_APPROVALS


def test_reviews_github_does_not_answer_request_changes_and_approve_nothing() -> None:
    client = FakeClient(routes())
    client.routes[("ITEMS", f"/repos/{REPO}/pulls/5/reviews")] = GitHubError("server_error", status=500)
    facts = facts_read(client).facts
    assert (facts["changes_requested"], facts["approvals"]) == (True, 0)


@pytest.mark.parametrize(
    ("files", "changed", "order_paths", "expected"),
    [
        ([{"filename": "src/app.py"}], 1, (".github/workflows/**",), False),
        ([{"filename": ".github/workflows/ci.yaml"}], 1, (".github/workflows/**",), True),
        ([{"filename": "deploy/prod/a.yaml"}], 1, (".github/workflows/**",), True),  # the repository's own list
        ([{"filename": "src/x.py", "previous_filename": ".github/pr-guard.json"}], 1, (".github/pr-guard.json",), True),
        ([{"filename": "src/app.py"}, {"filename": "b"}], 3, (".github/workflows/**",), True),  # cut by GitHub
        ([{"filename": "src/app.py"}], "many", (".github/workflows/**",), True),
        ([{"filename": "src/app.py"}], 0, (".github/workflows/**",), False),
    ],
)
def test_a_changed_protected_path_or_a_cut_list_is_protected(
    files: list[dict[str, Any]], changed: Any, order_paths: tuple[str, ...], expected: bool
) -> None:
    order = replace(ORDER, protected_paths=order_paths)
    facts = facts_read(FakeClient(routes(pull=pull_data(changed_files=changed), files=files)), order).facts
    assert facts["protected"] is expected


def test_a_file_list_of_githubs_bound_or_one_that_does_not_read_is_protected() -> None:
    many = [{"filename": f"src/{n}.py"} for n in range(automerge.MAX_FILES)]
    client = FakeClient(routes(pull=pull_data(changed_files=automerge.MAX_FILES), files=many))
    assert facts_read(client).facts["protected"] is True
    gone = FakeClient(routes())
    gone.routes[("ITEMS", f"/repos/{REPO}/pulls/5/files")] = GitHubError("server_error", status=500)
    assert facts_read(gone).facts["protected"] is True


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        (".github/workflows/**", ".github/workflows/ci.yaml", True),
        (".github/workflows/**", ".github/workflows/sub/ci.yaml", True),
        (".github/workflows/**", ".github/workflowsx/ci.yaml", False),
        (".github/pr-guard.json", ".github/pr-guard.json", True),
        (".github/pr-guard.json", "x/.github/pr-guard.json", False),
        ("src/agent_cli/a38_*.py", "src/agent_cli/a38_guard.py", True),
        ("src/agent_cli/a38_*.py", "src/agent_cli/sub/a38_guard.py", False),
        ("src/*.py", "src/a/b.py", False),  # `*` stays within one path segment
        ("docs/a?.md", "docs/ab.md", True),
        ("docs/a?.md", "docs/a/.md", False),
        ("*.pem", "deep/key.pem", True),
        ("contracts", "contracts/api/x.json", True),
        ("/contracts/", "contracts/api/x.json", True),
        ("contracts", "contractsx", False),
        ("**/secret.txt", "a/b/secret.txt", True),
        ("**/secret.txt", "secret.txt", True),
        ("src/**/automerge.py", "src/agent_runner/github/automerge.py", True),
        ("src/**/automerge.py", "src/automerge.py", True),
        ("/", "anything", False),
        ("a.b", "axb", False),
    ],
)
def test_the_protected_patterns_match_like_gitignore(pattern: str, path: str, expected: bool) -> None:
    assert automerge.matches([path], [pattern]) is expected


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"commit": {"committer": {"date": "2026-12-11T10:00:00Z"}}}, "2026-12-11T10:00:00.000Z"),
        ({"commit": {"committer": {"date": "2026-12-11T12:00:00.123456+02:00"}}}, "2026-12-11T10:00:00.123Z"),
    ],
)
def test_the_time_of_the_head_commit(data: dict[str, Any], expected: str) -> None:
    client = FakeClient(routes())
    client.routes[("GET", f"/repos/{REPO}/commits/{HEAD}")] = data
    assert facts_read(client).facts["head_at"] == expected


@pytest.mark.parametrize("answer", [{"commit": {}}, GitHubError("server_error", status=500), "x"])
def test_a_head_time_that_does_not_read_is_the_time_of_the_read(answer: Any) -> None:
    client = FakeClient(routes())
    client.routes[("GET", f"/repos/{REPO}/commits/{HEAD}")] = answer
    before = datetime.now(UTC).replace(microsecond=0)
    found = datetime.fromisoformat(facts_read(client).facts["head_at"].replace("Z", "+00:00"))
    assert before <= found <= datetime.now(UTC)


def test_the_merge_criteria_hold_for_the_merge_account(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-094 sections 5-6 with the verdicts and committers this device knows; the merger is no session."""
    verdict = store.Verdict("v1", "reviewer", TASK, HEAD, "passed", "review", datetime.now(UTC))
    shown: list[Any] = []

    async def committers(conn: Any, wg_id: str, shas: set[str]) -> set[str]:
        shown.append(("committers", wg_id, shas))
        return {"reviewer"}

    async def verdicts(conn: Any, wg_id: str, repo: str, number: int, task_id: Any = None, **kw: Any) -> list[Any]:
        shown.append(("verdicts", wg_id, repo, number, kw))
        return [verdict]

    @asynccontextmanager
    async def connected(pool: Any) -> AsyncIterator[Any]:
        yield SimpleNamespace()

    monkeypatch.setattr(store, "committers", committers)
    monkeypatch.setattr(store, "verdicts", verdicts)
    monkeypatch.setattr(automerge, "store_session", connected)
    client = FakeClient(routes())
    client.routes[("ITEMS", f"/repos/{REPO}/pulls/5/commits")] = [{"sha": HEAD.upper()}]
    one = replace(SETTINGS, merge_criteria=MergeCriteria(passed_verdicts=1))
    assert facts_read(client, settings=one).facts["criteria"] is True
    assert shown == [("committers", WG, {HEAD}), ("verdicts", WG, REPO, 5, {"kept": True})]
    # with separate duties the verdict of a session that wrote the pull request does not count
    assert facts_read(client, settings=replace(one, separate_duties=True)).facts["criteria"] is False
    assert facts_read(client, settings=replace(SETTINGS, separate_duties=True)).facts["criteria"] is True
    two = replace(SETTINGS, merge_criteria=MergeCriteria(passed_verdicts=2))
    assert facts_read(client, settings=two).facts["criteria"] is False
    green = replace(SETTINGS, merge_criteria=MergeCriteria(checks_green=True))
    assert facts_read(client, settings=green).facts["criteria"] is True
    red = FakeClient(routes(runs=[run("lint", "failure")]))
    assert facts_read(red, settings=green).facts["criteria"] is False
    approved = replace(SETTINGS, merge_criteria=MergeCriteria(github_approvals=1))
    assert facts_read(client, settings=approved).facts["criteria"] is True
    assert facts_read(FakeClient(routes(reviews=[])), settings=approved).facts["criteria"] is False
    client.routes[("ITEMS", f"/repos/{REPO}/pulls/5/commits")] = GitHubError("server_error", status=500)
    assert facts_read(client, settings=one).facts["criteria"] is False


def test_a_head_that_moved_while_the_facts_were_read_is_no_facts() -> None:
    client = FakeClient(routes())
    moved = pull_data(head={"sha": OTHER, "ref": "feature-x", "repo": {"full_name": REPO}})
    client.routes[("GET", f"/repos/{REPO}/pulls/5")] = [ANSWERS, [pull_data(), moved]]
    with pytest.raises(automerge.Moved):
        facts_read(client)


def test_the_guards_facts_come_from_its_readers_and_a_transient_failure_is_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Any] = []

    def held(api: Any, repo: str, number: int, head: str, config: Any) -> tuple[str, str]:
        seen.append((type(api).__name__, repo, number, head, config))
        return "held", "defects"

    monkeypatch.setattr(automerge, "guard_sync", held)
    facts = facts_read(FakeClient(routes())).facts
    assert (facts["draft_hold"], facts["review2"]) == ("held", "defects")
    assert seen == [("FactsApi", REPO, 5, HEAD, CONFIG)]

    def transient(api: Any, repo: str, number: int, head: str, config: Any) -> tuple[str, str]:
        raise Transient(GitHubError("rate_limited", retryable=True))

    monkeypatch.setattr(automerge, "guard_sync", transient)
    with pytest.raises(GitHubError):
        facts_read(FakeClient(routes()))


# --- the guard's readers --------------------------------------------------------------------------------------------


def test_the_guards_interface_names_the_app_or_the_account() -> None:
    async def body() -> None:
        loop = asyncio.get_running_loop()
        client: Any = FakeClient({("GET", "/user"): {"id": 9, "login": "merger"}})
        api = automerge.FactsApi(client, loop)
        assert await asyncio.to_thread(api.resolve_own_user) == (9, "merger")
        client.routes[("GET", "/user")] = {"id": "9", "login": "merger"}
        with pytest.raises(GuardError):
            await asyncio.to_thread(api.resolve_own_user)
        client.routes[("GET", "/user")] = ["x"]
        with pytest.raises(GuardError):
            await asyncio.to_thread(api.resolve_own_user)
        del client.routes[("GET", "/user")]
        with pytest.raises(GuardError):
            await asyncio.to_thread(api.resolve_own_user)
        client.company_app, client.bot_id = "dfx-merge", 77
        assert await asyncio.to_thread(api.resolve_own_user) == (77, "dfx-merge[bot]")

    asyncio.run(body())


HOLD = a38_guard.DraftHold(actor_id=5, login="person", created_at="2026-12-11T10:00:00Z")


@pytest.mark.parametrize(
    ("status_word", "hold", "first_head", "first_at", "expected"),
    [
        ("unavailable", None, "", "", "unavailable"),
        ("pending", None, "", "", "pending"),
        ("broken", None, "", "", "unavailable"),
        ("ok", None, "", "", "none"),
        ("ok", HOLD, "", "", "held"),
        ("ok", HOLD, HEAD, "2026-12-11T11:00:00Z", "none"),
        ("ok", HOLD, HEAD, "2026-12-11T10:00:00Z", "held"),
        ("ok", HOLD, HEAD, "2026-12-11T09:00:00Z", "held"),
        ("ok", HOLD, OTHER, "2026-12-11T11:00:00Z", "held"),
        ("ok", HOLD, HEAD, "", "held"),
        ("ok", HOLD, HEAD, "not a time", "held"),
        ("ok", replace(HOLD, created_at="not a time"), HEAD, "2026-12-11T11:00:00Z", "held"),
    ],
)
def test_the_draft_hold_as_lifecycle_reconciliation_classifies_it(
    status_word: str, hold: Any, first_head: str, first_at: str, expected: str
) -> None:
    """A hold is released only by a first-run review comment on exactly the head that is newer than the hold."""
    found = automerge.hold_state(status_word, hold, head=HEAD, first_head=first_head, first_created_at=first_at)
    assert found == expected


def second_run(defects: Any) -> dict[str, Any]:
    block = json.dumps({"schema": "a38-review/v2", "defects": defects})
    return {"body": f"<!-- A38-REVIEW:v1\n{block}\n-->"}


@pytest.mark.parametrize(
    ("status_word", "comment", "one_review", "expected"),
    [
        ("blocking", None, False, "defects"),
        ("clear", "zero", False, "clean"),
        ("clear", "two", False, "defects"),
        ("clear", "broken", False, "missing"),
        ("clear", None, False, "missing"),
        ("absent", None, False, "missing"),
        ("absent", None, True, "waived"),
        ("review is stale: aaaaaaa -> bbbbbbb", None, True, "waived"),
        ("review is stale: aaaaaaa -> bbbbbbb", None, False, "missing"),
        ("review ancestry unavailable", None, True, "missing"),
        ("blocking", None, True, "defects"),
    ],
)
def test_review_2_is_the_guards_newest_second_run(
    monkeypatch: pytest.MonkeyPatch, status_word: str, comment: Any, one_review: bool, expected: str
) -> None:
    """Stricter than the guard: a second run with any defect is `defects`, also when they do not block the merge."""
    parsed = {"zero": {"defects": 0}, "two": {"defects": 2}}

    def parse(body: str) -> dict[str, Any]:
        if body == "broken":
            raise a38_review.ReviewError("no block")
        return parsed[body]

    monkeypatch.setattr(a38_review, "parse_review_block", parse)
    monkeypatch.setattr(a38_review, "is_stale_review_reason", lambda reason: str(reason).startswith("review is stale"))
    found = None if comment is None else {"body": comment}
    assert automerge.review2_of(status_word, found, one_review) == expected


class StubApi:
    def __init__(self, user: Any = (11, "merger")) -> None:
        self.user = user

    def resolve_own_user(self) -> tuple[int, str]:
        if isinstance(self.user, BaseException):
            raise self.user
        found: tuple[int, str] = self.user
        return found


SNAP = a38_guard.PullSnapshot(
    repo=REPO,
    number=5,
    state="open",
    head_sha=HEAD,
    base_sha=OTHER,
    base_ref="develop",
    private=True,
    author_id=3,
    author_login="solo",
)


def guard_world(monkeypatch: pytest.MonkeyPatch, **answers: Any) -> list[Any]:
    """The guard's readers answering a head with a first and a clean second run and no hold; `answers` replaces one."""
    seen: list[Any] = []

    def answer(name: str, default: Any) -> Any:
        def reader(*args: Any, **kwargs: Any) -> Any:
            seen.append((name, kwargs))
            found = answers.get(name, default)
            if isinstance(found, BaseException):
                raise found
            return found

        return reader

    first = {"body": f"first {HEAD}", "created_at": "2026-12-11T11:00:00Z"}
    monkeypatch.setattr(a38_guard, "fetch_pull", answer("fetch_pull", SNAP))
    monkeypatch.setattr(a38_guard, "collect_comments", answer("collect_comments", [first]))
    monkeypatch.setattr(readme_only, "pull_markdown_and_guard_docs", answer("markdown", (False, False)))
    monkeypatch.setattr(a38_review, "review_rules_bound", answer("rules_bound", True))
    monkeypatch.setattr(a38_review, "_head_committed_at", answer("committed_at", "2026-12-11T09:00:00Z"))
    monkeypatch.setattr(a38_review, "_covering_review_heads", answer("covering", ({}, set(), set())))
    monkeypatch.setattr(a38_review, "select_review_comment", answer("select", (first, [])))
    monkeypatch.setattr(a38_review, "_second_run_selection", answer("second", ("clear", {"body": "zero"})))
    monkeypatch.setattr(a38_review, "_declared_sha", lambda body: HEAD)
    monkeypatch.setattr(a38_review, "parse_review_block", lambda body: {"defects": 0})
    monkeypatch.setattr(a38_guard, "load_draft_hold", answer("hold", ("ok", HOLD)))
    return seen


def test_the_guards_readers_give_the_hold_and_review_2(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = guard_world(monkeypatch)
    api: Any = StubApi()
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG) == ("none", "clean")  # the first run released the hold
    covering = next(kwargs for name, kwargs in seen if name == "covering")
    assert covering == {"base_sha": OTHER, "author_id": 3, "guard_user_id": 11}
    second = next(kwargs for name, kwargs in seen if name == "second")
    assert second["covered_at"] == {HEAD: "2026-12-11T09:00:00Z"}
    assert (second["head"], second["guard_user_id"], second["author_id"]) == (HEAD, 11, 3)
    hold = next(kwargs for name, kwargs in seen if name == "hold")
    assert hold == {"guard_user_id": 11}


def test_the_one_review_opener_is_read_from_the_trusted_file(monkeypatch: pytest.MonkeyPatch) -> None:
    guard_world(monkeypatch, second=("absent", None))
    api: Any = StubApi()
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG)[1] == "waived"
    assert GUARD_SYNC(api, REPO, 5, HEAD, {})[1] == "missing"


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        ({"fetch_pull": GuardError("gone")}, ("unavailable", "missing")),
        ({"rules_bound": None}, ("held", "missing")),
        ({"committed_at": None}, ("held", "missing")),
        ({"fetch_pull": replace(SNAP, head_sha=OTHER)}, ("held", "missing")),
        ({"collect_comments": GuardError("gone")}, ("held", "missing")),
        ({"select": (None, ["review completion comment missing"])}, ("held", "clean")),
        ({"hold": GuardError("timeline")}, ("unavailable", "clean")),
        ({"hold": ("unavailable", None)}, ("unavailable", "clean")),
        ({"hold": ("ok", None)}, ("none", "clean")),
    ],
)
def test_the_guards_readers_fail_closed(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any], expected: tuple[str, str]
) -> None:
    guard_world(monkeypatch, **answers)
    api: Any = StubApi()
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG) == expected


def test_the_guards_readers_fail_closed_without_their_own_user(monkeypatch: pytest.MonkeyPatch) -> None:
    guard_world(monkeypatch)
    api: Any = StubApi(GuardError("guard identity unavailable"))
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG) == ("unavailable", "missing")


@pytest.mark.parametrize("where", ["fetch_pull", "collect_comments", "hold"])
def test_a_transient_failure_of_the_guards_readers_is_raised(monkeypatch: pytest.MonkeyPatch, where: str) -> None:
    guard_world(monkeypatch, **{where: Transient(GitHubError("rate_limited", retryable=True))})
    api: Any = StubApi()
    with pytest.raises(Transient):
        GUARD_SYNC(api, REPO, 5, HEAD, CONFIG)


# --- the device's records and the merge -----------------------------------------------------------------------------


class Env:
    """The part of a `SessionEnv` the module uses, on the real store."""

    def __init__(self, pool: Any) -> None:
        self.context = SimpleNamespace(pool=pool)
        self.storage_key = bytes(32)
        self.lines: list[str] = []

    def log(self, text: str) -> None:
        self.lines.append(text)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Any]:
        async with store_session(self.context.pool) as conn, conn.transaction():
            yield conn


def with_env(store_dsn: str, body: Any) -> None:
    async def main() -> None:
        pool = await open_pool(store_dsn)
        try:
            await body(Env(pool))
        finally:
            await pool.close()

    asyncio.run(main())


async def rows(env: Any) -> list[tuple[Any, ...]]:
    async with env.transaction() as conn:
        cur = await conn.execute(
            "SELECT id::text, task_id::text, outcome, code, done_at IS NOT NULL, reported_at IS NOT NULL"
            " FROM runner.auto_merge_attempt ORDER BY created_at, id"
        )
        return list(await cur.fetchall())


ATTEMPT = automerge.Attempt(ATTEMPT_ID, prnotice.head_key(KEYS.head, head_sha=HEAD, tag=TAG), key_of(9))


def read_as(head: str = HEAD, facts_key: str = ATTEMPT.facts_key) -> automerge.Read:
    head_key = prnotice.head_key(KEYS.head, head_sha=head, tag=TAG)
    return automerge.Read({**PASSING, "head_key": head_key, "facts_key": facts_key}, head)


class Merger:
    """The merge account's client (`merger_client`) as a recorded fake: every client it opens and every call."""

    def __init__(self, answer: Any = None) -> None:
        self.client = FakeClient({("PUT", f"/repos/{REPO}/pulls/5/merge"): answer or {"merged": True, "sha": MERGE}})
        self.opened: list[tuple[str, tuple[str, ...]]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        @asynccontextmanager
        async def merger_client(
            env: Any, target: Any, order: Any, op_type: str, reads: tuple[str, ...] = ()
        ) -> AsyncIterator[tuple[Any, WorkgroupSettings]]:
            self.opened.append((op_type, reads))
            yield self.client, SETTINGS

        monkeypatch.setattr(automerge, "merger_client", merger_client)

    def puts(self) -> list[Any]:
        return [body for method, _path, body in self.client.calls if method == "PUT"]


def carried(env: Any, read: automerge.Read | None, attempt: automerge.Attempt = ATTEMPT) -> Any:
    async def reader() -> automerge.Read | None:
        return read

    return automerge.carry_out(env, TARGET, ORDER, attempt, read=reader)


def test_an_attempt_on_the_same_head_and_facts_merges_exactly_that_head_once(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The merge call: `sha` = the head the hub decided on, method `merge`, with the merge account's client of the merge
    scope; an attempt ID is carried out at most once."""
    merger = Merger()
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == automerge.MERGED
        assert merger.puts() == [{"sha": HEAD, "merge_method": "merge"}]
        assert merger.opened == [(automerge.MERGE_TYPE, ())]
        assert await rows(env) == [(ATTEMPT_ID, TASK, "merged", None, True, False)]
        assert await carried(env, read_as()) is None  # the same ID again: never carried out twice
        assert len(merger.puts()) == 1
        assert any("outcome=merged" in line for line in env.lines)

    with_env(store_dsn, body)


@pytest.mark.parametrize(
    "read",
    [
        read_as(head=OTHER),  # a stale head: the hub decided on another one
        read_as(facts_key=key_of(10)),  # the facts changed since the hub decided
        None,  # the facts cannot be read right before the call
    ],
)
def test_an_attempt_on_another_head_or_other_facts_is_outdated_without_a_merge_call(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, read: automerge.Read | None
) -> None:
    merger = Merger()
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env, read) == automerge.OUTDATED
        assert merger.puts() == []
        assert merger.opened == []
        assert await rows(env) == [(ATTEMPT_ID, TASK, "outdated", None, True, False)]

    with_env(store_dsn, body)


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (GitHubError("unprocessable", status=405), "rights_denied"),
        (GitHubError("conflict", status=409), "merge_outdated"),
        (GitHubError("server_error", status=502), "upstream_error"),
        (GitHubError("unreachable", retryable=True), "upstream_error"),
        ({"merged": False}, "upstream_error"),
        ("not an object", "upstream_error"),
        (RuntimeError("broken"), "upstream_error"),
        (ops.NotConnected(), "github_not_connected"),
    ],
)
def test_a_refused_merge_call_is_refused_with_its_code(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, answer: Any, code: str
) -> None:
    merger = Merger(answer)
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == automerge.REFUSED
        assert await rows(env) == [(ATTEMPT_ID, TASK, "refused", code, True, False)]
        assert await automerge.outcome_of(env, TARGET, ORDER) == {"id": ATTEMPT_ID, "outcome": "refused", "code": code}

    with_env(store_dsn, body)


def test_the_merge_account_cannot_be_opened(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    class Refused:
        """A merge account that cannot be opened."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.args = args

        async def __aenter__(self) -> Any:
            raise ops.NotConnected

        async def __aexit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(automerge, "merger_client", Refused)

    async def body(env: Any) -> None:
        assert await automerge.merge_call(env, TARGET, ORDER, HEAD) == ("refused", "github_not_connected")

    with_env(store_dsn, body)


def test_an_outcome_is_reported_until_the_hub_took_it_and_survives_a_restart(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    merger = Merger()
    merger.install(monkeypatch)
    other = automerge.Target(WG, 1, "u" * 43, TASK, SESSION, REPO, 6, KEYS)

    async def body(env: Any) -> None:
        assert await automerge.outcome_of(env, TARGET, ORDER) is None
        await carried(env, read_as())
        second = automerge.Attempt(str(uuid7()), ATTEMPT.head_key, ATTEMPT.facts_key)
        await carried(env, read_as(head=OTHER), second)
        expected = {"id": ATTEMPT_ID, "outcome": "merged", "code": None}
        assert await automerge.outcome_of(env, TARGET, ORDER) == expected
        assert await automerge.outcome_of(env, other, ORDER) is None
        await automerge.acknowledge(env, [])
        await automerge.acknowledge(env, [ATTEMPT_ID])
        found = await automerge.outcome_of(env, TARGET, ORDER)
        assert found == {"id": second.id, "outcome": "outdated", "code": None}
        await automerge.acknowledge(env, [second.id, ATTEMPT_ID])
        assert await automerge.outcome_of(env, TARGET, ORDER) is None
        assert [row[5] for row in await rows(env)] == [True, True]
        assert await carried(env, read_as()) is None  # acknowledged, kept: still never carried out again

    with_env(store_dsn, body)
    with_env(store_dsn, lambda env: _restarted(env, merger))  # a new pool on the same store: a restart


async def _restarted(env: Any, merger: Merger) -> None:
    """A daemon that starts again holds the same store: the attempt is not carried out again."""
    assert await carried(env, read_as()) is None
    assert len(merger.puts()) == 1


@pytest.mark.parametrize(("merged", "expected"), [(True, "merged"), (False, "outdated")])
def test_an_attempt_the_daemon_stopped_in_is_settled_by_the_pull_request(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, merged: bool, expected: str
) -> None:
    """The daemon stopped between the row and its outcome: whether the merge happened is read from GitHub."""
    merger = Merger()
    merger.client.routes[("GET", f"/repos/{REPO}/pulls/5")] = pull_data(merged=merged)
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await automerge.begin(env, TARGET, ATTEMPT)
        assert await automerge.outcome_of(env, TARGET, None) is None  # no order: unread
        found = await automerge.outcome_of(env, TARGET, ORDER)
        assert found == {"id": ATTEMPT_ID, "outcome": expected, "code": None}
        assert merger.opened == [(ops.READ_CONTENTS, automerge.READS)]
        assert merger.puts() == []

    with_env(store_dsn, body)


def test_an_attempt_the_daemon_stopped_in_waits_while_github_cannot_tell(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    merger = Merger()
    merger.install(monkeypatch)  # no route for the pull request: GitHub does not answer

    async def body(env: Any) -> None:
        await automerge.begin(env, TARGET, ATTEMPT)
        assert await automerge.outcome_of(env, TARGET, ORDER) is None
        assert (await rows(env))[0][2] is None

    with_env(store_dsn, body)


def test_the_report_item_carries_out_the_ordered_attempt_then_reads_the_facts(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    merger = Merger()
    merger.install(monkeypatch)
    reads: list[str] = []

    async def facts_of(env: Any, target: Any, order: Any) -> automerge.Read | None:
        reads.append(order.identity_id)
        return read_as()

    monkeypatch.setattr(automerge, "facts_of", facts_of)
    raw = order_json(attempt={"id": ATTEMPT_ID, "head_key": ATTEMPT.head_key, "facts_key": ATTEMPT.facts_key})

    async def body(env: Any) -> None:
        found = await automerge.item(env, TARGET, raw)
        assert found == {
            "facts": read_as().facts,
            "attempt": {"id": ATTEMPT_ID, "outcome": "merged", "code": None},
        }
        assert reads == [IDENTITY, IDENTITY]  # right before the merge call, and for the report
        assert merger.puts() == [{"sha": HEAD, "merge_method": "merge"}]
        again = await automerge.item(env, TARGET, raw)
        assert again["attempt"] == found["attempt"]  # not taken by the hub yet: reported again, not merged again
        assert len(merger.puts()) == 1
        broken = await automerge.item(env, TARGET, {**raw, "checks": "e2e"})
        assert broken == {"facts": None, "attempt": found["attempt"]}  # no order: no facts, nothing carried out
        plain = await automerge.item(env, TARGET, order_json())
        assert plain["facts"] == read_as().facts

    with_env(store_dsn, body)


# --- the merge account ----------------------------------------------------------------------------------------------


def test_the_merge_account_is_only_an_organizations_company_record(monkeypatch: pytest.MonkeyPatch) -> None:
    found: dict[str, Any] = {}

    async def meta(context: Any, identity_id: str) -> Any:
        return found.get(identity_id)

    monkeypatch.setattr(identities, "meta", meta)

    async def body() -> None:
        assert await automerge.identity_data(None, IDENTITY) is None
        found[IDENTITY] = SimpleNamespace(id=IDENTITY, owner=OWNER, owner_kind=identities.USER)
        assert await automerge.identity_data(None, IDENTITY) is None
        found[IDENTITY] = SimpleNamespace(id=IDENTITY, owner=OWNER, owner_kind=identities.ORG)
        assert await automerge.identity_data(None, IDENTITY) == {
            "github_identity": IDENTITY,
            "identity_owner": OWNER,
            "identity_kind": "org",
        }

    asyncio.run(body())


def test_the_scope_acts_for_the_task_owner_on_an_allowed_repository(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = SimpleNamespace(id=SESSION, wg_id=WG, task_id=TASK)
    held: dict[str, Any] = {"session": session, "owner": OWNER, "settings": SETTINGS}

    async def get(conn: Any, session_id: str) -> Any:
        assert session_id == SESSION
        return held["session"]

    async def writing_owner(context: Any, conn: Any, found: Any) -> Any:
        return held["owner"]

    async def load(conn: Any, key: bytes, wg_id: str) -> Any:
        assert wg_id == WG
        return held["settings"]

    monkeypatch.setattr(records, "get", get)
    monkeypatch.setattr(acting, "writing_owner", writing_owner)
    monkeypatch.setattr(workgroup_settings, "load", load)

    async def body(env: Any) -> None:
        found = await automerge.scope_of(env, TARGET)
        assert found is not None
        operation, settings = found
        assert (operation.owner_id, operation.wg_id, operation.task_id, operation.session_id) == (
            OWNER,
            WG,
            TASK,
            SESSION,
        )
        assert settings is SETTINGS
        held["settings"] = replace(SETTINGS, repositories=frozenset({"dfxswiss/other"}))
        assert await automerge.scope_of(env, TARGET) is None
        held["settings"] = replace(SETTINGS, repositories=frozenset({REPO.lower()}))
        assert await automerge.scope_of(env, TARGET) is not None
        held["owner"] = None
        assert await automerge.scope_of(env, TARGET) is None
        held["session"] = None
        assert await automerge.scope_of(env, TARGET) is None

    with_env(store_dsn, body)


def test_the_merge_accounts_client_is_scoped_to_the_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[Any] = []
    stand = SimpleNamespace(type="github.keeper", params={})
    scope: dict[str, Any] = {"value": (stand, SETTINGS), "data": {"github_identity": IDENTITY}}

    async def scope_of(env: Any, target: Any) -> Any:
        return scope["value"]

    async def identity_data(context: Any, identity_id: str) -> Any:
        assert identity_id == IDENTITY
        return scope["data"]

    @asynccontextmanager
    async def identity_client(context: Any, operation: Any, data: Any) -> AsyncIterator[Any]:
        opened.append((operation.type, operation.params, data, app.READING.get()))
        yield SENTINEL

    monkeypatch.setattr(automerge, "scope_of", scope_of)
    monkeypatch.setattr(automerge, "identity_data", identity_data)
    monkeypatch.setattr(ops, "identity_client", identity_client)
    env: Any = SimpleNamespace(context=None)

    async def body() -> None:
        async with automerge.merger_client(env, TARGET, ORDER, automerge.MERGE_TYPE) as (client, settings):
            assert client is SENTINEL
            assert settings is SETTINGS
        async with automerge.merger_client(env, TARGET, ORDER, ops.READ_CONTENTS, automerge.READS) as _found:
            pass
        assert opened == [
            (automerge.MERGE_TYPE, {"repo": REPO}, {"github_identity": IDENTITY}, frozenset()),
            (ops.READ_CONTENTS, {"repo": REPO}, {"github_identity": IDENTITY}, frozenset(automerge.READS)),
        ]
        scope["data"] = None
        with pytest.raises(ops.NotConnected):
            await automerge.merger_client(env, TARGET, ORDER, automerge.MERGE_TYPE).__aenter__()
        scope["value"] = None
        with pytest.raises(ops.NotConnected):
            await automerge.merger_client(env, TARGET, ORDER, automerge.MERGE_TYPE).__aenter__()
        assert len(opened) == 2

    asyncio.run(body())


def test_the_facts_are_read_with_the_merge_account_and_any_failure_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    merger = Merger()
    merger.install(monkeypatch)
    answers: list[Any] = [read_as(), automerge.Unread("x")]

    async def read_facts(client: Any, *, pool: Any, settings: Any, target: Any, order: Any) -> Any:
        assert (client, pool, settings, target, order) == (merger.client, "pool", SETTINGS, TARGET, ORDER)
        found = answers.pop(0)
        if isinstance(found, BaseException):
            raise found
        return found

    monkeypatch.setattr(automerge, "read_facts", read_facts)
    lines: list[str] = []
    env: Any = SimpleNamespace(context=SimpleNamespace(pool="pool"), log=lines.append)

    async def body() -> None:
        assert await automerge.facts_of(env, TARGET, ORDER) == read_as()
        assert await automerge.facts_of(env, TARGET, ORDER) is None
        assert merger.opened == [(ops.READ_CONTENTS, automerge.READS)] * 2
        assert lines == [f"runner.github auto_merge unread session_id={SESSION} error=Unread"]

    asyncio.run(body())
