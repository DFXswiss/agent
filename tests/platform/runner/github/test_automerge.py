"""ADR-695 section 10 points 3 and 5: the watching device measures the facts of an auto-merge candidate and carries out
the merge the hub ordered (`agent_runner.github.automerge`). GitHub is a recorded fake client (`FakeClient`): every
answer form the reader takes is simulated and every request it sends is asserted; the attempts are kept in the real
store (PostgreSQL). Each fact is read fail closed: a fact that cannot be read is its failing value, never a pass.

Red on the old state: the device read no facts, carried out no merge and the module did not exist."""

from __future__ import annotations

import asyncio
import base64
import json
import re
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_cli import a38_guard, a38_review, readme_only
from agent_cli.a38_errors import GuardError
from agent_runner.credentials import acting, identities
from agent_runner.crypto import prnotice
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.github import (
    app,
    approval_gate,
    approval_policy,
    automerge,
    checks_rule,
    merge,
    migration_numbers,
    ops,
    pull_update,
    review_rule,
)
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
REAL_LIGHT = checks_rule.refusal
"""The light-check rule of every merge itself (`_guard_read` replaces it; its tests put it back)."""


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

    async def graphql(self, query: str, variables: dict[str, Any]) -> Any:
        """A GraphQL mutation (`GRAPHQL` route): recorded with its variables."""
        self.calls.append(("GRAPHQL", query, variables))
        return self._found(("GRAPHQL", "")) or {}

    async def items(self, path: str, *, key: str | None = None, max_pages: int = 100, query: Any = None) -> list[Any]:
        """A list; with `query` its route is `path?k=v&...` (the workflow runs of one commit)."""
        if query:
            path += "?" + "&".join(f"{name}={value}" for name, value in sorted(query.items()))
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


MERGER_ID = 900
"""The merge account's own GitHub user (`FactsApi.resolve_own_user`)."""
AUTHOR_ID = 3
"""The pull request's author, who also posted the counted review comments."""
MERGER_LOGIN = "Merge-Bot"
GUARDED = automerge.Guarded("none", "clean", MERGER_ID, frozenset({AUTHOR_ID}), MERGER_LOGIN)


def permission(login: str, level: str = "write", role: str | None = "write") -> dict[tuple[str, str], Any]:
    """GitHub's answer of `GET /repos/{r}/collaborators/{login}/permission`."""
    answer: dict[str, Any] = {"permission": level}
    if role is not None:
        answer["role_name"] = role
    return {("GET", f"/repos/{REPO}/collaborators/{login}/permission"): answer}


def commit(author: int | None, committer: int | None = None, sha: str = HEAD) -> dict[str, Any]:
    """A commit of the pull request's list with GitHub's `author` and `committer` users (None: no user)."""
    return {
        "sha": sha,
        "author": None if author is None else {"id": author},
        "committer": None if committer is None else {"id": committer},
    }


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
        ("GET", f"/repos/{REPO}/activity"): [{"after": HEAD, "timestamp": "2026-12-11T10:00:00Z"}],
        ("ITEMS", f"/repos/{REPO}/pulls/5/commits"): [commit(AUTHOR_ID)],
        **permission("person"),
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
    hold and a clean Review 2, and the base declares migration series. The review rule of every merge
    (`review_rule.refusal`) is proved in `test_review_rule.py` and `test_merge_reviews.py`; here it lets the head
    merge, and `test_the_review_rule_refuses_the_attempt_before_the_merge_call` puts it back."""
    monkeypatch.setattr(automerge, "guard_sync", lambda api, repo, number, head, config: GUARDED)

    async def reviewed(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(review_rule, "refusal", reviewed)
    monkeypatch.setattr(checks_rule, "refusal", reviewed)  # proved below (`REAL_LIGHT`) and in `test_checks_rule.py`

    async def declared(client: Any, repo: str, ref: str) -> tuple[Any, ...]:
        return ("runner",)

    monkeypatch.setattr(migration_numbers, "read_series", declared)


NAMES = (frozenset({"staging", "main"}), frozenset({"develop", "staging", "main"}))
"""The release branches the hub sends (`limits.release_bases`, `limits.release_heads`)."""


def facts_read(
    client: Any,
    order: automerge.Order = ORDER,
    settings: WorkgroupSettings = SETTINGS,
    gate: Any = None,
    names: Any = NAMES,
) -> Any:
    async def body() -> automerge.Read:
        return await automerge.read_facts(
            client, pool=None, settings=settings, target=TARGET, order=order, gate=gate, names=names
        )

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
    attempt = {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": key_of(2), "merge_method": "merge"}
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
        # an attempt without a merge account, or together with a pending attempt
        {
            "identity_id": None,
            "attempt": {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": key_of(2), "merge_method": "merge"},
        },
        {
            "pending_attempt": {"id": ATTEMPT_ID},
            "attempt": {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": key_of(2), "merge_method": "merge"},
        },
        {"pending_attempt": None},
        {"pending_attempt": {}},
        {"pending_attempt": {"id": "x"}},
        {"pending_attempt": {"id": 7}},
        {"pending_attempt": {"id": ATTEMPT_ID, "head_key": key_of(1)}},
        {"pending_attempt": [ATTEMPT_ID]},
    ],
)
def test_an_order_that_misses_a_field_or_holds_one_out_of_form_is_no_order(changes: dict[str, Any]) -> None:
    """ADR-820 section 4: the device fills in no default of its own (`decision_missing`)."""
    assert automerge.order_of(order_json(**changes)) is None


def test_an_order_names_a_pending_attempt_and_may_name_no_merge_account() -> None:
    """`pending_attempt` (a link whose outcome alone is pending) and `identity_id` null (the workgroup holds it)."""
    found = automerge.order_of(order_json(identity_id=None, pending_attempt={"id": ATTEMPT_ID}))
    assert found == automerge.Order(None, ORDER.protected_paths, ORDER.release_bases, (), None, ATTEMPT_ID)
    assert automerge.order_of(order_json(identity_id=None)) == automerge.Order(
        None, ORDER.protected_paths, ORDER.release_bases, (), None
    )


def test_no_mapping_is_no_order() -> None:
    assert automerge.order_of(None) is None
    assert automerge.order_of([order_json()]) is None


@pytest.mark.parametrize(
    "value",
    [
        None,
        "x",
        {"id": "x", "head_key": key_of(1), "facts_key": key_of(2), "merge_method": "merge"},
        {"id": ATTEMPT_ID, "head_key": "short", "facts_key": key_of(2), "merge_method": "merge"},
        {"id": ATTEMPT_ID, "head_key": 5, "facts_key": key_of(2), "merge_method": "merge"},
        {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": 5},
        {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": "short"},
        {"id": 7, "head_key": key_of(1), "facts_key": key_of(2), "merge_method": "merge"},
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


def test_the_facts_key_leaves_the_head_time_out() -> None:
    """`head_at` may be the time of the read: facts that differ only in it are the same facts (no ordered/outdated
    loop), every other fact still changes the key."""
    later = {**PASSING, "head_at": "2026-12-11T10:05:00.000Z"}
    found = prnotice.facts_key(KEYS.facts, facts=PASSING, head_sha=HEAD, tag=TAG)
    assert found == prnotice.facts_key(KEYS.facts, facts=later, head_sha=HEAD, tag=TAG)
    without = {name: value for name, value in PASSING.items() if name != "head_at"}
    assert found == prnotice.facts_key(KEYS.facts, facts=without, head_sha=HEAD, tag=TAG)
    assert frozenset({"head_at"}) == prnotice.UNKEYED
    for name in without:
        changed = {**later, name: "other" if not isinstance(PASSING[name], str) else 7}
        assert prnotice.facts_key(KEYS.facts, facts=changed, head_sha=HEAD, tag=TAG) != found, name


def test_without_the_exclusion_the_head_time_would_change_the_facts_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutation check: the test above fails once `head_at` is keyed again."""
    monkeypatch.setattr(prnotice, "UNKEYED", frozenset())
    later = {**PASSING, "head_at": "2026-12-11T10:05:00.000Z"}
    assert prnotice.facts_key(KEYS.facts, facts=PASSING, head_sha=HEAD, tag=TAG) != prnotice.facts_key(
        KEYS.facts, facts=later, head_sha=HEAD, tag=TAG
    )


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


@pytest.mark.parametrize(
    ("head_part", "names", "expected"),
    [
        ({"sha": HEAD, "ref": "feature-x", "repo": {"full_name": REPO}}, NAMES, False),
        ({"sha": HEAD, "ref": "staging", "repo": {"full_name": REPO}}, NAMES, True),
        ({"sha": HEAD, "ref": "Main", "repo": {"full_name": REPO.upper()}}, NAMES, True),  # any case
        ({"sha": HEAD, "ref": "main", "repo": {"full_name": "someone/app"}}, NAMES, False),  # a fork's main
        ({"sha": HEAD, "ref": "main", "repo": {"name": "app"}}, NAMES, True),  # its repository does not read
        ({"sha": HEAD, "ref": "feature-x", "repo": {"full_name": REPO}}, None, True),  # the hub names no branches
    ],
)
def test_the_head_release_fact(head_part: dict[str, Any], names: Any, expected: bool) -> None:
    """ADR-695 addendum of 2026-12-14: `head_release` is true for a head of the same repository named in the hub's
    `limits.release_heads` (any case), and whenever it cannot be told; the hub then never orders the merge. Only an
    order of the owner's rule (`finished`) gets it: an older hub's contract forbids the unknown fact."""
    facts = facts_read(FakeClient(routes(pull=pull_data(head=head_part))), FINISHED, names=names).facts
    assert facts["head_release"] is expected
    assert "head_release" not in facts_read(FakeClient(routes(pull=pull_data(head=head_part))), names=names).facts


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


APPROVAL_RUNS = f"/repos/{REPO}/commits/{HEAD}/check-runs?check_name=agent/approval&filter=all"
"""The head's check runs `agent/approval` as `approval_state` lists them (every run, not only the newest per App)."""
APPROVAL_APP = 6080269


def approval(conclusion: str | None = "success", *, ident: Any = 1, app_id: Any = APPROVAL_APP, **changes: Any) -> Any:
    """A check run `agent/approval` on the head as GitHub lists it (`app.id` the App that created it)."""
    found: dict[str, Any] = {
        "id": ident,
        "name": "agent/approval",
        "status": "completed" if conclusion is not None else "in_progress",
        "conclusion": conclusion,
        "app": {"id": app_id, "slug": "dfx-agent"},
    }
    found.update(changes)
    return found


@pytest.fixture
def guard_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shipped policy with the guard of `REPO` removed (ADR-871 section 7 phase 3)."""
    shipped = approval_policy.load()
    removed = replace(shipped, a38_inline=(REPO,), a38_guard_removed=(REPO,))
    monkeypatch.setattr(approval_policy, "load", lambda: removed)


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        ([approval()], "success"),
        ([approval("failure")], "failure"),
        ([approval("cancelled")], "failure"),
        ([approval("neutral")], "failure"),
        ([approval(None)], "pending"),
        ([], "missing"),
        ([approval(app_id=15368)], "missing"),  # GitHub Actions: a workflow may name a check run anything
        ([approval(app_id="6080269")], "missing"),
        ([approval(app={"slug": "dfx-agent"})], "missing"),
        ([approval(app=None)], "missing"),
        ([approval(name="agent/approval-x")], "missing"),
        ([approval("failure", ident=1), approval(ident=2)], "success"),  # the newest verdict decides
        ([approval(ident=2), approval("failure", ident=1)], "success"),
        ([approval(ident=1), approval("failure", ident=2)], "failure"),
        ([approval(ident=3, app_id=15368), approval("failure", ident=2)], "failure"),
        ([approval(ident=None)], "failure"),
        ([approval(ident=True)], "failure"),
        (["no run"], "failure"),
    ],
)
def test_a_removed_guard_takes_the_gates_verdict_of_the_approval_app_only(
    guard_removed: None, runs: list[Any], expected: str
) -> None:
    """ADR-871 section 7 phase 3: no guard posts `A38 / report` any more, so the fact is the gate's `agent/approval`
    from its App; the guard's status, green or red, counts for nothing there."""
    client = FakeClient(routes(statuses=[status(A38, "failure"), status("agent/migrations")]))
    client.routes[("ITEMS", APPROVAL_RUNS)] = runs
    assert facts_read(client).facts["guard"] == expected


def test_a_removed_guard_never_takes_the_guards_status(guard_removed: None) -> None:
    client = FakeClient(routes())  # a green `A38 / report (develop)` of the guard's account, no `agent/approval`
    client.routes[("ITEMS", APPROVAL_RUNS)] = []
    assert facts_read(client).facts["guard"] == "missing"


def test_a_verdict_github_does_not_answer_is_a_failure(guard_removed: None) -> None:
    client = FakeClient(routes())
    client.routes[("ITEMS", APPROVAL_RUNS)] = GitHubError("server_error", status=500)
    assert facts_read(client).facts["guard"] == "failure"


def test_the_shipped_policy_reads_the_verdict_for_this_repository_only() -> None:
    shipped = approval_policy.load()
    assert shipped.a38_for("DFXswiss/agent") == (True, True)
    assert shipped.a38_for(REPO)[1] is False  # another adopter keeps the guard's status (`guard_of` above)
    assert shipped.check_app_id == APPROVAL_APP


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
        # stricter than Ready's reading, which takes skipped and neutral as green: every check must have run and passed
        ([run("lint", "skipped")], [], "failure"),
        ([run("lint", "neutral")], [run("test")], "failure"),
        ([run("lint")], [run("test", "skipped")], "failure"),
        ([run("lint", "stale")], [run("test")], "failure"),
        # the placeholder of a matrix job that never expanded is the one skip the guard documents
        ([run("lint"), run("Test (${{ matrix.l }})", "skipped")], [], "success"),
    ],
)
def test_the_checks_of_the_head_and_of_the_merge_commit(
    runs: list[dict[str, Any]], merge_runs: list[dict[str, Any]], expected: str
) -> None:
    """Red, cancelled, skipped, neutral and running checks on either commit keep the merge away."""
    assert facts_read(FakeClient(routes(runs=runs, merge_runs=merge_runs))).facts["checks"] == expected


def test_no_check_at_all_is_none_and_a_red_status_fails() -> None:
    assert facts_read(FakeClient(routes(runs=[], statuses=[], merge_runs=[]))).facts["checks"] == "none"
    only_placeholders = routes(runs=[run("Analyze (${{ matrix.l }})", "skipped")], statuses=[], merge_runs=[])
    assert facts_read(FakeClient(only_placeholders)).facts["checks"] == "none"  # nothing ran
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


CI = ".github/workflows/ci.yml"
E2E = ".github/workflows/e2e.yml"
LIFECYCLE: dict[str, Any] = {
    "enabled": True,
    "auto_ready": False,
    "required_workflows": [CI],
    "ignored_workflows": [],
    "conditional_workflows": [{"workflow": E2E, "base_branches": ["release"], "labels_any": ["e2e"]}],
    "required_checks": {CI: ["Test"], E2E: ["E2E"]},
}
REQUIRING = {**CONFIG, "lifecycle": LIFECYCLE}


def wf(
    path: str = CI,
    conclusion: str | None = "success",
    status_word: str = "completed",
    *,
    at: str | None = "2026-12-11T10:00:00Z",
    ident: Any = 1,
    links: Any = None,
) -> dict[str, Any]:
    """A workflow run of `GET /actions/runs`."""
    found: dict[str, Any] = {
        "id": ident,
        "path": path,
        "status": status_word,
        "conclusion": conclusion,
        "created_at": at,
    }
    if links is not None:
        found["pull_requests"] = links
    return found


AGENT_TARGETS = ("platform-pr-check", "platform-runner", "platform-static", "platform-web", "platform-web-e2e", "test")
"""The six targets of DFXswiss/agent's `ci-cancel.yml` (ADR-957): each head carries one skipped canceller run each."""
AGENT_VERDICTS = frozenset({"A38 / report (develop)", "agent/migrations"})


def agent_head(*, suites: bool = True) -> list[dict[str, Any]]:
    """The check runs of a DFXswiss/agent head as GitHub lists them on 92738b7: `static` and `check` passed (suites 1
    and 2), and the six cancellers `cancel older runs (<target>) / nothing to run` skipped by design, the jobs of one
    run of `ci-cancel.yml` and so of one check suite (11), which the trusted lifecycle ignores; `suites` false: GitHub
    names no suite."""
    found = [{**run("static"), "suite": 1}, {**run("check"), "suite": 2}]
    for target in AGENT_TARGETS:
        found.append({**run(f"cancel older runs ({target}) / nothing to run", "skipped"), "suite": 11})
    return found if suites else [{**entry, "suite": None} for entry in found]


AGENT_IGNORED = frozenset({11})


@pytest.mark.parametrize(("ignored", "suites"), [(AGENT_IGNORED, True), (AGENT_IGNORED, False), (frozenset(), False)])
def test_the_cancellers_of_a_dfxswiss_agent_head_are_no_result(ignored: frozenset[int], suites: bool) -> None:
    """Review 2 of #1228 at 92738b7: every DFXswiss/agent head carries six skipped `nothing to run` cancellers (ADR-957
    point 4, `ci-cancel-nothing.yml`); `ran_state` leaves them out - by their suite of an ignored workflow, or by the
    canceller's job name where GitHub names no suite -, so `static` and `check` decide: `success`, not `failure`."""
    assert automerge.ran_state(agent_head(suites=suites), [], AGENT_VERDICTS, ignored) == "success"
    only = [entry for entry in agent_head(suites=suites) if entry["conclusion"] == "skipped"]
    assert automerge.ran_state(only, [], AGENT_VERDICTS, ignored) == "none"  # only documented skips: nothing ran
    red = [*agent_head(suites=suites), {**run("check", "cancelled"), "suite": 3}]
    assert automerge.ran_state(red, [], AGENT_VERDICTS, ignored) == "failure"


def test_a_canceller_name_in_a_suite_the_lifecycle_does_not_ignore_is_a_result() -> None:
    """Review 1 of #1228 at 500ab08: the name rule holds only for a run without a check suite; a skipped run named
    `nothing to run` in a suite outside the trusted lifecycle's `ignored_workflows` is a result like any other."""
    assert automerge.ran_state(agent_head(), [], AGENT_VERDICTS, frozenset()) == "failure"


def ignoring(runs: Any) -> FakeClient:
    """A pull request whose trusted lifecycle requires no workflow and ignores `ci-cancel.yml`; the workflow runs of the
    head answer `runs` (a list, or an exception GitHub raises)."""
    lifecycle = {"enabled": True, "auto_ready": False, "required_workflows": [], "ignored_workflows": [CANCEL_YML]}
    client = FakeClient(routes(config={**CONFIG, "lifecycle": lifecycle}, runs=AGENT_RUNS, merge_runs=[]))
    client.routes[("ITEMS", f"/repos/{REPO}/actions/runs?head_sha={HEAD}")] = runs
    client.routes[("ITEMS", f"/repos/{REPO}/actions/runs?head_sha={MERGE}")] = []
    return client


CANCEL_YML = ".github/workflows/ci-cancel.yml"
AGENT_RUNS = [
    {**run("check"), "check_suite": {"id": 2}},
    {**run("cancel older runs (x)", "skipped"), "check_suite": {"id": 11}},
]
"""A passed check and a skipped run of `ci-cancel.yml` (suite 11) as GitHub lists the check runs of the head."""


def test_workflow_runs_that_do_not_read_keep_the_checks_a_failure() -> None:
    """Review 1 of #1228 at 500ab08: while the trusted lifecycle names `ignored_workflows`, the workflow runs decide
    which check runs are no result; when they do not read (`ignored_suites` None), `checks` is `failure` (fail closed),
    and with them the skipped run of the ignored workflow is left out."""
    cancel = {**wf(CANCEL_YML, "skipped", ident=2), "check_suite_id": 11}
    assert facts_read(ignoring([cancel])).facts["checks"] == "success"
    assert facts_read(ignoring(GitHubError("server_error", status=502))).facts["checks"] == "failure"


def test_a_skipped_run_of_an_ignored_workflow_is_left_out_by_its_suite_alone() -> None:
    """DFXswiss/app's `cancel older run` (`light-cancel-pr-ci.yml`, ignored by its trusted lifecycle): no canceller
    name, its suite decides; the same run outside an ignored suite stays `failure` (fail closed)."""
    cancel = {**run("cancel older run", "skipped"), "suite": 22}
    light = [{**run("Lint and Markdown format"), "suite": 21}, {**run("Build and test"), "suite": 21}]
    assert automerge.ran_state([*light, cancel], [], AGENT_VERDICTS, frozenset({22})) == "success"
    assert automerge.ran_state([cancel], [], AGENT_VERDICTS, frozenset({22})) == "none"
    assert automerge.ran_state([*light, cancel], [], AGENT_VERDICTS, frozenset()) == "failure"
    cancelled = [light[0], {**run("Build and test", "cancelled"), "suite": 21}, cancel]
    assert automerge.ran_state(cancelled, [], AGENT_VERDICTS, frozenset({22})) == "failure"


def test_the_ignored_suites_are_read_from_the_trusted_lifecycle() -> None:
    """`ignored_suites`: the check suites of the workflow runs of the head and the merge commit whose path the trusted
    file's `lifecycle.ignored_workflows` names; nothing is read without them; runs that do not read are None."""
    config = {"lifecycle": {"required_workflows": [CI], "ignored_workflows": [".github/workflows/ci-cancel.yml"]}}
    head_runs = [
        {**wf(".github/workflows/ci-cancel.yml", "skipped", ident=2), "check_suite_id": 11},
        {**wf(CI, ident=3), "check_suite_id": 1},
        {**wf(".github/workflows/ci-cancel.yml", "skipped", ident=4)},  # no suite named
    ]
    client = FakeClient(
        {
            ("ITEMS", f"/repos/{REPO}/actions/runs?head_sha={HEAD}"): head_runs,
            ("ITEMS", f"/repos/{REPO}/actions/runs?head_sha={MERGE}"): [
                {**wf(".github/workflows/ci-cancel.yml", "skipped", ident=5), "check_suite_id": 12}
            ],
        }
    )
    found = asyncio.run(automerge.ignored_suites(cast(Any, client), REPO, 5, config, (HEAD, MERGE)))
    assert found == frozenset({11, 12})
    empty = FakeClient()
    assert asyncio.run(automerge.ignored_suites(cast(Any, empty), REPO, 5, {"lifecycle": {}}, (HEAD,))) == frozenset()
    assert asyncio.run(automerge.ignored_suites(cast(Any, empty), REPO, 5, {}, (HEAD,))) == frozenset()
    assert empty.calls == []  # nothing to leave out: nothing read
    assert asyncio.run(automerge.ignored_suites(cast(Any, empty), REPO, 5, config, (HEAD,))) is None


def requiring(
    runs: list[dict[str, Any]] | None = None,
    workflows: Any = None,
    *,
    merge_workflows: Any = None,
    statuses: list[dict[str, Any]] | None = None,
    pull: dict[str, Any] | None = None,
    config: Any = REQUIRING,
) -> FakeClient:
    """A pull request whose trusted file requires the workflow `CI` with its check `Test` (and `E2E` on a base
    `release` or with the label `e2e`)."""
    client = FakeClient(
        routes(
            config=config,
            pull=pull,
            runs=[run("lint"), run("Test")] if runs is None else runs,
            statuses=[status(A38), status("agent/migrations"), *(statuses or [])],
        )
    )
    client.routes[("ITEMS", f"/repos/{REPO}/actions/runs?head_sha={HEAD}")] = [wf()] if workflows is None else workflows
    client.routes[("ITEMS", f"/repos/{REPO}/actions/runs?head_sha={MERGE}")] = merge_workflows or []
    return client


@pytest.mark.parametrize(
    ("runs", "statuses", "expected"),
    [
        ([run("lint"), run("Test")], [], "success"),
        # a required check that never ran: Ready's state alone reads success
        ([run("lint")], [], "pending"),
        # skipped, neutral and cancelled required checks are no success (Ready's state counts the first two green)
        ([run("lint"), run("Test", "skipped")], [], "failure"),
        ([run("lint"), run("Test", "neutral")], [], "failure"),
        ([run("lint"), run("Test", "cancelled")], [], "failure"),
        ([run("lint"), run("Test", None, "in_progress")], [], "pending"),
        ([run("Test"), run("Test", "skipped")], [], "failure"),  # one of them is not a success
        # a reusable workflow's job matches, another prefix does not
        ([run("Test / unit")], [], "success"),
        ([run("Testing")], [], "pending"),
        ([run("Test / unit"), run("Test / e2e", "skipped")], [], "failure"),
        # a matrix placeholder that never expanded is no result
        ([run("Test"), run("Test / a (${{ matrix.l }})", "skipped")], [], "success"),
        ([run("Test"), run("Test / a (${{ matrix.l }})", "neutral")], [], "success"),
        ([run("Test"), run("Test / a (${{ matrix.l }})", "failure")], [], "failure"),
        # a commit status of the name counts like a run
        ([run("lint")], [status("Test")], "success"),
        ([run("lint")], [status("Test", "pending")], "pending"),
        ([run("lint"), run("Test")], [status("Test", "error")], "failure"),
    ],
)
def test_the_required_checks_of_the_trusted_lifecycle(
    runs: list[dict[str, Any]], statuses: list[dict[str, Any]], expected: str
) -> None:
    assert facts_read(requiring(runs, statuses=statuses)).facts["checks"] == expected


def test_a_required_check_on_the_merge_commit_counts() -> None:
    client = requiring([run("lint")])
    client.routes.update(commit_routes(MERGE, [run("Test")], []))
    assert facts_read(client).facts["checks"] == "success"
    client.routes.update(commit_routes(MERGE, [run("Test", "skipped")], []))
    assert facts_read(client).facts["checks"] == "failure"


@pytest.mark.parametrize(
    ("workflows", "expected"),
    [
        ([wf()], "success"),
        ([], "pending"),  # the required workflow never ran
        ([wf(E2E)], "pending"),  # another workflow does not stand in for it
        ([wf(conclusion="skipped")], "failure"),
        ([wf(conclusion="neutral")], "failure"),
        ([wf(conclusion="cancelled")], "failure"),
        ([wf(conclusion="failure")], "failure"),
        ([wf(conclusion=None, status_word="in_progress")], "pending"),
        ([wf(conclusion=None, status_word="queued")], "pending"),
        # the newest run decides; a skipped one only while no older run did work
        ([wf(conclusion="skipped", at="2026-12-11T11:00:00Z"), wf(ident=2)], "success"),
        ([wf(conclusion="skipped", at="2026-12-11T11:00:00Z"), wf(conclusion="skipped", ident=2)], "failure"),
        ([wf(conclusion="neutral", at="2026-12-11T11:00:00Z"), wf(ident=2)], "failure"),  # neutral decides
        ([wf(conclusion="failure", at="2026-12-11T11:00:00Z"), wf(ident=2)], "failure"),
        ([wf(at="2026-12-11T11:00:00Z"), wf(conclusion="failure", ident=2)], "success"),
        ([wf(ident=1), wf(conclusion="failure", ident=2)], "failure"),  # the same time: the higher ID is newer
        ([wf(conclusion="failure", ident=1), wf(ident=2)], "success"),
        ([wf(conclusion="failure", ident="x"), wf(ident=2)], "success"),
        ([wf(conclusion="failure", at=None, ident=9), wf(ident=2)], "success"),
        # an exact tie (same time, no numeric ID): the run GitHub listed first
        ([wf(conclusion="failure", ident="x"), wf(ident="y")], "failure"),
        ([wf(ident="x"), wf(conclusion="failure", ident="y")], "success"),
        # a skipped newest run: the newest run that did work decides, not an older one
        (
            [
                wf(conclusion="skipped", at="2026-12-11T12:00:00Z"),
                wf(at="2026-12-11T11:00:00Z", ident=2),
                wf(conclusion="failure", ident=3),
            ],
            "success",
        ),
        # a run linked only to another pull request is no evidence for this one
        ([wf(links=[{"number": 6}])], "pending"),
        ([wf(links=[{"number": 6}, {"number": 5}])], "success"),
        ([wf(links=[])], "success"),
        ([wf(links=[{"number": 6}]), wf(conclusion="failure", ident=2)], "failure"),
        # a list that does not read is a failure
        (GitHubError("server_error", status=500), "failure"),
        (["x"], "failure"),
        ([wf(links=["x"])], "failure"),
    ],
)
def test_the_required_workflows_of_the_trusted_lifecycle(workflows: Any, expected: str) -> None:
    assert facts_read(requiring(workflows=workflows)).facts["checks"] == expected


def test_the_required_workflows_are_read_on_the_head_and_the_merge_commit() -> None:
    client = requiring(workflows=[], merge_workflows=[wf()])
    assert facts_read(client).facts["checks"] == "success"
    assert ("ITEMS", f"/repos/{REPO}/actions/runs?head_sha={HEAD}", "workflow_runs") in client.calls
    assert ("ITEMS", f"/repos/{REPO}/actions/runs?head_sha={MERGE}", "workflow_runs") in client.calls
    # a success on the merge commit does not hide a newer failure on the head
    newer = requiring(workflows=[wf(conclusion="failure", at="2026-12-11T11:00:00Z")], merge_workflows=[wf()])
    assert facts_read(newer).facts["checks"] == "failure"
    gone = requiring(merge_workflows=[wf()])
    gone.routes[("ITEMS", f"/repos/{REPO}/actions/runs?head_sha={MERGE}")] = GitHubError("server_error", status=500)
    assert facts_read(gone).facts["checks"] == "failure"
    alone = requiring(pull=pull_data(merge_commit_sha=None))
    assert facts_read(alone).facts["checks"] == "success"
    assert f"/repos/{REPO}/actions/runs?head_sha={MERGE}" not in alone.paths("ITEMS")


@pytest.mark.parametrize(
    ("pull", "expected"),
    [
        (pull_data(), "success"),  # neither the base nor a label selects E2E
        (pull_data(base=base("release")), "pending"),
        (pull_data(labels=[{"name": "e2e"}]), "pending"),
        (pull_data(labels=[{"name": "other"}, {"name": None}]), "success"),
        (pull_data(labels="e2e"), "success"),
        (pull_data(labels=["e2e"]), "failure"),  # labels out of form: fail closed
    ],
)
def test_a_conditional_workflow_is_required_on_its_base_or_label(pull: dict[str, Any], expected: str) -> None:
    assert facts_read(requiring(pull=pull)).facts["checks"] == expected
    with_e2e = requiring([run("lint"), run("Test"), run("E2E")], [wf(), wf(E2E, ident=2)], pull=pull)
    assert facts_read(with_e2e).facts["checks"] == ("failure" if expected == "failure" else "success")


def test_a_required_workflow_without_named_checks_needs_only_its_run() -> None:
    lifecycle = {**LIFECYCLE, "required_checks": {}}
    client = requiring([run("lint")], config={**CONFIG, "lifecycle": lifecycle})
    assert facts_read(client).facts["checks"] == "success"


def test_without_a_required_workflow_no_workflow_run_is_read() -> None:
    lifecycle = {**LIFECYCLE, "required_workflows": [], "conditional_workflows": [], "required_checks": {}}
    for config in (CONFIG, {**CONFIG, "lifecycle": lifecycle}):
        client = requiring([run("lint")], config=config)
        assert facts_read(client).facts["checks"] == "success"
        assert not any("/actions/runs" in path for path in client.paths("ITEMS"))
        skipped = requiring([run("lint", "skipped")], config=config)
        assert facts_read(skipped).facts["checks"] == "failure"  # an optional skipped check is no pass either
    disabled = requiring([run("lint")], config={**CONFIG, "lifecycle": {**LIFECYCLE, "enabled": False}})
    assert facts_read(disabled).facts["checks"] == "pending"  # what the file requires holds also while it is off


@pytest.mark.parametrize(
    ("state", "required", "expected"),
    [
        ("none", "success", "none"),
        ("none", "pending", "pending"),
        ("none", "failure", "failure"),
        ("success", "success", "success"),
        ("success", "pending", "pending"),
        ("pending", "success", "pending"),
        ("success", "failure", "failure"),
        ("failure", "success", "failure"),
        ("pending", "failure", "failure"),
    ],
)
def test_the_checks_fact_combines_readys_state_and_the_lifecycle(state: str, required: str, expected: str) -> None:
    assert automerge.checks_with(state, required) == expected


@pytest.mark.parametrize(
    ("name", "required", "expected"),
    [
        ("Test", "Test", True),
        ("Test / unit", "Test", True),
        ("Testing", "Test", False),
        ("Test /unit", "Test", False),
        ("A / Test", "Test", False),
        (None, "Test", False),
    ],
)
def test_a_required_check_matches_as_the_lifecycle_matches(name: Any, required: str, expected: bool) -> None:
    assert automerge.check_matches(name, required) is expected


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
        # only `success` passes: a skipped, neutral or cancelled run of a named check, or a status in error, fails
        (("e2e",), [run("e2e", "skipped")], [], "failure"),
        (("e2e",), [run("e2e", "neutral")], [], "failure"),
        (("e2e",), [run("e2e", "cancelled")], [], "failure"),
        (("e2e",), [run("e2e"), run("e2e", "skipped")], [], "failure"),
        (("e2e",), [], [status("e2e", "error")], "failure"),
        (("e2e",), [], [status("e2e", "failure")], "failure"),
        (("e2e",), [], [status("e2e", "pending")], "pending"),
        (("e2e",), [run("e2e")], [status("e2e", "pending")], "pending"),
        (("e2e", "deploy"), [run("e2e", "neutral"), run("deploy", None, "queued")], [], "failure"),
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
    client = FakeClient({**routes(reviews=reviews), **permission("a")})
    facts = facts_read(client).facts
    assert (facts["approvals"], facts["changes_requested"]) == (1, True)
    many = [review(f"p{n}", "APPROVED", ident=n + 1) for n in range(120)]
    writers = FakeClient(routes(reviews=many))
    for n in range(120):
        writers.routes.update(permission(f"p{n}"))
    assert facts_read(writers).facts["approvals"] == automerge.MAX_APPROVALS
    # at most MAX_APPROVALS permissions are read, in the order of the logins
    asked = [path for path in writers.paths("GET") if path.endswith("/permission")]
    assert len(asked) == automerge.MAX_APPROVALS
    assert asked[0] == f"/repos/{REPO}/collaborators/p0/permission"


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        (permission("person"), 1),
        (permission("person", "write", "maintain"), 1),
        (permission("person", "read", "maintain"), 1),  # the role decides when it names one
        (permission("person", "maintain", None), 1),
        (permission("person", "admin", None), 1),
        (permission("person", "write", None), 1),
        (permission("person", "read", "triage"), 0),
        (permission("person", "read", "read"), 0),
        (permission("person", "none", None), 0),
        ({("GET", f"/repos/{REPO}/collaborators/person/permission"): GitHubError("server_error", status=500)}, 0),
        ({("GET", f"/repos/{REPO}/collaborators/person/permission"): "no object"}, 0),
    ],
)
def test_an_approval_counts_only_from_an_account_that_may_write(
    answers: dict[tuple[str, str], Any], expected: int
) -> None:
    """ADR-695 section 10 point 3: an approval of an account without write access does not count."""
    client = FakeClient(routes())
    client.routes.update(answers)
    facts = facts_read(client, settings=replace(SETTINGS, merge_criteria=MergeCriteria(github_approvals=1))).facts
    assert facts["approvals"] == expected
    assert facts["criteria"] is (expected == 1)  # the workgroup's criterion reads the same approvals


def test_the_merge_accounts_own_approval_never_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    reviews = [review("merge-bot", "APPROVED", ident=1), review("person", "APPROVED", ident=2)]
    client = FakeClient({**routes(reviews=reviews), **permission("merge-bot", "admin", "admin")})
    assert facts_read(client).facts["approvals"] == 1  # the merge account in another case is still itself
    assert f"/repos/{REPO}/collaborators/merge-bot/permission" not in client.paths("GET")
    # its own login unknown: no approval counts
    guarded_by(monkeypatch, replace(GUARDED, merger_login=None))
    assert facts_read(FakeClient(routes(reviews=reviews))).facts["approvals"] == 0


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


GATE = (
    ".github/workflows/ci.yml",
    ".github/pr-guard.json",
    ".github/auto-merge.json",
    ".github/a38.json",
    ".agent/ci.json",
    "src/agent_cli/a38_guard.py",
    "src/agent_cli/a38_review.py",
    "src/agent_cli/pr_guard_config.py",
    "src/agent_cli/pr_lifecycle.py",
    "src/agent_cli/readme_only.py",
    "src/agent_hub/automerge/store.py",
    "src/agent_hub/automerge/conditions.py",
    "src/agent_hub/contexts/watch.py",
    "src/agent_hub/db/migrations/20261211124936_auto_merge.sql",
    "src/agent_hub/db/migrations/20261212055535_auto_merge_restarted.sql",
    "src/agent_hub/db/migrations/20261214104512_auto_merge_classed.sql",
    "src/agent_hub/db/migrations/20261214182732_auto_merge_finished.sql",
    "src/agent_hub/db/migrations/20261215105049_auto_merge_class_reason.sql",
    "src/agent_hub/operations/releases.py",
    "src/agent_hub/operations/register.py",
    "src/agent_runner/github/automerge.py",
    "src/agent_runner/github/watch.py",
    "src/agent_runner/github/approval_policy.py",
    "src/agent_runner/github/approval-policy.json",
    "src/agent_runner/github/approval_gate.py",
    "src/agent_runner/github/merge.py",
    "src/agent_runner/github/merge_release.py",
    "src/agent_runner/github/review_rule.py",
    "src/agent_runner/github/checks_rule.py",
    "src/agent_runner/crypto/prnotice.py",
    "src/agent_runner/reviews/criteria.py",
    "src/agent_runner/store/migrations/20261211125621_auto_merge_attempt.sql",
    "src/agent_platform/automerge.py",
    "docs/platform/adr/695-auto-merge-per-task-and-pull-request.md",
    "docs/platform/adr/1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md",
    "docs/pull-request-lifecycle.md",
    "contracts/changes/ADR-695.md",
    "contracts/changes/ADR-1276.md",
    "contracts/changes/MERGE-RELEASE-BASE.md",
    "contracts/modes/auto_merge.json",
    "contracts/api/workgroup-auto-merge.request.json",
    "contracts/api/workgroup-auto-merge.response.json",
    "contracts/api/workgroup-auto-merge-put.request.json",
    "contracts/api/workgroup-auto-merge-put.response.json",
    "contracts/api/workgroup-pr-link-auto-merge-put.request.json",
    "contracts/api/workgroup-pr-link-auto-merge-put.response.json",
    "contracts/audit/pr.auto_merge.json",
    "contracts/audit/pr.auto_merge_setting.json",
    "contracts/audit/workgroup.auto_merge.json",
    "contracts/audit/read.workgroup.auto_merge.json",
    "contracts/enums/auto-merge-reasons.json",
)
"""Every file of the gate (ADR-695 section 4): each must match a built-in protected path."""


def test_the_built_in_protected_paths_cover_the_whole_gate() -> None:
    """The hub's list (`agent_hub.automerge.store.PROTECTED_PATHS`) as the device matches it: every file of the gate is
    protected, every pattern fits the contract (at most 64, printable, at most 200 characters) and the device's order
    reader takes the list."""
    from agent_hub.automerge.store import PROTECTED_PATHS  # noqa: PLC0415 - the hub's list, read as the device gets it

    root = Path(__file__).resolve().parents[4]
    for path in GATE:
        assert automerge.matches([path], PROTECTED_PATHS), path
        if "/workflows/" not in path:
            assert (root / path).is_file(), path  # a pattern that names a file that is gone protects nothing
    assert 1 <= len(PROTECTED_PATHS) <= 64
    assert all(re.fullmatch(r"[ -~]{1,200}", pattern) for pattern in PROTECTED_PATHS)
    found = automerge.order_of(order_json(protected_paths=list(PROTECTED_PATHS)))
    assert found is not None
    assert found.protected_paths == PROTECTED_PATHS
    assert not automerge.matches(["src/agent_hub/contexts/tasks.py", "contracts/api/workgroup.json"], PROTECTED_PATHS)


@pytest.mark.parametrize(
    "path", ["src/agent_runner/github/approval_gate.py", "src/agent_cli/readme_only.py", "src/app.py"]
)
def test_a_change_to_a_judge_of_the_gate_is_protected(path: str) -> None:
    """The A38 judge of `agent/approval` (`approval_gate`) and the guard's reader of `markdown_only` (`readme_only`)
    are part of the gate: a pull request that changes either is protected with the hub's list."""
    from agent_hub.automerge.store import PROTECTED_PATHS  # noqa: PLC0415 - the hub's list, read as the device gets it

    order = replace(ORDER, protected_paths=PROTECTED_PATHS)
    facts = facts_read(FakeClient(routes(files=[{"filename": path}])), order).facts
    assert facts["protected"] is (path != "src/app.py")


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"commit": {"committer": {"date": "2026-12-11T10:00:00Z"}}}, "2026-12-11T10:00:00.000Z"),
        ({"commit": {"committer": {"date": "2026-12-11T12:00:00.123456+02:00"}}}, "2026-12-11T10:00:00.123Z"),
    ],
)
def test_the_time_of_the_head_commit(data: dict[str, Any], expected: str) -> None:
    """A committer time after the push (set ahead by the author) counts: the newest of both."""
    client = FakeClient(routes())
    client.routes[("GET", f"/repos/{REPO}/commits/{HEAD}")] = data
    assert facts_read(client).facts["head_at"] == expected


def activity(after: str = HEAD, at: Any = "2026-12-11T10:00:00Z") -> dict[str, Any]:
    return {"after": after, "timestamp": at, "activity_type": "push"}


@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        # a backdated committer time does not shorten the quiet time: the push time counts
        ([activity(at="2026-12-11T15:30:00Z")], "2026-12-11T15:30:00.000Z"),
        # the newest push that set the branch to the head (pushed, reset, pushed again)
        (
            [
                activity(at="2026-12-11T12:00:00Z"),
                activity(OTHER, "2026-12-11T13:00:00Z"),
                activity(at="2026-12-11T14:00:00Z"),
            ],
            "2026-12-11T14:00:00.000Z",
        ),
        ([activity(at="not a time"), activity(at="2026-12-11T11:00:00Z")], "2026-12-11T11:00:00.000Z"),
        ([activity(at="2026-12-11T11:00:00"), activity(at="2026-12-11T11:30:00Z")], "2026-12-11T11:30:00.000Z"),
        (["x", activity(at="2026-12-11T11:00:00Z")], "2026-12-11T11:00:00.000Z"),
    ],
)
def test_the_head_time_is_the_push_time_github_names(entries: list[Any], expected: str) -> None:
    client = FakeClient(routes())
    backdated = {"commit": {"committer": {"date": "2026-01-01T00:00:00Z"}}}
    client.routes[("GET", f"/repos/{REPO}/commits/{HEAD}")] = backdated
    client.routes[("GET", f"/repos/{REPO}/activity")] = entries
    assert facts_read(client).facts["head_at"] == expected
    asked = [params for method, path, params in client.calls if path == f"/repos/{REPO}/activity"]
    assert asked == [{"ref": "refs/heads/feature-x", "per_page": 100}]


@pytest.mark.parametrize("answer", [{"commit": {}}, GitHubError("server_error", status=500), "x"])
def test_a_committer_time_that_does_not_read_leaves_the_push_time(answer: Any) -> None:
    client = FakeClient(routes())
    client.routes[("GET", f"/repos/{REPO}/commits/{HEAD}")] = answer
    assert facts_read(client).facts["head_at"] == "2026-12-11T10:00:00.000Z"


def now_between(found: str, before: datetime) -> bool:
    return before <= datetime.fromisoformat(found.replace("Z", "+00:00")) <= datetime.now(UTC)


@pytest.mark.parametrize(
    "answer",
    [
        [],  # no push of the head listed (pushed before the branch's listed activity, or not to this repository)
        [activity(OTHER)],
        [activity(at=None)],
        GitHubError("server_error", status=500),
        {"after": HEAD},  # no list
    ],
)
def test_without_a_push_time_the_head_time_is_the_time_of_the_read(answer: Any) -> None:
    """Fail closed: a quiet time then waits a full period from now."""
    client = FakeClient(routes())
    client.routes[("GET", f"/repos/{REPO}/activity")] = answer
    before = datetime.now(UTC).replace(microsecond=0)
    assert now_between(facts_read(client).facts["head_at"], before)
    assert f"/repos/{REPO}/commits/{HEAD}" not in client.paths("GET")  # the committer time alone is never trusted


def test_a_head_branch_out_of_form_has_no_push_time() -> None:
    pull = pull_data(head={"sha": HEAD, "ref": None, "repo": {"full_name": REPO}})
    client = FakeClient(routes(pull=pull))
    before = datetime.now(UTC).replace(microsecond=0)
    assert now_between(facts_read(client).facts["head_at"], before)
    assert f"/repos/{REPO}/activity" not in client.paths("GET")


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


@pytest.mark.parametrize(
    ("patterns", "expected"),
    [((), True), (("main", "release/*"), True), (("develop",), False), (("dev*",), False)],
)
def test_a_base_the_workgroup_protects_fails_the_criteria(patterns: tuple[str, ...], expected: bool) -> None:
    """`github.merge` refuses a protected base (`branch_protected`): the facts say so as `criteria` false."""
    settings = replace(SETTINGS, protected_branches=patterns)
    assert facts_read(FakeClient(routes()), settings=settings).facts["criteria"] is expected


def test_agent_cis_merge_gate_of_a_gated_repository_is_part_of_the_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """A gated repository's merge gate (`merge._decide` with the gate alone) that holds the head is `checks` failure;
    a repository without the gate reads nothing more."""
    plain = FakeClient(routes())
    assert facts_read(plain).facts["checks"] == "success"
    # the gate holds: the CI controller named no app yet (`merge.GATE_NO_APP`), as `github.merge` refuses
    gated = FakeClient(routes())
    assert facts_read(gated, gate=merge.Gate(None)).facts["checks"] == "failure"
    seen: list[Any] = []

    async def passes(client: Any, **kwargs: Any) -> str:
        seen.append(kwargs)
        return "develop"

    monkeypatch.setattr(merge, "_decide", passes)
    strict = replace(
        SETTINGS, protected_branches=("main",), merge_criteria=MergeCriteria(checks_green=True, github_approvals=1)
    )
    gate = merge.Gate("agent-ci[bot]")
    found = facts_read(FakeClient(routes()), settings=strict, gate=gate).facts
    assert (found["checks"], found["criteria"]) == ("success", True)
    [called] = seen
    # the gate alone: the workgroup's rules are the `criteria` fact's
    assert (called["settings"].merge_criteria, called["settings"].protected_branches) == (MergeCriteria(), ())
    assert called["settings"].separate_duties is False
    assert (called["gate"], called["params"]) == (gate, {"repo": REPO, "number": 5, "head_sha": HEAD})
    assert (called["session"].id, called["session"].wg_id, called["failure"]) == ("", WG, automerge.Refusal)

    async def unread(client: Any, **kwargs: Any) -> str:
        raise GitHubError("server_error", status=502)

    monkeypatch.setattr(merge, "_decide", unread)
    assert facts_read(FakeClient(routes()), gate=merge.Gate("agent-ci[bot]")).facts["checks"] == "failure"


def test_the_merger_is_no_session_of_the_links_workgroup() -> None:
    found = automerge.merger_session(TARGET)
    assert (found.id, found.wg_id, found.task_id, found.parent_id) == ("", WG, TASK, None)
    refusal = automerge.Refusal("rights_denied", message="no")
    assert (refusal.code, str(refusal)) == ("rights_denied", "no")


def guarded_by(monkeypatch: pytest.MonkeyPatch, guarded: automerge.Guarded) -> None:
    monkeypatch.setattr(automerge, "guard_sync", lambda api, repo, number, head, config: guarded)


@pytest.mark.parametrize(
    ("guarded", "commits", "expected"),
    [
        (GUARDED, [commit(AUTHOR_ID), commit(None, 7)], True),
        (GUARDED, [], True),
        # the merge account is the pull request's author or posted a counted review comment (D4)
        (replace(GUARDED, people=frozenset({AUTHOR_ID, MERGER_ID})), [commit(AUTHOR_ID)], False),
        (replace(GUARDED, merger=AUTHOR_ID), [commit(7)], False),
        # the merge account wrote or committed a commit of the pull request
        (GUARDED, [commit(AUTHOR_ID), commit(MERGER_ID, AUTHOR_ID)], False),
        (GUARDED, [commit(AUTHOR_ID, MERGER_ID)], False),
        # its own user or the people of the head cannot be read
        (replace(GUARDED, merger=None), [commit(AUTHOR_ID)], False),
        (replace(GUARDED, people=None), [commit(AUTHOR_ID)], False),
        # GitHub lists at most 250 commits: a list that long may hide one of the merge account's
        (GUARDED, [commit(AUTHOR_ID)] * automerge.MAX_COMMITS, False),
        (GUARDED, [commit(AUTHOR_ID)] * (automerge.MAX_COMMITS - 1), True),
        (GUARDED, ["x"], False),
    ],
)
def test_the_merge_account_is_none_of_the_people_of_the_head_always(
    monkeypatch: pytest.MonkeyPatch, guarded: automerge.Guarded, commits: list[Any], expected: bool
) -> None:
    """Decision D4 also without separate duties: author, reviewer and merger stay apart."""
    guarded_by(monkeypatch, guarded)
    client = FakeClient(routes())
    client.routes[("ITEMS", f"/repos/{REPO}/pulls/5/commits")] = commits
    assert facts_read(client).facts["criteria"] is expected


@pytest.mark.parametrize(
    ("commits", "expected"),
    [
        ([], True),
        ([{"author": {"id": 1}, "committer": {"id": 2}}], True),
        ([{"author": {"id": 9}}], False),
        ([{"committer": {"id": 9}}], False),
        ([{"author": None, "committer": "9"}], True),
        ([{"author": {"id": "9"}}], True),
        ([{"author": {"id": 1}}, {"author": {"id": 1}, "committer": {"id": 9}}], False),
    ],
)
def test_duties_apart_reads_author_and_committer(commits: list[dict[str, Any]], expected: bool) -> None:
    assert automerge.duties_apart(9, commits) is expected


@pytest.mark.parametrize(
    ("author", "comments", "expected"),
    [
        (3, (None, None), frozenset({3})),
        (3, ({"user": {"id": 3}}, {"user": {"id": 21}}), frozenset({3, 21})),
        (3, ({"user": {"id": 21}}, None), frozenset({3, 21})),
        (3, ({"user": None},), None),
        (3, ({"user": {"id": "21"}},), None),
        (3, ({},), None),
        (None, (None,), None),
        (True, (None,), None),
    ],
)
def test_the_people_of_the_head(author: Any, comments: tuple[Any, ...], expected: frozenset[int] | None) -> None:
    assert automerge.people_of(author, comments) == expected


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

    def held(api: Any, repo: str, number: int, head: str, config: Any) -> automerge.Guarded:
        seen.append((type(api).__name__, repo, number, head, config))
        return replace(GUARDED, draft_hold="held", review2="defects")

    monkeypatch.setattr(automerge, "guard_sync", held)
    facts = facts_read(FakeClient(routes())).facts
    assert (facts["draft_hold"], facts["review2"], facts["criteria"]) == ("held", "defects", True)
    assert seen == [("FactsApi", REPO, 5, HEAD, CONFIG)]

    def transient(api: Any, repo: str, number: int, head: str, config: Any) -> automerge.Guarded:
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
    """A hold is released only by a first-run review comment on exactly the head that is newer than the hold; whether
    the pull request is a draft changes none of that."""
    found = {
        automerge.hold_state(
            status_word, hold, draft=draft, head=HEAD, first_head=first_head, first_created_at=first_at
        )
        for draft in (False, True)
    }
    assert found == {expected}


@pytest.mark.parametrize(("draft", "expected"), [(True, "pending"), (False, "none")])
def test_a_pending_hold_holds_only_a_draft(draft: bool, expected: str) -> None:
    """`pending` (no person's hold, the timeline ends on a Ready) holds while the pull request is a draft, as lifecycle
    reconciliation holds it; a ready pull request it leaves unheld (DFXswiss/agent#965 waited forever on it)."""
    assert automerge.hold_state("pending", None, draft=draft, head=HEAD, first_head="", first_created_at="") == expected


def second_run(defects: Any) -> dict[str, Any]:
    block = json.dumps({"schema": "a38-review/v2", "defects": defects})
    return {"body": f"<!-- A38-REVIEW:v1\n{block}\n-->"}


REVIEW_BLOCKS: dict[str, dict[str, Any]] = {
    "zero": {"defects": 0, "head": HEAD},
    "zero-upper": {"defects": 0, "head": HEAD.upper()},
    "two": {"defects": 2, "head": HEAD},
    "zero-older": {"defects": 0, "head": OTHER},
    "two-older": {"defects": 2, "head": OTHER},
    "zero-no-head": {"defects": 0},
    "false": {"defects": False, "head": HEAD},
    "float": {"defects": 0.0, "head": HEAD},
    "text": {"defects": "0", "head": HEAD},
}
"""The machine blocks of review comments as `parse_review_block` reads them (`broken`: one that does not parse)."""


def parsed_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    def parse(body: str) -> dict[str, Any]:
        if body == "broken":
            raise a38_review.ReviewError("no block")
        return REVIEW_BLOCKS[body]

    monkeypatch.setattr(a38_review, "parse_review_block", parse)


@pytest.mark.parametrize(
    ("status_word", "comment", "expected"),
    [
        ("blocking", None, "defects"),
        ("clear", "zero", "clean"),
        ("clear", "zero-upper", "clean"),
        ("clear", "two", "defects"),
        ("clear", "broken", "missing"),
        ("clear", None, "missing"),
        # a second run the guard lets cover the head although it names an older one is no Review 2 of this head
        ("clear", "zero-older", "missing"),
        # a run with defects stays `defects`, whichever head it names: it never lets a head merge
        ("clear", "two-older", "defects"),
        ("clear", "zero-no-head", "missing"),
        # defects that are no integer are no result: `false == 0` and `0.0 == 0` in Python
        ("clear", "false", "missing"),
        ("clear", "float", "missing"),
        ("clear", "text", "defects"),  # the review rule reads a defects count that is not 0 as defects
        ("absent", None, "missing"),
        ("review is stale: aaaaaaa -> bbbbbbb", None, "missing"),
        ("review ancestry unavailable", None, "missing"),
    ],
)
def test_review_2_is_the_guards_newest_second_run(
    monkeypatch: pytest.MonkeyPatch, status_word: str, comment: Any, expected: str
) -> None:
    """Stricter than the guard: a second run with any defect is `defects`, also when they do not block the merge, and
    only a second run that names exactly the head is clean."""
    parsed_blocks(monkeypatch)
    monkeypatch.setattr(a38_review, "is_stale_review_reason", lambda reason: str(reason).startswith("review is stale"))
    found = None if comment is None else {"body": comment}
    assert automerge.review2_of(status_word, found, HEAD) == expected


def test_no_opener_waives_review_2_and_another_model_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """`one_review_authors` waives no Review 2 for a merge (ADR-1153): no second run is `missing` for every opener, and
    a clean second run whose lanes do not name the model the base names is `missing` as well."""
    parsed_blocks(monkeypatch)
    monkeypatch.setattr(a38_review, "is_stale_review_reason", lambda reason: str(reason).startswith("review is stale"))
    assert automerge.review2_of("absent", None, HEAD) == "missing"
    assert automerge.review2_of("review is stale: aaaaaaa -> bbbbbbb", None, HEAD) == "missing"
    assert automerge.review2_of("clear", {"body": "zero"}, HEAD) == "clean"
    assert automerge.review2_of("clear", {"body": "zero"}, HEAD, "another-model") == "missing"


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


REVIEWER_ID = 21
"""The poster of the counted Review 2 comment of `guard_world`."""
PEOPLE = frozenset({3, REVIEWER_ID})


FABLE_LANES = [
    {"id": "conformity-b", "result": "pass", "model_number": "claude-fable-5-2"},
    {"id": "logic-b", "result": "pass", "model_number": "claude-fable-5-2"},
]
"""The pass lanes of a second run with the model the shipped policy names for `develop` (ADR-1153)."""
V2 = {"schema": "a38-review/v2"}
"""The schema of a parsed review block whose pass lanes name their model number (`review_rule.model_named`)."""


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

    first = {"body": f"first {HEAD}", "created_at": "2026-12-11T11:00:00Z", "user": {"id": 3}}
    second = {"body": "zero", "user": {"id": REVIEWER_ID}}
    monkeypatch.setattr(a38_guard, "fetch_pull", answer("fetch_pull", SNAP))
    monkeypatch.setattr(a38_guard, "collect_comments", answer("collect_comments", [first]))
    monkeypatch.setattr(readme_only, "pull_markdown_and_guard_docs", answer("markdown", (False, False)))
    monkeypatch.setattr(a38_review, "review_rules_bound", answer("rules_bound", True))
    monkeypatch.setattr(a38_review, "_head_committed_at", answer("committed_at", "2026-12-11T09:00:00Z"))
    monkeypatch.setattr(a38_review, "_covering_review_heads", answer("covering", ({}, set(), set())))
    monkeypatch.setattr(a38_review, "select_review_comment", answer("select", (first, [])))
    monkeypatch.setattr(a38_review, "_second_run_selection", answer("second", ("clear", second)))
    monkeypatch.setattr(a38_review, "_declared_sha", lambda body: HEAD)
    monkeypatch.setattr(
        a38_review, "parse_review_block", lambda body: {**V2, "defects": 0, "head": HEAD, "lanes": FABLE_LANES}
    )
    monkeypatch.setattr(a38_guard, "load_draft_hold", answer("hold", ("ok", HOLD)))
    return seen


def test_the_guards_readers_give_the_hold_and_review_2(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = guard_world(monkeypatch)
    api: Any = StubApi()
    # the first run released the hold; the merge account and the people of the head (author, Review 1 and 2 posters)
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG) == automerge.Guarded("none", "clean", 11, PEOPLE, "merger", "clean")
    covering = next(kwargs for name, kwargs in seen if name == "covering")
    assert covering == {"base_sha": OTHER, "author_id": 3, "guard_user_id": 11}
    second = next(kwargs for name, kwargs in seen if name == "second")
    assert second["covered_at"] == {HEAD: "2026-12-11T09:00:00Z"}
    assert (second["head"], second["guard_user_id"], second["author_id"]) == (HEAD, 11, 3)
    hold = next(kwargs for name, kwargs in seen if name == "hold")
    assert hold == {"guard_user_id": 11}


def test_a_review_2_of_another_model_than_the_policy_names_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1153 (#1087): the shipped policy names the model of Review 2 for `develop`; a clean second run of another
    model does not count - `missing`, also for a one-review opener. A base it names none for takes any."""
    guard_world(monkeypatch)
    other = [{**lane, "model_number": "claude-opus-5-5"} for lane in FABLE_LANES]
    monkeypatch.setattr(
        a38_review, "parse_review_block", lambda body: {**V2, "defects": 0, "head": HEAD, "lanes": other}
    )
    api: Any = StubApi()
    assert GUARD_SYNC(api, REPO, 5, HEAD, {}).review2 == "missing"
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG).review2 == "missing"
    guard_world(monkeypatch, fetch_pull=replace(SNAP, base_ref="feature-base"))
    monkeypatch.setattr(
        a38_review, "parse_review_block", lambda body: {**V2, "defects": 0, "head": HEAD, "lanes": other}
    )
    assert GUARD_SYNC(api, REPO, 5, HEAD, {}).review2 == "clean"


def test_a_one_review_opener_has_no_review_2_waived(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1153: the opener is listed in `one_review_authors` of the trusted file (`CONFIG`); without a second run its
    Review 2 is `missing`, so the hub orders no auto-merge."""
    guard_world(monkeypatch, second=("absent", None))
    api: Any = StubApi()
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG).review2 == "missing"
    assert GUARD_SYNC(api, REPO, 5, HEAD, {}).review2 == "missing"


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        # the last word is `review1`: the guard's first run on the head, `missing` when the review read failed
        ({"fetch_pull": GuardError("gone")}, ("unavailable", "missing", None, None, "missing")),
        ({"rules_bound": None}, ("held", "missing", 11, None, "missing")),
        ({"committed_at": None}, ("held", "missing", 11, None, "missing")),
        ({"fetch_pull": replace(SNAP, head_sha=OTHER)}, ("held", "missing", 11, None, "missing")),
        ({"collect_comments": GuardError("gone")}, ("held", "missing", 11, None, "missing")),
        ({"select": (None, ["review completion comment missing"])}, ("held", "clean", 11, PEOPLE, "missing")),
        ({"second": ("absent", None)}, ("none", "missing", 11, frozenset({3}), "clean")),
        ({"second": ("clear", {"body": "zero"})}, ("none", "clean", 11, None, "clean")),  # a counted poster unknown
        ({"hold": GuardError("timeline")}, ("unavailable", "clean", 11, PEOPLE, "clean")),
        ({"hold": ("unavailable", None)}, ("unavailable", "clean", 11, PEOPLE, "clean")),
        ({"hold": ("ok", None)}, ("none", "clean", 11, PEOPLE, "clean")),
    ],
)
def test_the_guards_readers_fail_closed(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any], expected: tuple[Any, ...]
) -> None:
    guard_world(monkeypatch, **answers)
    api: Any = StubApi()
    *guarded, review1 = expected
    login = None if expected[2] is None else "merger"  # the merge account's own login with its user
    found = replace(automerge.Guarded(*guarded), merger_login=login, review1=review1)
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG) == found


def test_a_failure_after_the_selection_leaves_the_people_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    """The people of the head are only known when the whole review read succeeded."""
    guard_world(monkeypatch)

    def broken(record: Any, which: str, comment: Any) -> None:
        raise RuntimeError("unexpected answer")

    monkeypatch.setattr(a38_review, "_record_review_comment", broken)
    api: Any = StubApi()
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG) == automerge.Guarded("held", "missing", 11, None, "merger", "missing")


def test_the_guards_readers_fail_closed_without_their_own_user(monkeypatch: pytest.MonkeyPatch) -> None:
    guard_world(monkeypatch)
    api: Any = StubApi(GuardError("guard identity unavailable"))
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG) == automerge.Guarded("unavailable", "missing", None, None)


LOAD_DRAFT_HOLD = a38_guard.load_draft_hold
"""The guard's own timeline reader (`guard_world` replaces it; the timeline tests below put it back)."""
GUARD_ID = 11
"""The merge account's own user (`StubApi`), the guard user `load_draft_hold` skips."""


class TimelineApi(StubApi):
    """`StubApi` with the pull request's issue timeline as GitHub lists it, newest first (`events`), or a failure."""

    def __init__(self, events: Any) -> None:
        super().__init__()
        self.events = events

    def iter_pages_newest_first(self, path: str, **_kwargs: Any) -> Iterator[Any]:
        assert path == f"/repos/{REPO}/issues/5/timeline"
        if isinstance(self.events, BaseException):
            raise self.events
        yield from self.events


def timeline_event(kind: str, at: str, *, login: str = "person", ident: int = 5, kind_of: str = "User") -> Any:
    """One draft or ready event of the issue timeline (`actor.type` `kind_of`)."""
    return {"event": kind, "id": 900, "created_at": at, "actor": {"id": ident, "login": login, "type": kind_of}}


BOT_READY = timeline_event("ready_for_review", "2026-12-11T17:29:54Z", login="dfx-agent[bot]", ident=99, kind_of="Bot")
"""DFXswiss/agent#965: opened as a draft, made ready by the agent's App, never set back to draft."""
PERSON_READY = timeline_event("ready_for_review", "2026-12-11T17:29:54Z")
PERSON_DRAFT_AFTER_REVIEW = timeline_event("convert_to_draft", "2026-12-11T12:00:00Z")
"""Newer than the first run of `guard_world` (11:00) on the head: it holds."""
PERSON_DRAFT_BEFORE_REVIEW = timeline_event("convert_to_draft", "2026-12-11T10:00:00Z")
"""Older than the first run of `guard_world` (11:00) on the head: that first run released it."""
GUARD_DRAFT = timeline_event("convert_to_draft", "2026-12-11T12:00:00Z", login="merger", ident=GUARD_ID)
COMMENTED = {"event": "commented", "id": 901, "created_at": "2026-12-11T18:00:00Z"}


@pytest.mark.parametrize(
    ("events", "draft", "expected"),
    [
        ([COMMENTED, BOT_READY], False, "none"),  # #965: only a bot's Ready, the pull request is ready
        ([PERSON_READY], False, "none"),
        ([PERSON_READY, PERSON_DRAFT_AFTER_REVIEW], False, "none"),  # a person's Ready releases an older hold
        ([PERSON_DRAFT_AFTER_REVIEW, BOT_READY], False, "held"),
        ([BOT_READY, PERSON_DRAFT_AFTER_REVIEW], False, "held"),  # a bot's Ready releases no person's hold
        ([PERSON_DRAFT_AFTER_REVIEW], True, "held"),
        ([PERSON_DRAFT_BEFORE_REVIEW], True, "none"),  # released by the newer first run on the head, as today
        ([GUARD_DRAFT, BOT_READY], True, "none"),  # the guard's own draft holds nothing
        ([], False, "none"),
        ([BOT_READY], True, "pending"),  # draft while the timeline still ends on Ready: it has not caught up
        ([PERSON_READY], True, "pending"),
        (["not an event", BOT_READY], False, "unavailable"),
        ([{"event": "convert_to_draft", "id": 902, "created_at": "2026-12-11T12:00:00Z"}], False, "unavailable"),
        (GuardError("GitHub API denied (403): GET timeline"), False, "unavailable"),
    ],
)
def test_the_draft_hold_of_the_real_timeline_reader(
    monkeypatch: pytest.MonkeyPatch, events: Any, draft: bool, expected: str
) -> None:
    """`load_draft_hold` itself on a timeline: a Ready pull request without a person's hold is not held (#965, whose
    only draft/ready event is the App's Ready); a person's draft newer than the first run on the head holds; a timeline
    that does not read is `unavailable`, which the hub refuses like a hold."""
    guard_world(monkeypatch, fetch_pull=replace(SNAP, draft=draft))
    monkeypatch.setattr(a38_guard, "load_draft_hold", LOAD_DRAFT_HOLD)
    api: Any = TimelineApi(events)
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG).draft_hold == expected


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


def read_as(head: str = HEAD, facts_key: str = ATTEMPT.facts_key, base: str = "develop") -> automerge.Read:
    head_key = prnotice.head_key(KEYS.head, head_sha=head, tag=TAG)
    return automerge.Read({**PASSING, "head_key": head_key, "facts_key": facts_key}, head, base)


READING = (ops.READ_CONTENTS, automerge.READS)
"""The merge account's client that reads the base and `github.merge`'s checks of an attempt."""
MERGING = (automerge.MERGE_TYPE, ())


class Merger:
    """The merge account's client (`merger_client`) as a recorded fake: every client it opens and every call; the
    migration check of `github.merge` answers `migration` (it is proved in `merge`'s own tests)."""

    def __init__(self, answer: Any = None, settings: WorkgroupSettings = SETTINGS) -> None:
        self.client = FakeClient(
            {
                ("PUT", f"/repos/{REPO}/pulls/5/merge"): answer or {"merged": True, "sha": MERGE},
                ("GET", f"/repos/{REPO}/pulls/5"): pull_data(),
            }
        )
        self.settings = settings
        self.opened: list[tuple[str, tuple[str, ...]]] = []
        self.scopes: list[frozenset[str]] = []  # the reading scope (`app.READING`) each client is opened in
        self.migration: str | None = None
        self.migrations: list[tuple[str, frozenset[str]]] = []
        self.leaving: BaseException | None = None

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        @asynccontextmanager
        async def merger_client(
            env: Any, target: Any, order: Any, op_type: str, reads: tuple[str, ...] = ()
        ) -> AsyncIterator[tuple[Any, WorkgroupSettings]]:
            self.opened.append((op_type, reads))
            self.scopes.append(app.READING.get())
            with app.reading(*reads):  # as the real one: its reads add up for every client opened inside
                yield self.client, self.settings
            if self.leaving is not None and op_type == ops.READ_CONTENTS:
                raise self.leaving

        async def migration_refusal(github: Any, *, repo: str, number: int, base_ref: str) -> str | None:
            assert (github, repo, number) == (self.client, REPO, 5)
            # the scope the facts' client reads in: the pull request's files of the migration check among them
            self.migrations.append((base_ref, app.READING.get()))
            return self.migration

        monkeypatch.setattr(automerge, "merger_client", merger_client)
        monkeypatch.setattr(merge, "migration_refusal", migration_refusal)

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
        assert merger.opened == [READING, MERGING]
        assert merger.scopes == [frozenset(), frozenset()]  # the merge client: no read of the facts' client
        assert merger.migrations == [("develop", frozenset(automerge.READS))]
        assert await rows(env) == [(ATTEMPT_ID, TASK, "merged", None, True, False)]
        assert await carried(env, read_as()) is None  # the same ID again: never carried out twice
        assert len(merger.puts()) == 1
        assert any("outcome=merged" in line for line in env.lines)

    with_env(store_dsn, body)


class LostAnswer(FakeClient):
    """GitHub merges on the merge call but its answer is lost (`502`); the pull request then reads merged when
    `merged` is true."""

    def __init__(self, routes: dict[tuple[str, str], Any], merged: bool, head: str = HEAD) -> None:
        super().__init__(routes)
        self.merged = merged
        self.head = head
        self.unreadable = False
        """After the merge call, GitHub answers no read of the pull request (`502`) while this is true."""
        self.called = False

    async def request(self, method: str, path: str, *, body: Any = None, params: Any = None, **_: Any) -> Answer:
        if method == "PUT":
            self.calls.append((method, path, body))
            self.called = True
            head = {"sha": self.head, "ref": "feature-x", "repo": {"full_name": REPO}}
            self.routes[("GET", f"/repos/{REPO}/pulls/5")] = pull_data(state="closed", merged=self.merged, head=head)
            raise GitHubError("server_error", status=502)
        if self.called and self.unreadable and method == "GET" and path == f"/repos/{REPO}/pulls/5":
            raise GitHubError("server_error", status=502)
        return await super().request(method, path, body=body, params=params)


@pytest.mark.parametrize(
    ("merged", "head", "expected"),
    [
        (True, HEAD, "merged"),
        # not merged on the first read, or merged at another head than the ordered one: nothing is decided yet, the row
        # keeps no outcome and a later round settles it (`outdated` when GitHub still reports no merge of the head)
        (False, HEAD, "outdated"),
        (True, OTHER, "outdated"),
    ],
)
def test_a_merge_whose_answer_was_lost_is_reported_merged(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, merged: bool, head: str, expected: str
) -> None:
    """Owner decision of 2026-12-15: every merge writes its `pr.auto_merge` row `merged`. A merge call whose answer is
    lost or out of form is `merged` once GitHub reports the pull request merged at exactly the ordered head, so the hub
    audits it (develop reported it `refused`, and the merge had no row `merged`). It is never `refused` on the first
    read (Review 2 of #1228 at abe01b1): GitHub may complete the merge moments later, so a first read without the merge
    keeps the row without an outcome, and `outcome_of` settles it on the hub's next order - `outdated` while GitHub
    still reports no merge of the ordered head."""
    merger = Merger()
    merger.client = LostAnswer(merger.client.routes, merged, head)
    merger.install(monkeypatch)
    order = replace(ORDER, attempt=ATTEMPT)

    async def body(env: Any) -> None:
        settled = expected == "merged"
        assert await carried(env, read_as()) == (automerge.MERGED if settled else automerge.UNSETTLED)
        assert merger.puts() == [{"sha": HEAD, "merge_method": "merge"}]
        first = ("merged", None) if settled else (None, None)
        # an unsettled row is not done, like a row the daemon stopped in
        assert await rows(env) == [(ATTEMPT_ID, TASK, *first, settled, False)]
        # the round of the call reports nothing of an unsettled attempt; the next one settles it from the pull request
        assert await automerge.outcome_of(env, TARGET, order, unsettled=None if settled else ATTEMPT_ID) == (
            {"id": ATTEMPT_ID, "outcome": "merged", "code": None} if settled else None
        )
        # not merged: `outdated` with `upstream_error`, which the hub counts against the head like a refusal
        code = None if settled else "upstream_error"
        if not settled:
            assert await automerge.outcome_of(env, TARGET, order) == {
                "id": ATTEMPT_ID,
                "outcome": expected,
                "code": code,
            }
        assert [row[2:4] for row in await rows(env)] == [(expected, code)]
        assert len(merger.puts()) == 1

    with_env(store_dsn, body)


def test_a_lost_merge_answer_not_merged_on_the_first_read_is_merged_on_the_next(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1228 at abe01b1: the merge call's answer is lost (`502`) and the read right after it still finds the
    pull request open; GitHub completes the merge moments later. The first read decides nothing (develop finished the
    row `refused` `upstream_error`: no `merged` row, and the task was told GitHub refused); the next round, on the hub's
    next order, reads the merge at the ordered head and reports `merged`, so the hub writes its `merged` row."""
    merger = Merger()
    lost = LostAnswer(merger.client.routes, merged=False)
    merger.client = lost
    merger.install(monkeypatch)
    order = replace(ORDER, attempt=ATTEMPT)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == automerge.UNSETTLED
        assert [row[2:4] for row in await rows(env)] == [(None, None)]
        assert await automerge.outcome_of(env, TARGET, order, unsettled=ATTEMPT_ID) is None
        head = {"sha": HEAD, "ref": "feature-x", "repo": {"full_name": REPO}}
        lost.routes[("GET", f"/repos/{REPO}/pulls/5")] = pull_data(state="closed", merged=True, head=head)
        assert await automerge.outcome_of(env, TARGET, order) == {"id": ATTEMPT_ID, "outcome": "merged", "code": None}
        assert [row[2:4] for row in await rows(env)] == [("merged", None)]
        assert await carried(env, read_as()) is None  # never carried out twice
        assert len(merger.puts()) == 1

    with_env(store_dsn, body)


@pytest.mark.parametrize(("carried_out", "unsettled"), [(automerge.UNSETTLED, ATTEMPT_ID), ("refused", None)])
def test_the_round_of_a_lost_answer_reports_no_outcome_of_it(
    monkeypatch: pytest.MonkeyPatch, carried_out: str, unsettled: str | None
) -> None:
    """`item`: the round whose merge call lost its answer asks `outcome_of` to leave that attempt unsettled, so only the
    round after it, on the hub's next order, reads the pull request again and settles it (Review 2 of #1228 at
    abe01b1); any other outcome is reported in the same round."""
    asked: list[str | None] = []

    async def carry_out(*_: Any, **__: Any) -> str:
        return carried_out

    async def outcome_of(env: Any, target: Any, order: Any, *, unsettled: str | None = None) -> None:
        asked.append(unsettled)

    async def facts_of(*_: Any) -> None:
        return None

    monkeypatch.setattr(automerge, "carry_out", carry_out)
    monkeypatch.setattr(automerge, "outcome_of", outcome_of)
    monkeypatch.setattr(automerge, "facts_of", facts_of)
    attempt = {"id": ATTEMPT_ID, "head_key": ATTEMPT.head_key, "facts_key": ATTEMPT.facts_key, "merge_method": "merge"}
    raw = {
        "identity_id": IDENTITY,
        "protected_paths": [".github/workflows/**"],
        "release_bases": ["main", "staging"],
        "checks": [],
        "attempt": attempt,
    }
    order = automerge.order_of(raw)
    assert order is not None
    assert order.attempt is not None
    assert asyncio.run(automerge.item(SENTINEL, TARGET, raw)) == {"facts": None, "attempt": None}
    assert asked == [unsettled]


@pytest.mark.parametrize(("merged", "expected"), [(True, "merged"), (False, "outdated")])
def test_a_lost_merge_answer_github_cannot_tell_is_settled_once_it_reads(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, merged: bool, expected: str
) -> None:
    """Review 1 of #1228 at c82bd66: the merge call's answer is lost (`502`) and GitHub then cannot be read either. The
    attempt is not `refused` - GitHub may have merged, and the hub would write no `merged` row and tell the task a
    refusal - but keeps no outcome, like a row the daemon stopped in; once GitHub reads again `outcome_of` settles it
    from the pull request: `merged` at the ordered head (the hub writes its `merged` row), else `outdated`."""
    merger = Merger()
    lost = LostAnswer(merger.client.routes, merged)
    lost.unreadable = True
    merger.client = lost
    merger.install(monkeypatch)
    order = replace(ORDER, attempt=ATTEMPT)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == automerge.UNSETTLED
        assert merger.puts() == [{"sha": HEAD, "merge_method": "merge"}]
        assert [row[2:4] for row in await rows(env)] == [(None, None)]
        assert any("outcome=unsettled" in line for line in env.lines)
        assert await automerge.outcome_of(env, TARGET, order) is None  # GitHub still cannot tell: nothing reported
        assert [row[2:4] for row in await rows(env)] == [(None, None)]
        lost.unreadable = False
        code = None if merged else "upstream_error"  # counted against the head by the hub
        assert await automerge.outcome_of(env, TARGET, order) == {"id": ATTEMPT_ID, "outcome": expected, "code": code}
        assert [row[2:4] for row in await rows(env)] == [(expected, code)]
        assert await carried(env, read_as()) is None  # never carried out twice
        assert len(merger.puts()) == 1

    with_env(store_dsn, body)


def test_an_attempt_without_a_push_time_on_both_reads_merges(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """No push time: `head_at` is the time of each read and differs between the hub's read and the one right before the
    merge call, yet the facts key stays the same - the ordered merge is carried out, no ordered/outdated loop."""
    merger = Merger()
    merger.install(monkeypatch)
    times = iter([datetime(2026, 12, 11, 10, 0, tzinfo=UTC), datetime(2026, 12, 11, 10, 7, tzinfo=UTC)])

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:
            return next(times)

    monkeypatch.setattr(automerge, "datetime", Clock)

    async def read() -> automerge.Read:
        client: Any = FakeClient(routes())
        client.routes[("GET", f"/repos/{REPO}/activity")] = []
        return await automerge.read_facts(client, pool=None, settings=SETTINGS, target=TARGET, order=ORDER)

    async def body(env: Any) -> None:
        decided = await read()
        attempt = automerge.Attempt(ATTEMPT_ID, decided.facts["head_key"], decided.facts["facts_key"])
        again: list[automerge.Read] = []

        async def reader() -> automerge.Read:
            again.append(await read())
            return again[-1]

        assert await automerge.carry_out(env, TARGET, ORDER, attempt, read=reader) == automerge.MERGED
        assert (decided.facts["head_at"], again[0].facts["head_at"]) == (
            "2026-12-11T10:00:00.000Z",
            "2026-12-11T10:07:00.000Z",
        )
        assert merger.puts() == [{"sha": HEAD, "merge_method": "merge"}]

    with_env(store_dsn, body)


@pytest.mark.parametrize(
    "read",
    [
        read_as(head=OTHER),  # a stale head: the hub decided on another one
        read_as(facts_key=key_of(10)),  # the facts changed since the hub decided
        read_as(base="main"),  # retargeted between the base's read and the lock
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
        assert merger.opened == [READING]
        assert merger.migrations == []
        assert await rows(env) == [(ATTEMPT_ID, TASK, "outdated", None, True, False)]

    with_env(store_dsn, body)


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (GitHubError("unprocessable", status=405), "rights_denied"),
        (GitHubError("conflict", status=409), "merge_outdated"),
        # Review 2 of #1228 at 92738b7: a clear refusal is refused and counted against the head, never unsettled
        (GitHubError("forbidden", status=403), "rights_denied"),
        (GitHubError("unprocessable", status=422), "rights_denied"),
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


@pytest.mark.parametrize(
    "answer",
    [
        GitHubError("server_error", status=502),
        GitHubError("unreachable", retryable=True),
        {"merged": False},
        "not an object",
        RuntimeError("broken"),
    ],
)
def test_a_merge_call_without_a_clear_answer_is_never_refused(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    """Review 2 of #1228 at abe01b1: a merge call whose answer is lost or out of form (`upstream_error`) refuses
    nothing, since GitHub may still complete the merge. The row keeps no outcome and is not done; a later round settles
    it from the pull request, `outdated` while GitHub reports it not merged."""
    merger = Merger(answer)
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == automerge.UNSETTLED
        assert await rows(env) == [(ATTEMPT_ID, TASK, None, None, False, False)]
        unclear = {"id": ATTEMPT_ID, "outcome": "outdated", "code": "upstream_error"}
        assert await automerge.outcome_of(env, TARGET, ORDER) == unclear
        assert await rows(env) == [(ATTEMPT_ID, TASK, "outdated", "upstream_error", True, False)]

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


def test_the_facts_are_read_again_under_githubs_merge_lock_of_the_base(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-855: the attempt holds `github.merge`'s lock of the repository and base while it reads the facts again,
    checks and merges; a merge that holds it already makes the attempt wait, a wait that runs out is `outdated`."""
    merger = Merger()
    merger.install(monkeypatch)
    key = merge.lock_key(REPO, "develop")
    held: list[bool] = []

    async def body(env: Any) -> None:
        async def reader() -> automerge.Read:
            held.append(merge.here(key).locked())
            async with store_session(env.context.pool) as conn:
                cur = await conn.execute(merge.TRY_LOCK, (key,))
                row = await cur.fetchone()
                held.append(row is not None and row[0] is False)  # another connection cannot take it
            return read_as()

        assert await automerge.carry_out(env, TARGET, ORDER, ATTEMPT, read=reader) == automerge.MERGED
        assert held == [True, True]
        assert not merge.here(key).locked()
        # another merge onto the same base holds the lock: the wait runs out, nothing is called, no refusal
        monkeypatch.setattr(merge, "LOCK_WAIT_S", 0.05)
        second = automerge.Attempt(str(uuid7()), ATTEMPT.head_key, ATTEMPT.facts_key)
        async with merge.here(key):
            assert await carried(env, read_as(), second) == automerge.OUTDATED
        assert len(merger.puts()) == 1
        assert (await rows(env))[-1][2:4] == ("outdated", None)

    with_env(store_dsn, body)


@pytest.mark.parametrize(
    ("world", "expected"),
    [
        # the workgroup protects the base (`branch_protected`): refused as `rights_denied`
        ((replace(SETTINGS, protected_branches=("develop",)), None, None), ("refused", "rights_denied")),
        # a merge criterion of the workgroup does not hold for the merger (no approval of the head)
        (
            (replace(SETTINGS, merge_criteria=MergeCriteria(github_approvals=1)), None, None),
            ("refused", "rights_denied"),
        ),
        # the base took a migration number since the hub decided (ADR-855)
        ((SETTINGS, None, "Take 0051_x."), ("refused", "merge_outdated")),
        # `github.merge`'s own read finds the pull request closed, another head or another base
        ((SETTINGS, [pull_data(), pull_data(state="closed")], None), ("outdated", None)),
        ((SETTINGS, [pull_data(), pull_data(head={"sha": OTHER})], None), ("outdated", None)),
        ((SETTINGS, [pull_data(), pull_data(base={"ref": "release-x"})], None), ("outdated", None)),
        # a pull request retargeted onto a release base after the hub decided is never merged either (the hub never
        # orders one: its fact `base_release`, `head_release`)
        ((SETTINGS, [pull_data(), pull_data(base={"ref": "main"})], None), ("outdated", None)),
        ((SETTINGS, [pull_data(), pull_data(base={"ref": "staging"})], None), ("outdated", None)),
        # the base cannot be read: nothing is called
        ((SETTINGS, [GitHubError("server_error", status=502)], None), ("outdated", None)),
    ],
)
def test_githubs_merge_checks_refuse_before_the_merge_call(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, world: tuple[Any, ...], expected: tuple[str, str | None]
) -> None:
    """`(settings, answers of GET /pulls/{n}, the migration check's refusal)` -> the attempt's outcome."""
    settings, pulls, migration = world
    merger = Merger(settings=settings)
    merger.client.routes[("ITEMS", f"/repos/{REPO}/pulls/5/reviews")] = []
    if pulls is not None:
        merger.client.routes[("GET", f"/repos/{REPO}/pulls/5")] = [ANSWERS, pulls]
    merger.migration = migration
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == expected[0]
        assert merger.puts() == []
        assert (await rows(env))[0][2:4] == expected

    with_env(store_dsn, body)


def test_agent_cis_merge_gate_refuses_before_the_merge_call(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A gated repository whose CI controller named no app yet: `github.merge` refuses (`merge.GATE_NO_APP`)."""
    merger = Merger()
    merger.client.routes.update(commit_routes(HEAD, [run("lint")], []))
    merger.install(monkeypatch)
    asked: list[str] = []

    def gate_of(context: Any, repo: str) -> merge.Gate:
        asked.append(repo)
        return merge.Gate(None)

    monkeypatch.setattr(merge, "gate_of", gate_of)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == automerge.REFUSED
        assert (await rows(env))[0][2:4] == ("refused", "rights_denied")
        assert merger.puts() == []
        assert asked == [REPO]

    with_env(store_dsn, body)


def test_an_attempt_whose_reader_cannot_be_opened_is_refused_not_connected(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Unconnected:
        """A merge account that cannot be opened."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.args = args

        async def __aenter__(self) -> Any:
            raise ops.NotConnected

        async def __aexit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(automerge, "merger_client", Unconnected)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == automerge.REFUSED
        assert (await rows(env))[0][2:4] == ("refused", "github_not_connected")

    with_env(store_dsn, body)


def test_a_failure_after_the_merge_call_keeps_its_outcome(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Letting go of the reader's client fails once GitHub merged: the attempt is still `merged`."""
    merger = Merger()
    merger.leaving = RuntimeError("closed")
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == automerge.MERGED
        assert (await rows(env))[0][2:4] == ("merged", None)
        # the same failure before the call (the facts moved): no merge, outdated
        second = automerge.Attempt(str(uuid7()), ATTEMPT.head_key, ATTEMPT.facts_key)
        assert await carried(env, read_as(head=OTHER), second) == automerge.OUTDATED
        assert len(merger.puts()) == 1

    with_env(store_dsn, body)


def test_an_attempt_on_a_base_without_migration_series_merges(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`github.merge`'s real migration check: a base that declares no series checks nothing (no reader opened)."""
    original = merge.migration_refusal
    merger = Merger()
    merger.install(monkeypatch)
    monkeypatch.setattr(merge, "migration_refusal", original)

    async def undeclared(client: Any, repo: str, ref: str) -> tuple[Any, ...]:
        return ()

    monkeypatch.setattr(migration_numbers, "read_series", undeclared)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == automerge.MERGED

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
        code = None if merged else "upstream_error"  # a merge call without a clear answer, counted by the hub
        assert found == {"id": ATTEMPT_ID, "outcome": expected, "code": code}
        assert merger.opened == [(ops.READ_CONTENTS, automerge.READS)]
        assert merger.puts() == []

    with_env(store_dsn, body)


@pytest.mark.parametrize(
    ("head", "expected"),
    [(HEAD, "merged"), (OTHER, "outdated"), ("not a sha", "outdated")],
)
def test_an_attempt_the_order_still_names_is_settled_merged_only_at_its_head(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, head: str, expected: str
) -> None:
    """A row the daemon stopped in while the order still names its attempt: only a merge of exactly the ordered head
    (`Attempt.head_key`) is its outcome; a pull request merged at another head - a person's merge of a newer head - or
    with a head out of form is `outdated`, so the hub writes no `merged` row for a merge it did not order."""
    merger = Merger()
    merger.client.routes[("GET", f"/repos/{REPO}/pulls/5")] = pull_data(
        state="closed", merged=True, head={"sha": head, "ref": "feature-x", "repo": {"full_name": REPO}}
    )
    merger.install(monkeypatch)
    order = replace(ORDER, attempt=ATTEMPT)

    async def body(env: Any) -> None:
        assert await automerge.begin(env, TARGET, ATTEMPT)
        code = None if expected == "merged" else "upstream_error"
        assert await automerge.outcome_of(env, TARGET, order) == {"id": ATTEMPT_ID, "outcome": expected, "code": code}
        assert merger.puts() == []

    with_env(store_dsn, body)


@pytest.mark.parametrize(
    ("head", "recorded", "expected"), [(HEAD, True, "merged"), (OTHER, True, "outdated"), (HEAD, False, "outdated")]
)
def test_an_attempt_named_only_by_its_id_is_merged_only_at_its_recorded_head(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, head: str, recorded: bool, expected: str
) -> None:
    """Review 2 of #1228 at 92738b7: the order no longer names the attempt with its head (`ORDER`), so the head its row
    recorded at `begin` decides - a merge of another head is `outdated`, and a row without a recorded head (written
    before the column) is never `merged` (fail closed)."""
    merger = Merger()
    merger.client.routes[("GET", f"/repos/{REPO}/pulls/5")] = pull_data(
        state="closed", merged=True, head={"sha": head, "ref": "feature-x", "repo": {"full_name": REPO}}
    )
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        if recorded:
            assert await automerge.begin(env, TARGET, ATTEMPT)
        else:
            async with env.transaction() as conn:
                await conn.execute(
                    "INSERT INTO runner.auto_merge_attempt (id, task_id, wg_id, epoch, tag)"
                    " VALUES (%s, %s, %s, %s, %s)",
                    (ATTEMPT_ID, TARGET.task_id, TARGET.wg_id, TARGET.epoch, TARGET.tag),
                )
        code = None if expected == "merged" else "upstream_error"
        assert await automerge.outcome_of(env, TARGET, ORDER) == {"id": ATTEMPT_ID, "outcome": expected, "code": code}
        assert merger.puts() == []

    with_env(store_dsn, body)


def test_an_attempt_the_daemon_stopped_in_waits_while_github_cannot_tell(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    merger = Merger()
    del merger.client.routes[("GET", f"/repos/{REPO}/pulls/5")]  # GitHub does not answer for the pull request
    merger.install(monkeypatch)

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
    raw = order_json(
        attempt={
            "id": ATTEMPT_ID,
            "head_key": ATTEMPT.head_key,
            "facts_key": ATTEMPT.facts_key,
            "merge_method": "merge",
        }
    )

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


@pytest.mark.parametrize("identity", [IDENTITY, None])
def test_a_pending_outcome_without_an_order_is_reported_and_nothing_merges(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, identity: str | None
) -> None:
    """ADR-695 section 10 point 2 (defect 1 of Review 2 on #956): the hub sends a link whose outcome alone is pending
    with `attempt` null - and `identity_id` null while the workgroup holds it. A device without a row for the hub's
    attempt carries nothing out and reports nothing; a device that stored the outcome reports it, also when the facts
    cannot be read; nothing merges either way."""
    merger = Merger()
    merger.install(monkeypatch)
    reads: list[str] = []

    async def facts_of(env: Any, target: Any, order: Any) -> automerge.Read | None:
        reads.append(order.identity_id)
        return None  # the facts cannot be read

    monkeypatch.setattr(automerge, "facts_of", facts_of)
    raw = order_json(identity_id=identity)

    async def body(env: Any) -> None:
        assert await automerge.item(env, TARGET, raw) == {"facts": None, "attempt": None}
        assert await rows(env) == []
        # the device merged right after the report that ordered it; the answer of its next report was lost
        assert await automerge.begin(env, TARGET, ATTEMPT)
        await automerge.finish(env, ATTEMPT_ID, automerge.MERGED, None)
        found = await automerge.item(env, TARGET, raw)
        assert found == {"facts": None, "attempt": {"id": ATTEMPT_ID, "outcome": "merged", "code": None}}
        assert merger.puts() == []
        assert merger.opened == []
        assert reads == ([IDENTITY, IDENTITY] if identity else [])  # no merge account: nothing read

    with_env(store_dsn, body)


def recorded(monkeypatch: pytest.MonkeyPatch) -> tuple[Merger, list[Any]]:
    """The merge account's client and the facts' reader, recorded (the reader would read passing facts)."""
    merger = Merger()
    merger.install(monkeypatch)
    reads: list[Any] = []

    async def facts_of(env: Any, target: Any, order: Any) -> automerge.Read | None:
        reads.append(order.identity_id)
        return read_as()

    monkeypatch.setattr(automerge, "facts_of", facts_of)
    return merger, reads


FULL = {"id": ATTEMPT_ID, "head_key": ATTEMPT.head_key, "facts_key": ATTEMPT.facts_key, "merge_method": "merge"}


@pytest.mark.parametrize("identity", [IDENTITY, None])
def test_a_pending_attempt_the_device_never_began_is_reported_outdated_and_never_carried_out(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, identity: str | None
) -> None:
    """`pending_attempt` without a row on this device: it never began the attempt (the ordering answer was lost), so it
    writes the row `outdated` and reports that until the hub took it - nothing read, nothing merged - and the row
    keeps a later full order of the same ID from being carried out (`begin`)."""
    merger, reads = recorded(monkeypatch)
    raw = order_json(identity_id=identity, pending_attempt={"id": ATTEMPT_ID})

    async def body(env: Any) -> None:
        found = await automerge.item(env, TARGET, raw)
        assert found == {"facts": None, "attempt": {"id": ATTEMPT_ID, "outcome": "outdated", "code": None}}
        assert await automerge.item(env, TARGET, raw) == found  # written once, reported until the hub took it
        assert [row[:5] for row in await rows(env)] == [(ATTEMPT_ID, TASK, "outdated", None, True)]
        assert (reads, merger.puts(), merger.opened) == ([], [], [])
        await automerge.item(env, TARGET, order_json(attempt=FULL))  # the same ID as a full order later
        assert merger.puts() == []
        assert await carried(env, read_as()) is None
        await automerge.acknowledge(env, [ATTEMPT_ID])
        assert (await automerge.item(env, TARGET, raw))["attempt"] is None
        assert merger.puts() == []

    with_env(store_dsn, body)


@pytest.mark.parametrize(("outcome", "code"), [("merged", None), ("refused", "rights_denied")])
def test_a_pending_attempt_the_device_carried_out_reports_its_stored_outcome(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, outcome: str, code: str | None
) -> None:
    """`pending_attempt` with a row: the stored outcome is reported as it is - never overwritten, nothing read."""
    merger, reads = recorded(monkeypatch)
    raw = order_json(identity_id=None, pending_attempt={"id": ATTEMPT_ID})

    async def body(env: Any) -> None:
        assert await automerge.begin(env, TARGET, ATTEMPT)
        await automerge.finish(env, ATTEMPT_ID, outcome, code)
        found = await automerge.item(env, TARGET, raw)
        assert found == {"facts": None, "attempt": {"id": ATTEMPT_ID, "outcome": outcome, "code": code}}
        assert [row[2:4] for row in await rows(env)] == [(outcome, code)]
        assert (reads, merger.puts()) == ([], [])

    with_env(store_dsn, body)


def test_an_order_without_a_merge_account_opens_no_client(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`merger_client` of an order whose `identity_id` is null: not connected, before anything is read (the session's
    scope is not even looked up)."""
    order = automerge.Order(None, ORDER.protected_paths, ORDER.release_bases, (), None, ATTEMPT_ID)
    looked_up: list[Any] = []

    async def scope_of(env: Any, target: Any) -> Any:
        looked_up.append(target)
        return None

    monkeypatch.setattr(automerge, "scope_of", scope_of)

    async def body(env: Any) -> None:
        with pytest.raises(ops.NotConnected):
            async with automerge.merger_client(env, TARGET, order, ops.READ_CONTENTS):
                pass  # never entered: the client is refused before its body
        assert await automerge.merged_now(env, TARGET, order, ATTEMPT.head_key) is None
        assert looked_up == []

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

    async def read_facts(
        client: Any, *, pool: Any, settings: Any, target: Any, order: Any, gate: Any, names: Any
    ) -> Any:
        assert (client, pool, settings, target, order) == (merger.client, "pool", SETTINGS, TARGET, ORDER)
        assert gate is None  # no gated repository on this device (`merge.gate_of`)
        assert names == NAMES  # the release branches of the hub's desired state (`merge_release.release_names`)
        found = answers.pop(0)
        if isinstance(found, BaseException):
            raise found
        return found

    monkeypatch.setattr(automerge, "read_facts", read_facts)
    lines: list[str] = []
    desired = {
        "limits": {"api": 5, "release_bases": ["staging", "main"], "release_heads": ["develop", "staging", "main"]}
    }
    env: Any = SimpleNamespace(context=SimpleNamespace(pool="pool"), log=lines.append, desired=desired)

    async def body() -> None:
        assert await automerge.facts_of(env, TARGET, ORDER) == read_as()
        assert await automerge.facts_of(env, TARGET, ORDER) is None
        assert merger.opened == [(ops.READ_CONTENTS, automerge.READS)] * 2
        assert lines == [f"runner.github auto_merge unread session_id={SESSION} error=Unread"]

    asyncio.run(body())


# --- the pull request text (owner decision of 2026-12-14, ADR-702 amendment) ----------------------------------------

RULES_TEXT = (Path(__file__).resolve().parents[4] / "CONTRIBUTING.md").read_text("utf-8")
RULES = {
    ("GET", f"/repos/{REPO}/contents/CONTRIBUTING.md"): {"content": base64.b64encode(RULES_TEXT.encode()).decode()}
}
"""The repository's written rule of the pull request text on the base branch (`.github/` has none: GitHub's 404)."""
KEPT_TEXT = {
    "title": "01a27446 - Feature",
    "body": (
        "EN:\nThe feature.\n\n## Production impact\n\n- Running processes: the feature runs.\n"
        "- Customers and partners: none - nobody sees a change.\n- Data changes: none - no row changes.\n"
        "- Deploy concerns: none - any order works.\n- Who has to act after the merge: nobody - no manual step.\n\n"
        "## Depends on\n\n- Companion PRs: none - it ships alone.\n"
        "- PRs touching the same files or functions: none - no other open change.\n- Merge order: any.\n"
    ),
}
"""A title and text that keep the rule: the summary and both sections of a pull request that changes code, with every
line of the template answered."""
PROSE_TEXT = {
    "title": "01a27446 - Feature",
    "body": "EN:\nThe feature.\n\n## Production impact\n\nNone.\n\n## Depends on\n\nNothing.\n",
}
"""#1184's form: both headings, prose instead of the lines of the template (ADR-702 second amendment)."""


def test_a_pull_request_text_that_breaks_the_rule_is_criteria_false() -> None:
    kept = FakeClient({**routes(pull=pull_data(**KEPT_TEXT)), **RULES})
    assert facts_read(kept).facts["criteria"] is True
    # pull request 1135: code changed, neither section shown
    broken = FakeClient({**routes(pull=pull_data(title="Feature", body="EN:\nThe feature.")), **RULES})
    assert facts_read(broken).facts["criteria"] is False
    # pull request 1184: both headings, but prose instead of the lines of the template
    prose = FakeClient({**routes(pull=pull_data(**PROSE_TEXT)), **RULES})
    assert facts_read(prose).facts["criteria"] is False
    # a rule that does not read fails closed
    unread = {("GET", f"/repos/{REPO}/contents/CONTRIBUTING.md"): GitHubError("server_error", status=502)}
    failing = FakeClient({**routes(pull=pull_data(**KEPT_TEXT)), **unread})
    assert facts_read(failing).facts["criteria"] is False
    # a repository that states no rule is not judged at the merge
    assert facts_read(FakeClient(routes(pull=pull_data(title="Feature")))).facts["criteria"] is True


def test_the_review_rule_refuses_the_attempt_before_the_merge_call(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1153: the A38 review rule of every merge (`review_rule.refusal`) refuses the attempt as `github.merge` does,
    on exactly the head and the base of the lock, before the merge call."""
    merger = Merger()
    merger.client.routes[("ITEMS", f"/repos/{REPO}/pulls/5/reviews")] = []
    merger.install(monkeypatch)
    asked: list[tuple[Any, ...]] = []

    async def refuses(client: Any, repo: str, number: int, *, head: str, base_ref: str, failure: Any) -> None:
        asked.append((repo, number, head, base_ref))
        raise failure("rights_denied", message="review_rule=review2_missing: missing")

    monkeypatch.setattr(review_rule, "refusal", refuses)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == automerge.REFUSED
        assert (await rows(env))[0][2:4] == ("refused", "rights_denied")
        assert merger.puts() == []
        assert asked == [(REPO, 5, HEAD, "develop")]

    with_env(store_dsn, body)


STATIC_WF = ".github/workflows/static.yml"
LIGHT_CONFIG = {**REQUIRING, "workflow_approval": {"enabled": True, "workflows": [CI, STATIC_WF]}}
"""Light checks: the required workflow `CI` with its check `Test`, and `static`, judged when it ran."""


def crun(name: str, conclusion: str | None, ident: int) -> dict[str, Any]:
    """A check run of `GET …/check-runs?filter=all` with its ID."""
    return {"id": ident, **run(name, conclusion, "completed" if conclusion else "in_progress")}


def light_routes(workflows: list[dict[str, Any]], check_runs: list[dict[str, Any]]) -> dict[tuple[str, str], Any]:
    """The trusted file with the light checks and the head's workflow runs and check runs (`filter=all`)."""
    return {
        ("GET", f"/repos/{REPO}/contents/.github/pr-guard.json"): contents(LIGHT_CONFIG),
        ("ITEMS", f"/repos/{REPO}/actions/runs?head_sha={HEAD}"): workflows,
        ("ITEMS", f"/repos/{REPO}/commits/{HEAD}/check-runs?filter=all"): check_runs,
    }


GREEN_TEST = [crun("Test", "success", 5)]
SUPERSEDED = (
    [wf(conclusion="cancelled"), wf(at="2026-12-11T11:00:00Z", ident=2), wf(STATIC_WF, ident=3)],
    [crun("Test", "cancelled", 4), crun("Test", "success", 5), crun("static", "success", 6)],
)


@pytest.mark.parametrize(
    ("workflows", "check_runs", "expected"),
    [
        ([wf(), wf(STATIC_WF, ident=2)], GREEN_TEST, "success"),
        ([wf(), wf(STATIC_WF, "failure", ident=2)], GREEN_TEST, "failure"),  # a light check that ran and failed
        ([wf()], GREEN_TEST, "success"),  # `static` did not run for the head's paths
        ([wf()], [], "failure"),  # the required check has no run on the head
        ([wf()], [crun("Test", "success", 4), crun("Test", "cancelled", 5)], "failure"),  # the newest run decides
        (*SUPERSEDED, "success"),  # a cancelled run a newer run replaced is no result
    ],
)
def test_the_light_checks_of_the_head_hold_the_facts(
    monkeypatch: pytest.MonkeyPatch, workflows: list[dict[str, Any]], check_runs: list[dict[str, Any]], expected: str
) -> None:
    """ADR-1153 decision 10: the light-check rule of every merge (`checks_rule`) holds the `checks` fact as
    `github.merge` would refuse the head, so the hub never orders such a merge."""
    monkeypatch.setattr(checks_rule, "refusal", REAL_LIGHT)
    client = requiring(config=LIGHT_CONFIG, workflows=workflows)
    client.routes.update(light_routes(workflows, check_runs))
    assert facts_read(client).facts["checks"] == expected


@pytest.mark.parametrize(
    ("workflows", "check_runs", "outcome"),
    [
        ([wf(), wf(STATIC_WF, "failure", ident=2)], GREEN_TEST, automerge.REFUSED),
        ([wf(STATIC_WF)], GREEN_TEST, automerge.REFUSED),  # the required workflow never ran
        (*SUPERSEDED, automerge.MERGED),
    ],
)
def test_the_light_rule_judges_the_attempt_before_the_merge_call(
    store_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
    workflows: list[dict[str, Any]],
    check_runs: list[dict[str, Any]],
    outcome: str,
) -> None:
    """`github.merge`'s light-check rule (`checks_rule.refusal`) right before the call: a light check whose newest run
    failed, or a required one without a run, refuses the attempt; a cancelled run that a newer green run replaced does
    not."""
    monkeypatch.setattr(checks_rule, "refusal", REAL_LIGHT)
    merger = Merger()
    merger.client.routes.update(light_routes(workflows, check_runs))
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == outcome
        if outcome == automerge.REFUSED:
            assert (await rows(env))[0][2:4] == ("refused", "rights_denied")
            assert merger.puts() == []
        else:
            assert merger.puts() == [{"sha": HEAD, "merge_method": "merge"}]

    with_env(store_dsn, body)


@pytest.mark.parametrize("text", [{"title": "Feature", "body": "EN:\nThe feature."}, PROSE_TEXT])
def test_a_pull_request_text_that_breaks_the_rule_refuses_the_attempt(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, text: dict[str, str]
) -> None:
    """A text edited on GitHub after the facts were read: `github.merge`'s own text check refuses the attempt before
    the merge call (`merge.text_refusal`), also for #1184's prose sections."""
    merger = Merger()
    merger.client.routes.update(RULES)
    merger.client.routes[("ITEMS", f"/repos/{REPO}/pulls/5/reviews")] = []
    merger.client.routes[("ITEMS", f"/repos/{REPO}/pulls/5/files")] = [{"filename": "src/app.py", "status": "modified"}]
    merger.client.routes[("GET", f"/repos/{REPO}/pulls/5")] = pull_data(**text)
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == automerge.REFUSED
        assert (await rows(env))[0][2:4] == ("refused", "rights_denied")
        assert merger.puts() == []

    with_env(store_dsn, body)


# --- the classes (ADR-695, addendum of 2026-12-14) -----------------------------------------------------------------

CLASSES_FILE: dict[str, Any] = {
    "schema": "auto-merge/v1",
    "classes": {
        "markdown": {"paths": ["**/*.md"], "except": ["CHANGELOG.md"]},
        "tests": {
            "paths": ["**/*.spec.ts", "**/__tests__/**", "test/**", "**/__snapshots__/**"],
            "except": ["**/jest.config.*"],
        },
    },
}
CLASSES = automerge.parse_classes(json.dumps(CLASSES_FILE))
BY_CLASS = replace(ORDER, by_class=True)
CLASSES_ROUTE = ("GET", f"/repos/{REPO}/contents/.github/auto-merge.json")


def file(name: str, previous: str | None = None, status_: str = "modified") -> dict[str, Any]:
    """An entry of GitHub's file list of a pull request (a rename names its old path)."""
    found: dict[str, Any] = {"filename": name, "status": status_}
    if previous is not None:
        found["previous_filename"] = previous
    return found


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["README.md", "docs/guide.md"], "markdown"),
        (["docs/guide.md", "docs/old.md"], "markdown"),  # a deletion is a change of its path
        (["src/a.spec.ts", "src/x/__tests__/b.ts", "test/fixtures/user.json"], "tests"),
        (["src/x/__tests__/__snapshots__/b.ts.snap"], "tests"),
        (["test/README.md"], "markdown"),  # a head both classes take is Markdown-only
        (["test/README.md", "test/a.spec.ts"], "tests"),
        # a mixed pull request
        (["README.md", "src/app.ts"], "none"),
        (["src/a.spec.ts", "src/app.ts"], "none"),
        (["README.md", "src/a.spec.ts"], "none"),
        # a .md file and a workflow file
        (["README.md", ".github/workflows/ci.yml"], "none"),
        # a rename from a test to a source file: both paths count
        (["src/app.ts", "src/__tests__/app.ts"], "none"),
        # an exception of the class, a .md the markdown pattern does not take, a test's configuration
        (["CHANGELOG.md"], "none"),
        (["test/jest.config.js"], "none"),
        (["README.MD"], "none"),
        # no path at all, or a list that may be cut or does not read
        ([], "none"),
        (None, "none"),
    ],
)
def test_the_class_of_a_head_needs_every_path_in_one_class(paths: list[str] | None, expected: str) -> None:
    assert automerge.change_class(paths, CLASSES) == expected


def test_a_class_the_file_does_not_name_takes_nothing() -> None:
    only_tests = automerge.parse_classes(
        json.dumps({"schema": "auto-merge/v1", "classes": {"tests": {"paths": ["**"]}}})
    )
    assert automerge.change_class(["README.md"], only_tests) == "tests"  # the repository's own patterns decide
    assert automerge.change_class(["README.md"], {}) == "none"
    markdown_only = automerge.parse_classes(
        json.dumps({"schema": "auto-merge/v1", "classes": {"markdown": {"paths": ["**"]}}})
    )
    assert automerge.change_class(["README.md"], markdown_only) == "markdown"
    assert automerge.change_class(["src/a.spec.ts"], markdown_only) == "none"  # markdown takes only .md files


@pytest.mark.parametrize(
    "data",
    [
        [],
        {},
        {"schema": "auto-merge/v2", "classes": {}},
        {"schema": "auto-merge/v1", "classes": {"docs": {"paths": ["**/*.md"]}}},
        {"schema": "auto-merge/v1", "classes": {"tests": {"paths": []}}},
        {"schema": "auto-merge/v1", "classes": {"tests": {}}},
        {"schema": "auto-merge/v1", "classes": {"tests": {"paths": ["a", "a"]}}},
        {"schema": "auto-merge/v1", "classes": {"tests": {"paths": [""]}}},
        {"schema": "auto-merge/v1", "classes": {"tests": {"paths": ["a\n"]}}},
        {"schema": "auto-merge/v1", "classes": {"tests": {"paths": ["x"] * 65}}},
        {"schema": "auto-merge/v1", "classes": {"tests": {"paths": ["a"], "only": ["b"]}}},
        {"schema": "auto-merge/v1", "classes": {"tests": {"paths": ["a"], "except": "b"}}},
        {"schema": "auto-merge/v1", "classes": [], "extra": True},
        {"schema": "auto-merge/v1", "classes": {"tests": ["a"]}},
        # ADR-1276: the declared classes with their own keys only
        {"schema": "auto-merge/v1", "classes": {"feature_off": {"paths": ["src/**"]}}},
        {"schema": "auto-merge/v1", "classes": {"feature_off": {"paths": ["a"], "flags": {"file": "f.json"}}}},
        {"schema": "auto-merge/v1", "classes": {"feature_off": {"paths": ["a"], "flags": "f.json"}}},
        {
            "schema": "auto-merge/v1",
            "classes": {"feature_off": {"paths": ["a"], "flags": {"file": "*.json", "environment": "prd"}}},
        },
        {
            "schema": "auto-merge/v1",
            "classes": {"feature_off": {"paths": ["a"], "flags": {"file": "f.json", "environment": "PRD"}}},
        },
        {
            "schema": "auto-merge/v1",
            "classes": {"feature_off": {"paths": ["a"], "flags": {"file": "f.json", "environment": "prd", "x": 1}}},
        },
        {"schema": "auto-merge/v1", "classes": {"bugfix": {"paths": ["a"], "regression_test": "yes"}}},
        {"schema": "auto-merge/v1", "classes": {"bugfix": {"paths": ["a"], "flags": {}}}},
        {"schema": "auto-merge/v1", "classes": {"tests": {"paths": ["a"], "regression_test": True}}},
    ],
)
def test_a_classes_file_out_of_form_has_no_class(data: Any) -> None:
    with pytest.raises(ValueError, match=r"\w"):
        automerge.parse_classes(json.dumps(data))
    client: Any = FakeClient({CLASSES_ROUTE: contents(data)})
    assert asyncio.run(automerge.classes_of(client, REPO, "develop")) == {}


@pytest.mark.parametrize("answer", [GitHubError("server_error", status=500), {"content": 5}, {"content": "!!"}, []])
def test_a_classes_file_that_does_not_read_has_no_class(answer: Any) -> None:
    answering: Any = FakeClient({CLASSES_ROUTE: answer})
    missing_file: Any = FakeClient()
    assert asyncio.run(automerge.classes_of(answering, REPO, "develop")) == {}
    assert asyncio.run(automerge.classes_of(missing_file, REPO, "develop")) == {}  # no file


def test_this_repositorys_own_classes_file_is_in_form() -> None:
    """The trusted `.github/auto-merge.json` of this repository: both classes, and its gate stays out of them."""
    root = Path(__file__).resolve().parents[4]
    own = automerge.parse_classes((root / ".github/auto-merge.json").read_text(encoding="utf-8"))
    assert set(own) == {"markdown", "tests", "feature_off", "bugfix"}
    # ADR-1276: the declared classes take no migration, and a bug fix no feature switch; the switches are the hub's
    assert own["feature_off"].flags == automerge.Flags("src/agent_hub/features.json", "prd")
    assert (own["bugfix"].regression_test, own["bugfix"].flags) == (True, None)
    for path in (
        "src/agent_hub/db/migrations/20261215105049_auto_merge_class_reason.sql",
        "src/agent_runner/store/migrations/x.sql",
        ".github/workflows/ci.yml",
        "deploy/hub/compose.yaml",
        "pyproject.toml",
        "web/package.json",
        "src/agent_guest/x.py",
    ):
        assert not own["feature_off"].takes(path), path
        assert not own["bugfix"].takes(path), path
    assert own["feature_off"].takes("src/agent_hub/features.json")
    assert not own["bugfix"].takes("src/agent_hub/features.json")
    assert not own["bugfix"].takes("contracts/api/objects.json")
    for path in ("src/agent_hub/tasks/store.py", "web/src/ui/x.tsx", "tests/platform/hub/x/test_y.py"):
        assert own["feature_off"].takes(path), path
        assert own["bugfix"].takes(path), path
    # Markdown only in the listed descriptive folders: any other document - a new one too - stays with a person
    described = ["docs/platform/acceptance/M0.md", "docs/platform/measurements/M0.md"]
    assert automerge.change_class(described, own) == "markdown"
    for path in (
        "docs/platform/runbooks/auto-merge.md",
        "docs/platform/key-model.md",
        "docs/platform/CUTOVER.md",
        "docs/platform/security/threats.md",
        "docs/platform/new-document.md",
        "web/README.md",
    ):
        assert automerge.change_class([path], own) == "none", path
    both = ["tests/platform/hub/tasks/test_prompts.py", "web/tests/a.test.ts", "tests/platform/runner/x/y.json"]
    assert automerge.change_class(both, own) == "tests"
    gate = (
        "CONTRIBUTING.md",
        "README.md",
        "DESIGN.md",
        "PROTOCOL.md",
        "docs/platform/KONZEPT.md",
        "docs/platform/adr/695-auto-merge-per-task-and-pull-request.md",
        "docs/platform/decisions/KOR-72.md",
        "docs/platform/spec/02-data-model.md",
        "docs/a38.md",
        "docs/a38-job-adapters.md",
        "docs/conflict-mandate.md",
        "docs/device-protocol.md",
        "examples/a38-review-comments.md",
        "contracts/changes/ADR-901.md",
        "src/agent_platform/guide.md",
        "images/harness/RULES.md",
        "tests/platform/pytest.ini",
        "tests/platform/hub/conftest.py",
        "tests/platform/hub/test_schema.py",
        "tests/platform/contracts/test_ctr02.py",
        "tests/test_a38_guard.py",
        "tests/test_prd_publish.py",
        "tests/platform/hub/automerge/test_decision.py",
        "tests/platform/runner/github/test_automerge.py",
        "tests/platform/runner/github/test_label_ci.py",
        "tests/platform/runner/ci/test_controller.py",
        "web/tests/scripts/list-markup.test.ts",
        "tests/platform/migrations/test_released.py",
        "web/tests/core/crypto/imports.test.ts",
        "web/tests/ui/setup.ts",
        "tests/platform/runner/crypto/copy_tool.py",
        "tests/platform/runner_decisions/allowed.json",
        "tests/platform/fixed_limits.json",
        "tests/platform/shard_seconds.json",
        "tests/platform/test_fixed_limits.py",
        "tests/platform/test_runner_decisions.py",
        "docs/platform/runner-logic-inventory.md",
    )
    for path in gate:
        assert automerge.change_class([path], own) == "none", path
    assert automerge.change_class(["src/agent_hub/automerge/store.py", "tests/platform/x.py"], own) == "none"


def test_the_classes_are_read_on_the_default_branchs_tip() -> None:
    client: Any = FakeClient({CLASSES_ROUTE: contents(CLASSES_FILE)})
    assert asyncio.run(automerge.classes_of(client, REPO, "main")) == CLASSES
    assert client.calls == [("GET", f"/repos/{REPO}/contents/.github/auto-merge.json", {"ref": "main"})]


def test_an_order_of_the_classes_is_read_and_only_true_is_its_form() -> None:
    assert automerge.order_of(order_json(by_class=True)) == BY_CLASS
    for value in (False, None, 1, "true"):
        assert automerge.order_of(order_json(by_class=value)) is None, value


def class_routes(files: list[dict[str, Any]], classes: Any = CLASSES_FILE) -> dict[tuple[str, str], Any]:
    found = routes(pull=pull_data(changed_files=len(files)), files=files)
    if classes is not None:
        found[CLASSES_ROUTE] = contents(classes)
    return found


@pytest.mark.parametrize("change", ["markdown", "tests"])
def test_a_head_in_a_class_carries_its_class_with_every_fact(change: str) -> None:
    files = [file("docs/guide.md"), file("README.md")] if change == "markdown" else [file("test/a.spec.ts")]
    client = FakeClient(class_routes(files))
    found = facts_read(client, BY_CLASS)
    facts = dict(found.facts)
    head_key, facts_key = facts.pop("head_key"), facts.pop("facts_key")
    assert facts == {**PASSING, "change_class": change}
    assert facts_key == prnotice.facts_key(KEYS.facts, facts=facts, head_sha=HEAD, tag=TAG)
    assert head_key == prnotice.head_key(KEYS.head, head_sha=HEAD, tag=TAG)
    # the class file of the default branch's tip, and the file list read once for the class and the protected paths
    assert ("GET", f"/repos/{REPO}/contents/.github/auto-merge.json", {"ref": "main"}) in client.calls
    assert client.paths("ITEMS").count(f"/repos/{REPO}/pulls/5/files") == 1
    # the same head of a link the mode wants: no class is read or reported
    plain = FakeClient(class_routes(files))
    assert "change_class" not in facts_read(plain).facts
    assert CLASSES_ROUTE[1] not in plain.paths("GET")


def test_a_class_lifts_no_protected_path() -> None:
    """A `.md` file under a protected path is Markdown-only and still protected: the hub holds it (`protected_path`)."""
    order = replace(BY_CLASS, protected_paths=("docs/platform/adr/695-*.md",))
    found = facts_read(FakeClient(class_routes([file("docs/platform/adr/695-x.md")])), order).facts
    assert (found["change_class"], found["protected"]) == ("markdown", True)


@pytest.mark.parametrize(
    ("files", "classes", "reason"),
    [
        ([file("README.md"), file(".github/workflows/ci.yml")], CLASSES_FILE, "undeclared"),  # a .md and a workflow
        ([file("src/app.ts", previous="src/__tests__/app.ts", status_="renamed")], CLASSES_FILE, "undeclared"),
        ([file("README.md")], None, "no_classes"),  # no classes file: no class
        ([file("README.md")], {"schema": "auto-merge/v1", "classes": {"docs": {"paths": ["**"]}}}, "no_classes"),
        ([], CLASSES_FILE, "unread"),  # an empty list
    ],
)
def test_a_head_in_no_class_reads_nothing_else(files: list[dict[str, Any]], classes: Any, reason: str) -> None:
    client = FakeClient(class_routes(files, classes))
    found = facts_read(client, BY_CLASS)
    facts = {name: value for name, value in found.facts.items() if name not in ("head_key", "facts_key")}
    assert found.facts["head_key"] == prnotice.head_key(KEYS.head, head_sha=HEAD, tag=TAG)
    assert found.facts["facts_key"] == prnotice.facts_key(KEYS.facts, facts=facts, head_sha=HEAD, tag=TAG)
    assert now_between(facts.pop("head_at"), datetime(2026, 1, 1, tzinfo=UTC))
    expected = {**automerge.UNCLASSED, "named_checks": "none", "change_class": "none", "class_reason": reason}
    assert facts == expected
    # neither the trusted guard file nor any check, review or guard reader: only the class
    read = client.paths("GET") + client.paths("ITEMS")
    assert f"/repos/{REPO}/contents/.github/pr-guard.json" not in read
    assert not any("/check-runs" in path or "/reviews" in path or "/status" in path for path in read)
    assert client.paths("PUT") == []
    if classes is None:  # without a file the list of changed paths is not read either
        assert f"/repos/{REPO}/pulls/5/files" not in read
    else:
        assert client.paths("ITEMS").count(f"/repos/{REPO}/pulls/5/files") <= 1


def test_named_checks_of_a_head_in_no_class_fail() -> None:
    order = replace(BY_CLASS, checks=("lint",))  # ADR-1276: a head in no class is not read beyond its class
    found = facts_read(FakeClient(class_routes([file("src/app.ts")])), order).facts
    assert (found["change_class"], found["named_checks"]) == ("none", "failure")


def test_a_merge_without_a_class_in_its_facts_posts_no_comment(monkeypatch: pytest.MonkeyPatch) -> None:
    merger = Merger()
    merger.install(monkeypatch)
    env: Any = SimpleNamespace(log=lambda _line: None)
    for facts in (read_as().facts, {**read_as().facts, "change_class": "none"}):
        found = automerge.Read(facts, HEAD, "develop")
        assert asyncio.run(automerge.report_merge(env, TARGET, BY_CLASS, found)) is False
    assert merger.opened == []


def test_a_head_of_a_class_that_moved_while_the_facts_were_read_is_no_facts() -> None:
    """The head changed after the reviews: a head read anew is classed anew, and one that moves during the read is no
    facts at all."""
    client = FakeClient(class_routes([file("README.md")]))
    moved = pull_data(head={"sha": OTHER, "ref": "feature-x", "repo": {"full_name": REPO}}, changed_files=1)
    client.routes[("GET", f"/repos/{REPO}/pulls/5")] = [ANSWERS, [pull_data(changed_files=1), moved]]
    with pytest.raises(automerge.Moved):
        facts_read(client, BY_CLASS)
    # the new head adds a source file: no class, nothing else is read
    client = FakeClient(class_routes([file("README.md"), file("src/app.ts")]))
    client.routes[("GET", f"/repos/{REPO}/pulls/5")] = moved
    found = facts_read(client, BY_CLASS)
    assert (found.head_sha, found.facts["change_class"]) == (OTHER, "none")


COMMENTING = ("github.comment", ())


def test_a_merge_of_the_classes_reports_itself_on_the_pull_request(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    merger = Merger()
    merger.client.routes[("POST", f"/repos/{REPO}/issues/5/comments")] = {"id": 1}
    merger.install(monkeypatch)
    read = read_as()
    classed = automerge.Read({**read.facts, "change_class": "tests"}, HEAD, "develop")

    async def reader() -> automerge.Read:
        return classed

    async def body(env: Any) -> None:
        outcome = await automerge.carry_out(env, TARGET, BY_CLASS, ATTEMPT, read=reader)
        assert outcome == automerge.MERGED
        assert merger.opened == [READING, MERGING, COMMENTING]
        [(method, path, sent)] = [call for call in merger.client.calls if call[0] == "POST"]
        assert (method, path) == ("POST", f"/repos/{REPO}/issues/5/comments")
        assert sent == {"body": automerge.merge_comment("tests", HEAD)}
        assert "tests-only" in sent["body"]
        assert HEAD in sent["body"]
        assert automerge.merge_comment("markdown", HEAD).startswith("Merged automatically as a Markdown-only")

    with_env(store_dsn, body)


def test_a_merge_the_mode_wanted_posts_no_comment(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    merger = Merger()
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == automerge.MERGED
        assert merger.opened == [READING, MERGING]
        assert [call for call in merger.client.calls if call[0] == "POST"] == []

    with_env(store_dsn, body)


def test_a_comment_that_fails_leaves_the_merge_as_it_is(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    merger = Merger()
    merger.client.routes[("POST", f"/repos/{REPO}/issues/5/comments")] = GitHubError("server_error", status=500)
    merger.install(monkeypatch)
    classed = automerge.Read({**read_as().facts, "change_class": "markdown"}, HEAD, "develop")

    async def reader() -> automerge.Read:
        return classed

    async def body(env: Any) -> None:
        assert await automerge.carry_out(env, TARGET, BY_CLASS, ATTEMPT, read=reader) == automerge.MERGED
        assert await rows(env) == [(ATTEMPT_ID, TASK, "merged", None, True, False)]
        assert any("comment_failed" in line for line in env.lines)

    with_env(store_dsn, body)


# --- only changes that alter nothing in production (ADR-1276) -------------------------------------------------------

DECLARED_FILE: dict[str, Any] = {
    "schema": "auto-merge/v1",
    "classes": {
        **CLASSES_FILE["classes"],
        "feature_off": {
            "paths": ["src/**", "test/**", "features.json"],
            "except": ["**/migrations/**"],
            "flags": {"file": "features.json", "environment": "prd"},
        },
        "bugfix": {
            "paths": ["src/**", "test/**"],
            "except": ["**/migrations/**", "features.json"],
            "regression_test": True,
        },
    },
}
DECLARED = automerge.parse_classes(json.dumps(DECLARED_FILE))
FEATURES_ROUTE = ("GET", f"/repos/{REPO}/contents/features.json")


def features(**switches: bool) -> dict[str, Any]:
    """A `features/v1` file with each switch's `prd` value (`dev` is always on)."""
    entries = {name: {"environments": {"dev": True, "prd": value}} for name, value in switches.items()}
    return {"schema": "features/v1", "features": entries}


def patched(name: str, *added: str) -> dict[str, Any]:
    """A changed file whose patch adds the lines `added`."""
    return {
        "filename": name,
        "status": "modified",
        "patch": "@@ -1 +1,3 @@\n context\n" + "\n".join(f"+{x}" for x in added),
    }


def declared_routes(
    files: list[dict[str, Any]], body: str, *, head: Any = None, base: Any = None
) -> dict[tuple[str, str], Any]:
    """The answers of a pull request with `body` whose class the text declares; the switches file at the head, then at
    the base (`features.json`, read in that order)."""
    found = routes(pull=pull_data(changed_files=len(files), body=body), files=files)
    found[CLASSES_ROUTE] = contents(DECLARED_FILE)
    if head is not None:
        found[FEATURES_ROUTE] = [ANSWERS, [head, base]]
    return found


def confirmed(monkeypatch: pytest.MonkeyPatch, change: str | None) -> None:
    """The counted Review 1 and Review 2 comments confirm `change` (None: they do not agree on a class)."""
    guarded = replace(GUARDED, confirmed=change)
    monkeypatch.setattr(automerge, "guard_sync", lambda api, repo, number, head, config: guarded)


BUGFIX_TEXT = "EN:\nFix the thing.\n\n## Production impact\n\n- Auto-merge class: bugfix\n"
FEATURE_TEXT = (
    "EN:\nNew thing.\n\n## Production impact\n\n- **Auto-merge class:** `feature_off`\n- Feature flag: new_thing\n"
)
FEATURE_FILES = [
    patched("src/thing.py", "if enabled('new_thing'):", "    run()"),
    patched("features.json", '"new_thing"'),
]


@pytest.mark.parametrize(
    ("text", "label", "expected"),
    [
        ("Auto-merge class: bugfix", "auto-merge class", ["bugfix"]),
        ("- Auto-merge class: bugfix", "auto-merge class", ["bugfix"]),
        ("* **Auto-merge class:** `feature_off`", "auto-merge class", ["feature_off"]),
        ("_Auto-merge class_: bugfix", "auto-merge class", ["bugfix"]),
        ("+ AUTO-MERGE CLASS : tests ", "auto-merge class", ["tests"]),
        ("Feature flag: work_management", "feature flag", ["work_management"]),
        ("Feature flag: _work_management_", "feature flag", ["work_management"]),
        ("Auto-merge class: bugfix\nAuto-merge class: tests", "auto-merge class", ["bugfix", "tests"]),
        ("The Auto-merge class: bugfix line", "auto-merge class", []),
        ("Auto-merge class:", "auto-merge class", []),
        ("Running processes: none", "auto-merge class", []),
    ],
)
def test_a_labelled_line_is_read_in_its_markdown_forms(text: str, label: str, expected: list[str]) -> None:
    assert automerge.labelled(text, label) == expected


def test_a_text_that_is_no_text_has_no_labelled_line() -> None:
    for text in (None, 5, ["Auto-merge class: bugfix"]):
        assert automerge.labelled(text, "auto-merge class") == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("- Auto-merge class: bugfix", ("bugfix", None)),
        ("- Auto-merge class: feature_off\n- Auto-merge class: feature_off", ("feature_off", None)),
        ("no line", (None, "undeclared")),
        (None, (None, "undeclared")),
        ("- Auto-merge class: refactoring", (None, "declaration_invalid")),
        ("- Auto-merge class: bugfix\n- Auto-merge class: feature_off", (None, "declaration_invalid")),
        ("- Auto-merge class: Bugfix", (None, "declaration_invalid")),
    ],
)
def test_the_text_declares_exactly_one_class(body: Any, expected: tuple[str | None, str | None]) -> None:
    assert automerge.declaration(body) == expected


def test_the_switches_the_text_names() -> None:
    assert automerge.declared_flags("Feature flag: a\nFeature flag: b_2\nFeature flag: a") == ("a", "b_2")
    assert automerge.declared_flags("no switch") is None
    assert automerge.declared_flags("Feature flag: Bad-Name") is None
    assert automerge.declared_flags("\n".join(f"Feature flag: f{n}" for n in range(9))) is None
    assert automerge.declared_flags("\n".join(f"Feature flag: f{n}" for n in range(8))) is not None


def comment(body: str) -> dict[str, Any]:
    return {"body": body, "user": {"id": AUTHOR_ID}}


def test_both_counted_reviews_confirm_one_class() -> None:
    yes = comment("EN:\n...\n<details>\nAuto-merge class: bugfix\n</details>")
    assert automerge.confirmation((yes, yes)) == "bugfix"
    other = comment("Auto-merge class: feature_off")
    for pair in ((yes, other), (yes, None), (None, None), (yes, comment("no line")), (yes, {"body": 5})):
        assert automerge.confirmation(pair) is None, pair
    twice = comment("Auto-merge class: bugfix\nAuto-merge class: feature_off")
    assert automerge.confirmation((twice, twice)) is None


def test_the_switches_of_a_features_file() -> None:
    text = json.dumps(features(a=False, b=True))
    assert automerge.switches(text, "prd") == {"a": False, "b": True}
    for wrong in (
        {"schema": "features/v2", "features": {}},
        {"schema": "features/v1", "features": []},
        {"schema": "features/v1", "features": {"a": {"environments": {"dev": True}}}},
        {"schema": "features/v1", "features": {"a": {"environments": {"prd": "false"}}}},
        {"schema": "features/v1", "features": {"a": "on"}},
        [],
    ):
        with pytest.raises(ValueError, match=r"\w"):
            automerge.switches(json.dumps(wrong), "prd")


@pytest.mark.parametrize(
    ("names", "head", "base", "expected"),
    [
        (("new",), {"new": False, "old": True}, {"old": True}, None),  # a new switch, off
        (("new",), {"new": False}, {"new": False}, None),  # an existing switch that stays off
        (("new",), {"old": True}, {"old": True}, "flag_missing"),
        (("new",), {"new": True}, {}, "flag_on"),
        (("new",), {"new": False}, {"new": True}, "flag_on"),  # switching an existing feature off changes production
        (("new",), {"new": False, "old": True}, {"old": False}, "features_changed"),  # another one goes on
        (("new",), {"new": False, "fresh": True}, {}, "features_changed"),
        (("new",), {"new": False}, {"old": True}, "features_changed"),  # one that was on is removed
        (("a", "b"), {"a": False, "b": True}, {}, "flag_on"),
    ],
)
def test_the_switches_keep_the_change_out_of_production(
    names: tuple[str, ...], head: dict[str, bool], base: dict[str, bool], expected: str | None
) -> None:
    assert automerge.switch_reason(names, head, base) == expected


def test_the_change_reads_each_switch_it_names() -> None:
    def skip(path: str) -> bool:
        return path == "features.json" or path.startswith("test/")

    code = patched("src/a.py", "if enabled('new_thing'):")
    assert automerge.used(("new_thing",), [code], skip) is True
    assert automerge.used(("new_thing", "other"), [code], skip) is False
    # only added lines of files outside the switch file and the tests count; a removed line or the header is none
    assert automerge.used(("new_thing",), [patched("features.json", '"new_thing"')], skip) is False
    assert automerge.used(("new_thing",), [patched("test/a.spec.ts", "new_thing")], skip) is False
    removed = {"filename": "src/a.py", "patch": "@@ -1 +1 @@\n-new_thing\n+++ new_thing"}
    assert automerge.used(("new_thing",), [removed], skip) is False
    assert automerge.used(("new_thing",), [patched("src/a.py", "new_thing_v2 = 1")], skip) is False  # a word
    assert automerge.used(("new_thing",), [{"filename": "src/a.py"}], skip) is False  # no patch shown


def test_a_confirmed_bug_fix_with_its_regression_test_is_in_its_class(monkeypatch: pytest.MonkeyPatch) -> None:
    confirmed(monkeypatch, "bugfix")
    files = [file("src/fix.py"), file("test/fix.spec.ts")]
    found = facts_read(FakeClient(declared_routes(files, BUGFIX_TEXT)), BY_CLASS)
    facts = {name: value for name, value in found.facts.items() if name not in ("head_key", "facts_key")}
    assert facts == {**PASSING, "change_class": "bugfix"}
    assert found.facts["facts_key"] == prnotice.facts_key(KEYS.facts, facts=facts, head_sha=HEAD, tag=TAG)


def test_a_declared_class_the_reviews_do_not_confirm_is_unconfirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every other fact is read, so the hub shows the reviews first (ADR-1276 section 4)."""
    for change in (None, "feature_off"):
        confirmed(monkeypatch, change)
        files = [file("src/fix.py"), file("test/fix.spec.ts")]
        found = facts_read(FakeClient(declared_routes(files, BUGFIX_TEXT)), BY_CLASS).facts
        facts = {name: value for name, value in found.items() if name not in ("head_key", "facts_key")}
        assert facts == {**PASSING, "change_class": "none", "class_reason": "unconfirmed"}, change


@pytest.mark.parametrize(
    ("files", "body", "reason"),
    [
        ([file("src/fix.py")], BUGFIX_TEXT, "no_regression_test"),
        ([file("src/fix.py"), file("test/a.spec.ts"), file("src/migrations/0002_x.sql")], BUGFIX_TEXT, "paths"),
        ([file("src/fix.py"), file("test/a.spec.ts"), file("features.json")], BUGFIX_TEXT, "paths"),
        ([file("src/fix.py"), file("deploy/x.yml")], BUGFIX_TEXT, "paths"),
        ([file("src/fix.py")], "- Auto-merge class: tests", "paths"),  # a path class its paths do not fit
        ([file("src/fix.py")], "- Auto-merge class: refactoring", "declaration_invalid"),
        ([file("src/fix.py")], "EN:\nNo class.", "undeclared"),
    ],
)
def test_a_declared_class_its_paths_or_its_test_do_not_hold_is_no_class(
    monkeypatch: pytest.MonkeyPatch, files: list[dict[str, Any]], body: str, reason: str
) -> None:
    confirmed(monkeypatch, "bugfix")  # the reviews cannot lift a fact of the machine
    client = FakeClient(declared_routes(files, body))
    found = facts_read(client, BY_CLASS).facts
    assert (found["change_class"], found["class_reason"], found["open"]) == ("none", reason, False)
    assert f"/repos/{REPO}/contents/.github/pr-guard.json" not in client.paths("GET")  # nothing else is read


def test_a_bug_fix_of_a_repository_that_asks_no_regression_test() -> None:
    lenient = automerge.parse_classes(
        json.dumps({"schema": "auto-merge/v1", "classes": {"bugfix": {"paths": ["src/**"]}}})
    )
    pull = pull_data(body=BUGFIX_TEXT)
    found = asyncio.run(
        automerge.classify(
            FakeClient(), REPO, 5, pull, classes=lenient, paths=["src/fix.py"], head=HEAD, base_ref="develop"
        )
    )
    assert found == ("bugfix", None)
    missing = asyncio.run(
        automerge.classify(FakeClient(), REPO, 5, pull, classes={}, paths=["src/fix.py"], head=HEAD, base_ref="develop")
    )
    assert missing == ("none", "no_classes")
    only_tests = automerge.parse_classes(json.dumps(CLASSES_FILE))
    undeclared_class = asyncio.run(
        automerge.classify(
            FakeClient(), REPO, 5, pull, classes=only_tests, paths=["src/fix.py"], head=HEAD, base_ref="develop"
        )
    )
    assert undeclared_class == ("none", "no_classes")  # the repository does not name the declared class


def test_a_confirmed_feature_behind_a_switch_that_is_off_is_in_its_class(monkeypatch: pytest.MonkeyPatch) -> None:
    confirmed(monkeypatch, "feature_off")
    head, base = contents(features(new_thing=False, old=True)), contents(features(old=True))
    client = FakeClient(declared_routes(FEATURE_FILES, FEATURE_TEXT, head=head, base=base))
    found = facts_read(client, BY_CLASS).facts
    assert (found["change_class"], found["open"], "class_reason" in found) == ("feature_off", True, False)
    # the switches at the head, then at the base
    reads = [call for call in client.calls if call[1] == FEATURES_ROUTE[1]]
    assert reads == [("GET", FEATURES_ROUTE[1], {"ref": HEAD}), ("GET", FEATURES_ROUTE[1], {"ref": "develop"})]


@pytest.mark.parametrize(
    ("files", "body", "head", "base", "reason"),
    [
        (FEATURE_FILES, FEATURE_TEXT, features(new_thing=True), features(), "flag_on"),
        (FEATURE_FILES, FEATURE_TEXT, features(other=False), features(), "flag_missing"),
        (FEATURE_FILES, FEATURE_TEXT, features(new_thing=False, old=True), features(old=False), "features_changed"),
        ([patched("src/thing.py", "run()")], FEATURE_TEXT, features(new_thing=False), features(), "flag_unused"),
        (FEATURE_FILES, "- Auto-merge class: feature_off", features(new_thing=False), features(), "flag_missing"),
        (FEATURE_FILES, FEATURE_TEXT, {"schema": "features/v2"}, features(), "unread"),
    ],
)
def test_a_feature_its_switches_do_not_keep_out_of_production_is_no_class(
    monkeypatch: pytest.MonkeyPatch, *, files: Any, body: str, head: Any, base: Any, reason: str
) -> None:
    confirmed(monkeypatch, "feature_off")
    client = FakeClient(declared_routes(files, body, head=contents(head), base=contents(base)))
    found = facts_read(client, BY_CLASS).facts
    assert (found["change_class"], found["class_reason"]) == ("none", reason)


def test_switches_that_do_not_read_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    confirmed(monkeypatch, "feature_off")
    for head, base in (
        (GitHubError("server_error", status=500), contents(features())),
        (contents(features(new_thing=False)), {"content": 5}),
        (contents(features(new_thing=False)), {"content": base64.b64encode(b"\xff").decode()}),
    ):
        client = FakeClient(declared_routes(FEATURE_FILES, FEATURE_TEXT, head=head, base=base))
        assert facts_read(client, BY_CLASS).facts["class_reason"] == "unread"
    # a switches file the base does not have yet: the switch is new, nothing was on
    new_file = FakeClient(declared_routes(FEATURE_FILES, FEATURE_TEXT, head=contents(features(new_thing=False))))
    new_file.routes[FEATURES_ROUTE] = [
        ANSWERS,
        [contents(features(new_thing=False)), GitHubError("not_found", status=404)],
    ]
    assert facts_read(new_file, BY_CLASS).facts["change_class"] == "feature_off"
    # a file list that does not read for the switches' use
    broken = FakeClient(
        declared_routes(
            FEATURE_FILES, FEATURE_TEXT, head=contents(features(new_thing=False)), base=contents(features())
        )
    )
    broken.routes[("ITEMS", f"/repos/{REPO}/pulls/5/files")] = [
        ANSWERS,
        [FEATURE_FILES, GitHubError("server_error", status=500)],
    ]
    assert facts_read(broken, BY_CLASS).facts["class_reason"] == "unread"


def test_every_class_names_itself_in_the_merge_comment() -> None:
    for change in automerge.CLASS_NAMES:
        text = automerge.merge_comment(change, HEAD)
        assert f"class `{change}`" in text
        assert HEAD in text
        assert "ADR-1276" in text
    assert "a bug-fix pull request" in automerge.merge_comment("bugfix", HEAD)
    assert "a feature behind a switch that is off in production (" in automerge.merge_comment("feature_off", HEAD)


def test_the_guards_readers_name_the_class_both_reviews_confirm() -> None:
    """`guard_sync` takes the confirmation from exactly the counted comments it selected (`confirmation`)."""
    assert automerge.Guarded("none", "clean").confirmed is None


# --- the owner's rule of 2026-12-14: the facts of a finished pull request, the method, the start and the notice -------

FINISHED = replace(ORDER, finished=True)
RULES_ROUTE = ("GET", f"/repos/{REPO}/rules/branches/develop")
REPO_ROUTE = ("GET", f"/repos/{REPO}")
SQUASH_ONLY = [{"type": "pull_request", "parameters": {"allowed_merge_methods": ["squash"]}}]
MERGE_ONLY = [{"type": "pull_request", "parameters": {"allowed_merge_methods": ["merge"]}}]
EVERY_SETTING = {"allow_merge_commit": True, "allow_squash_merge": True, "allow_rebase_merge": True}
HUB_SERIES = (migration_numbers.Series("hub", "src/agent_hub/db/migrations", True),)
A_MIGRATION = "src/agent_hub/db/migrations/20261214182732_auto_merge_finished.sql"


def finished_client(**changes: Any) -> FakeClient:
    """`requiring` of a head whose light workflows never ran, with the reads of the owner's rule: DFXswiss/agent's
    ruleset that allows only a squash."""
    client = requiring(**changes)
    client.routes[REPO_ROUTE] = {"default_branch": "main", **EVERY_SETTING}
    client.routes[RULES_ROUTE] = SQUASH_ONLY
    return client


def test_an_order_of_the_owners_rule_is_read_and_only_true_is_its_form() -> None:
    assert automerge.order_of(order_json(finished=True)) == FINISHED
    for value in (False, None, 1, "true"):
        assert automerge.order_of(order_json(finished=value)) is None, value


@pytest.mark.parametrize("method", ["merge", "squash"])
def test_an_attempt_names_the_method_the_hub_chose(method: str) -> None:
    raw = {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": key_of(2), "merge_method": method}
    assert automerge.attempt_of(raw) == automerge.Attempt(ATTEMPT_ID, key_of(1), key_of(2), method)


@pytest.mark.parametrize("method", [..., None, "rebase", "MERGE", 1])
def test_an_attempt_without_a_method_of_the_hub_is_out_of_form(method: Any) -> None:
    """ADR-820: the device chooses no method of its own; an attempt without one is never carried out."""
    raw: dict[str, Any] = {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": key_of(2)}
    if method is not ...:
        raw["merge_method"] = method
    assert automerge.attempt_of(raw) is None
    assert automerge.order_of(order_json(attempt=raw)) is None


def test_the_facts_of_a_finished_pull_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """The case of #1196 in DFXswiss/agent: a clean Review 1 on the head, the gate's check run absent where the guard is
    removed (`approval`), no migration file in the head, a valid text, a ruleset that allows only a squash and light
    workflows that never ran. Red on the old state: none of these facts was reported."""
    monkeypatch.setattr(
        automerge, "guard_sync", lambda api, repo, number, head, config: replace(GUARDED, review1="clean")
    )

    async def removed(client: Any, repo: str, head: str, base_ref: str) -> tuple[str, str]:
        return "missing", "approval"

    async def series(client: Any, repo: str, ref: str) -> Any:
        return HUB_SERIES

    monkeypatch.setattr(automerge, "guard_of", removed)
    monkeypatch.setattr(migration_numbers, "read_series", series)
    client = finished_client(workflows=[])
    facts = dict(facts_read(client, FINISHED).facts)
    assert (facts["guard"], facts["guard_source"], facts["review1"]) == ("missing", "approval", "clean")
    assert (facts["migration_files"], facts["wording"]) == (False, True)
    assert (facts["merge_methods"], facts["light_missing"], facts["checks"]) == (["squash"], True, "pending")
    assert (facts["red_checks"], facts["head_release"]) == (False, False)
    # the key of the facts covers the new ones: another method is other facts
    head_key, facts_key = facts.pop("head_key"), facts.pop("facts_key")
    assert facts_key == prnotice.facts_key(KEYS.facts, facts=facts, head_sha=HEAD, tag=TAG)
    other = {**facts, "merge_methods": ["merge", "squash"]}
    assert prnotice.facts_key(KEYS.facts, facts=other, head_sha=HEAD, tag=TAG) != facts_key
    assert head_key == prnotice.head_key(KEYS.head, head_sha=HEAD, tag=TAG)
    # an order of an older hub (without `finished`) reads and reports none of them
    plain = finished_client(workflows=[])
    found = facts_read(plain).facts
    news = {"head_release", "review1", "guard_source", "migration_files", "wording", "merge_methods", "light_missing"}
    assert not (news | {"red_checks"}) & set(found)
    assert RULES_ROUTE[1] not in plain.paths("GET")


def test_red_checks_leave_out_the_verdicts_on_a38(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 finding 5 at b3b8a13: the gate's check run `agent/approval` and the guard's status stay red while the
    light checks are missing, so `red_checks` leaves them out (`own_verdicts`); every other red check counts, and
    without the shipped policy the gate's run counts too (fail closed)."""
    guard = {"context": "A38 / report (develop)", "state": "failure"}
    verdicts = ([run("agent/approval", "failure")], [guard])
    assert automerge.own_verdicts("develop") == frozenset({"A38 / report (develop)", "agent/approval"})
    assert automerge.red_checks(verdicts, "develop") is False
    assert automerge.red_checks(([], []), "develop") is False
    running = run("lint", None, "in_progress")
    assert automerge.red_checks(([*verdicts[0], running], verdicts[1]), "develop") is False
    assert automerge.red_checks(([*verdicts[0], run("lint", "failure")], verdicts[1]), "develop") is True
    other = {"context": "agent/migrations", "state": "error"}
    assert automerge.red_checks((verdicts[0], [guard, other]), "develop") is True
    # the guard's status of another base is no verdict on this pull request
    assert automerge.red_checks(verdicts, "main") is True

    def invalid() -> Any:
        raise approval_policy.PolicyInvalid("out of form")

    monkeypatch.setattr(approval_policy, "load", invalid)
    assert automerge.own_verdicts("develop") == frozenset({"A38 / report (develop)"})
    assert automerge.red_checks(verdicts, "develop") is True


def test_the_finished_facts_report_red_checks_besides_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """The facts of a head whose light checks never ran in a repository whose guard is removed: the gate's check run
    `agent/approval` is red on the head, so `checks` is `failure`, but `red_checks` is false - the hub starts the light
    checks. A list that does not read is a red check."""
    monkeypatch.setattr(
        automerge, "guard_sync", lambda api, repo, number, head, config: replace(GUARDED, review1="clean")
    )
    client = finished_client(runs=[run("lint"), run("agent/approval", "failure")], workflows=[])
    facts = facts_read(client, FINISHED).facts
    assert (facts["checks"], facts["red_checks"], facts["light_missing"]) == ("failure", False, True)
    # another red check is one
    client = finished_client(runs=[run("lint", "failure"), run("agent/approval", "failure")], workflows=[])
    assert facts_read(client, FINISHED).facts["red_checks"] is True
    # check runs that do not read are a red check
    unread = finished_client(workflows=[])
    del unread.routes[("ITEMS", f"/repos/{REPO}/commits/{HEAD}/check-runs")]
    assert facts_read(unread, FINISHED).facts["red_checks"] is True


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        ([], ("pending", True)),
        ([wf(conclusion=None, status_word="in_progress")], ("pending", False)),
        ([wf()], ("success", False)),
        ([wf(conclusion="failure")], ("failure", False)),
    ],
)
def test_light_checks_that_never_ran_are_missing(runs: list[dict[str, Any]], expected: tuple[str, bool]) -> None:
    """`light_missing`: a workflow the lifecycle requires has no run at all on the head or the merge commit; a running
    or finished one is no missing check."""
    client: Any = FakeClient({("ITEMS", f"/repos/{REPO}/actions/runs?head_sha={HEAD}"): runs})
    config = {"lifecycle": {**LIFECYCLE, "conditional_workflows": [], "required_checks": {}}}

    async def body() -> tuple[str, bool]:
        return await automerge.lifecycle_of(
            client, REPO, 5, pull_data(), config, shas=(HEAD,), base_ref="develop", lists=([], [])
        )

    assert asyncio.run(body()) == expected


@pytest.mark.parametrize(("config", "expected"), [({}, ("success", False)), (REQUIRING, ("failure", False))])
def test_light_checks_are_not_missing_without_a_lifecycle_or_when_the_runs_do_not_read(
    config: dict[str, Any], expected: tuple[str, bool]
) -> None:
    client: Any = FakeClient()

    async def body() -> tuple[str, bool]:
        return await automerge.lifecycle_of(
            client, REPO, 5, pull_data(), config, shas=(HEAD,), base_ref="develop", lists=([], [])
        )

    assert asyncio.run(body()) == expected


@pytest.mark.parametrize(
    ("settings", "rules", "expected"),
    [
        (EVERY_SETTING, SQUASH_ONLY, ["squash"]),  # DFXswiss/agent: its ruleset allows only a squash
        (EVERY_SETTING, [], ["merge", "squash", "rebase"]),
        ({**EVERY_SETTING, "allow_merge_commit": False}, [], ["squash", "rebase"]),
        ({}, SQUASH_ONLY, ["squash"]),  # settings the account cannot see restrict nothing
        ({}, [], []),  # nothing names the methods: none (fail closed)
        ({}, [{"type": "pull_request", "parameters": {}}], []),
        ({}, [{"type": "deletion", "parameters": None}], []),
        (EVERY_SETTING, [*SQUASH_ONLY, *MERGE_ONLY], []),  # two rulesets that allow no common method
        (EVERY_SETTING, [{"type": "pull_request", "parameters": {"allowed_merge_methods": "squash"}}], []),
        (EVERY_SETTING, ["not a rule"], []),
        (EVERY_SETTING, {"rules": []}, []),
        ([], SQUASH_ONLY, []),
        (GitHubError("server_error", status=500), SQUASH_ONLY, []),
        (EVERY_SETTING, GitHubError("forbidden", status=403), []),
    ],
)
def test_the_merge_methods_github_allows_on_the_base(settings: Any, rules: Any, expected: list[str]) -> None:
    client: Any = FakeClient({REPO_ROUTE: settings, RULES_ROUTE: rules})
    assert asyncio.run(automerge.merge_methods(client, REPO, "develop")) == expected


@pytest.mark.parametrize(
    ("series", "paths", "expected"),
    [
        (HUB_SERIES, ["src/app.py"], False),
        (HUB_SERIES, [A_MIGRATION], True),
        (HUB_SERIES, ["src/app.py", A_MIGRATION], True),
        ((), [A_MIGRATION], False),  # the base declares no series
        (HUB_SERIES, None, True),  # a list that may be cut
        (migration_numbers.SeriesError("/series"), ["src/app.py"], True),
        (GitHubError("server_error", status=500), ["src/app.py"], True),
    ],
)
def test_a_head_that_changes_a_migration_file(
    monkeypatch: pytest.MonkeyPatch, series: Any, paths: list[str] | None, expected: bool
) -> None:
    async def read_series(client: Any, repo: str, ref: str) -> Any:
        if isinstance(series, BaseException):
            raise series
        return series

    monkeypatch.setattr(migration_numbers, "read_series", read_series)
    client: Any = FakeClient()
    assert asyncio.run(automerge.migration_files(client, REPO, "develop", paths)) is expected


@pytest.mark.parametrize(
    ("first", "expected"),
    [
        (None, "missing"),
        ({"body": "broken"}, "missing"),
        ({"body": "zero"}, "clean"),
        ({"body": "two"}, "defects"),
        ({"body": "zero-older"}, "missing"),
        ({"body": "zero-no-head"}, "missing"),
        ({"body": "false"}, "missing"),
    ],
)
def test_review_1_is_the_guards_first_run_judged_by_its_defects(
    monkeypatch: pytest.MonkeyPatch, first: Any, expected: str
) -> None:
    """Only a first run that names exactly the head is judged; its defects must be an integer."""
    parsed_blocks(monkeypatch)
    assert automerge.review1_of(first, HEAD) == expected


def test_the_guard_reader_reports_review_1(monkeypatch: pytest.MonkeyPatch) -> None:
    """`guard_sync` reports the first run it chose (`review1`), `missing` when the review's facts fail."""
    guard_world(monkeypatch)
    api: Any = StubApi()
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG).review1 == "clean"
    guard_world(monkeypatch, collect_comments=RuntimeError("boom"))
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG).review1 == "missing"
    guard_world(monkeypatch, hold=RuntimeError("boom"))
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG).review1 == "clean"  # a hold that does not read keeps the review


@pytest.mark.parametrize(
    ("removed", "answer", "expected"),
    [
        (False, {approval_policy.GUARD_CHECK.replace("{base}", "develop"): "success"}, ("success", "status")),
        (False, {}, ("missing", "status")),
        (False, GitHubError("server_error", status=500), ("failure", "status")),
        (True, "missing", ("missing", "approval")),
        (True, "failure", ("failure", "approval")),
        (True, GitHubError("server_error", status=500), ("failure", "approval")),
    ],
)
def test_the_guard_and_where_it_comes_from(
    monkeypatch: pytest.MonkeyPatch, removed: bool, answer: Any, expected: tuple[str, str]
) -> None:
    """`guard_of`: the gate's check run where the shipped policy removed the guard (`approval`), else the guard's
    status (`status`); a read that fails is `failure` of its source."""
    policy = replace(approval_policy.load(), a38_guard_removed=(REPO,) if removed else ())
    monkeypatch.setattr(approval_policy, "load", lambda: policy)

    async def found(*_args: Any) -> Any:
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(automerge, "approval_state", found)
    monkeypatch.setattr(approval_gate, "trusted_states", found)
    client: Any = FakeClient()
    assert asyncio.run(automerge.guard_of(client, REPO, HEAD, "develop")) == expected


def test_a_policy_that_does_not_load_is_a_failed_guard_status(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> Any:
        raise approval_policy.PolicyInvalid("x")

    monkeypatch.setattr(approval_policy, "load", broken)
    client: Any = FakeClient()
    assert asyncio.run(automerge.guard_of(client, REPO, HEAD, "develop")) == ("failure", "status")


def test_a_squash_the_hub_ordered_is_called_as_a_squash(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The merge call takes the hub's method: DFXswiss/agent's ruleset allows only a squash, and a merge commit was
    refused with 405 (#1181, #1196)."""
    merger = Merger()
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env, read_as(), replace(ATTEMPT, merge_method="squash")) == automerge.MERGED
        assert merger.puts() == [{"sha": HEAD, "merge_method": "squash"}]

    with_env(store_dsn, body)


# --- the start of the light checks ------------------------------------------------------------------------------------

DISPATCHES = f"/repos/{REPO}/actions/workflows/ci-after-review-1.yml/dispatches"
HEAD_KEY = prnotice.head_key(KEYS.head, head_sha=HEAD, tag=TAG)
START = {"head_key": HEAD_KEY, "workflow": "ci-after-review-1.yml"}


def dispatcher(monkeypatch: pytest.MonkeyPatch, answer: Any = None) -> Merger:
    merger = Merger()
    merger.client.routes[("POST", DISPATCHES)] = answer
    merger.install(monkeypatch)
    return merger


def test_the_ci_gate_is_started_for_the_ordered_head(monkeypatch: pytest.MonkeyPatch) -> None:
    """With the merge account, on the default branch, for the pull request: the gate checks Review 1 of the head and
    dispatches the light workflows for exactly that head (ADR-902)."""
    merger = dispatcher(monkeypatch)
    lines: list[str] = []
    env: Any = SimpleNamespace(log=lines.append)
    assert asyncio.run(automerge.dispatch(env, TARGET, ORDER, START)) is True
    assert merger.opened == [(automerge.DISPATCH_TYPE, ())]
    posts = [(path, body) for method, path, body in merger.client.calls if method == "POST"]
    assert posts == [(DISPATCHES, {"ref": "main", "inputs": {"pr": "5"}})]
    assert app.WANTED[automerge.DISPATCH_TYPE] == {**app.META, "actions": "write", "pull_requests": "read"}
    assert any("dispatched" in line for line in lines)


@pytest.mark.parametrize(
    ("order", "wanted"),
    [
        (replace(ORDER, identity_id=None), START),
        (ORDER, {**START, "head_key": "short"}),
        (ORDER, {**START, "workflow": "../evil.yml"}),
        (ORDER, {**START, "workflow": 5}),
        (ORDER, {"head_key": HEAD_KEY}),
        (ORDER, None),
    ],
)
def test_an_order_to_start_out_of_form_starts_nothing(monkeypatch: pytest.MonkeyPatch, order: Any, wanted: Any) -> None:
    merger = dispatcher(monkeypatch)
    env: Any = SimpleNamespace(log=lambda _line: None)
    assert asyncio.run(automerge.dispatch(env, TARGET, order, wanted)) is False
    assert merger.opened == []


def test_a_moved_head_or_a_failed_call_starts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    lines: list[str] = []
    env: Any = SimpleNamespace(log=lines.append)
    moved = {**START, "head_key": prnotice.head_key(KEYS.head, head_sha=OTHER, tag=TAG)}
    merger = dispatcher(monkeypatch)
    assert asyncio.run(automerge.dispatch(env, TARGET, ORDER, moved)) is False
    assert [call for call in merger.client.calls if call[0] == "POST"] == []
    assert any("dispatch_moved" in line for line in lines)
    refusing = dispatcher(monkeypatch, GitHubError("forbidden", status=403))  # e.g. no `actions: write`
    assert asyncio.run(automerge.dispatch(env, TARGET, ORDER, START)) is False
    assert [path for method, path, _body in refusing.client.calls if method == "POST"] == [DISPATCHES]
    assert any("dispatch_failed" in line and "GitHubError" in line for line in lines)


def test_a_repository_without_the_ci_gate_is_told_to_the_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 nit at b3b8a13: GitHub answers the start of a workflow the repository does not have with 404; that is
    told to the task (`NO_WORKFLOW`) instead of a log line nobody reads."""
    env: Any = SimpleNamespace(log=lambda _line: None)
    dispatcher(monkeypatch, GitHubError("not_found", status=404))
    told: list[dict[str, Any]] = []
    assert asyncio.run(automerge.dispatch(env, TARGET, ORDER, START, told)) is False
    expected = {"event": "no_workflow", "reason": None, "code": None, "head_key": HEAD_KEY}
    assert told == [{**expected, "workflow": "ci-after-review-1.yml"}]
    text = automerge.tell_text(told[0], REPO, 5, HEAD)
    assert text is not None
    assert "no workflow ci-after-review-1.yml" in text
    assert HEAD in text
    # a workflow name out of form is not written into the notice
    assert "of the CI gate" in str(automerge.tell_text({**told[0], "workflow": "../x"}, REPO, 5, HEAD))
    # without a list to tell into nothing is told
    assert asyncio.run(automerge.dispatch(env, TARGET, ORDER, START)) is False


def test_a_start_that_fails_otherwise_is_told_to_the_task_with_its_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 at 7d03ccb: the hub orders the start once per head, so a start that fails with anything but the 404 of
    the start itself - a merge account without `actions: write` (403), a pull request that does not read (its 404 is
    no missing workflow), an account that does not open - is told to the task (`NOT_DISPATCHED`) with its code."""
    env: Any = SimpleNamespace(log=lambda _line: None)
    dispatcher(monkeypatch, GitHubError("forbidden", status=403))
    told: list[dict[str, Any]] = []
    assert asyncio.run(automerge.dispatch(env, TARGET, ORDER, START, told)) is False
    expected = {"event": "dispatch_failed", "reason": None, "head_key": HEAD_KEY, "workflow": "ci-after-review-1.yml"}
    assert told == [{**expected, "code": "GitHub 403"}]
    text = automerge.tell_text(told[0], REPO, 5, HEAD)
    assert text is not None
    assert "failed (GitHub 403)" in text
    assert HEAD in text
    assert "Actions: write" in text
    unread = dispatcher(monkeypatch)
    unread.client.routes[("GET", f"/repos/{REPO}/pulls/5")] = GitHubError("unreachable")
    other: list[dict[str, Any]] = []
    assert asyncio.run(automerge.dispatch(env, TARGET, ORDER, START, other)) is False
    assert other == [{**expected, "code": "GitHub unreachable"}]
    missing = dispatcher(monkeypatch)
    missing.client.routes[("GET", f"/repos/{REPO}/pulls/5")] = GitHubError("not_found", status=404)
    gone: list[dict[str, Any]] = []
    assert asyncio.run(automerge.dispatch(env, TARGET, ORDER, START, gone)) is False
    assert gone == [{**expected, "code": "GitHub 404"}]  # the pull request's 404, not a missing workflow


def test_the_code_of_a_failed_call_names_no_message() -> None:
    assert automerge.failure_code(GitHubError("forbidden", status=403, message="repo x/y")) == "GitHub 403"
    assert automerge.failure_code(GitHubError("unreachable")) == "GitHub unreachable"
    assert automerge.failure_code(RuntimeError("path a/b")) == "RuntimeError"


# --- the Ready step ---------------------------------------------------------------------------------------------------

READY = {"head_key": HEAD_KEY}
NODE = "PR_kwDOAbc123"


def readier(monkeypatch: pytest.MonkeyPatch, answer: Any = None, **pull: Any) -> Merger:
    merger = Merger()
    merger.client.routes[("GET", f"/repos/{REPO}/pulls/5")] = pull_data(**{"draft": True, "node_id": NODE, **pull})
    merger.client.routes[("GRAPHQL", "")] = answer
    merger.install(monkeypatch)
    return merger


def mutations(merger: Merger) -> list[Any]:
    return [(query, variables) for method, query, variables in merger.client.calls if method == "GRAPHQL"]


def test_a_finished_draft_is_marked_ready_for_the_ordered_head(monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner decision of 2026-12-14 ("Ready"): with the merge account and a token that may change the draft state
    (`contents: write`, which GitHub needs for the mutation), only for the ordered head of a draft."""
    merger = readier(monkeypatch)
    lines: list[str] = []
    env: Any = SimpleNamespace(log=lines.append)
    assert asyncio.run(automerge.ready(env, TARGET, ORDER, READY)) is True
    assert merger.opened == [(automerge.READY_TYPE, ())]
    assert mutations(merger) == [(pull_update.TO_READY, {"id": NODE})]
    assert app.WANTED[automerge.READY_TYPE] == {**app.META, "pull_requests": "write", "contents": "write"}
    assert any("readied" in line for line in lines)


@pytest.mark.parametrize(
    ("order", "wanted"),
    [(replace(ORDER, identity_id=None), READY), (ORDER, {"head_key": "short"}), (ORDER, {}), (ORDER, None)],
)
def test_an_order_to_mark_ready_out_of_form_marks_nothing(
    monkeypatch: pytest.MonkeyPatch, order: Any, wanted: Any
) -> None:
    merger = readier(monkeypatch)
    env: Any = SimpleNamespace(log=lambda _line: None)
    assert asyncio.run(automerge.ready(env, TARGET, order, wanted)) is False
    assert merger.opened == []


def test_a_moved_head_a_draft_no_more_or_a_failed_call_marks_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    lines: list[str] = []
    env: Any = SimpleNamespace(log=lines.append)
    moved = {"head_key": prnotice.head_key(KEYS.head, head_sha=OTHER, tag=TAG)}
    merger = readier(monkeypatch)
    assert asyncio.run(automerge.ready(env, TARGET, ORDER, moved)) is False
    assert mutations(merger) == []
    assert any("ready_moved" in line for line in lines)
    ready_already = readier(monkeypatch, draft=False)  # a person marked it ready meanwhile
    assert asyncio.run(automerge.ready(env, TARGET, ORDER, READY)) is False
    assert mutations(ready_already) == []
    refusing = readier(monkeypatch, GitHubError("forbidden", status=403))
    assert asyncio.run(automerge.ready(env, TARGET, ORDER, READY)) is False
    assert len(mutations(refusing)) == 1
    assert any("ready_failed" in line and "GitHubError" in line for line in lines)


def test_a_draft_that_could_not_be_marked_ready_is_told_to_the_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 at 7d03ccb: a failed mutation is told (`NOT_READY`, with its code) - the pull request is still a draft
    and the hub does not order it again for the head; a moved head or a draft a person already marked tells nothing."""
    env: Any = SimpleNamespace(log=lambda _line: None)
    readier(monkeypatch, GitHubError("forbidden", status=403))
    told: list[dict[str, Any]] = []
    assert asyncio.run(automerge.ready(env, TARGET, ORDER, READY, told)) is False
    assert told == [{"event": "not_ready", "reason": None, "code": "GitHub 403", "head_key": HEAD_KEY}]
    text = automerge.tell_text(told[0], REPO, 5, HEAD)
    assert text is not None
    assert "failed (GitHub 403), so it is still a draft" in text
    assert HEAD in text
    quiet: list[dict[str, Any]] = []
    readier(monkeypatch, draft=False)
    assert asyncio.run(automerge.ready(env, TARGET, ORDER, READY, quiet)) is False
    readier(monkeypatch)
    moved = {"head_key": prnotice.head_key(KEYS.head, head_sha=OTHER, tag=TAG)}
    assert asyncio.run(automerge.ready(env, TARGET, ORDER, moved, quiet)) is False
    assert asyncio.run(automerge.ready(env, TARGET, ORDER, READY, quiet)) is True
    assert quiet == []


# --- the notice to the task ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tell", "words"),
    [
        ({"event": "merged", "reason": None, "code": None}, f"The hub merged pull request {REPO}#5 at head {HEAD}"),
        ({"event": "refused", "reason": "refused", "code": "rights_denied"}, "(rights_denied)"),
        ({"event": "refused", "reason": "refused", "code": "rights_denied"}, "or the device's own check right before"),
        ({"event": "refused", "reason": "refused", "code": "upstream_error"}, "GitHub refused the hub's merge"),
        ({"event": "refused", "reason": "refused", "code": "github_not_connected"}, "The device (the workgroup's"),
        ({"event": "stopped", "reason": "stopped", "code": None}, "after three refused merges (no code)"),
        ({"event": "stopped", "reason": "stopped", "code": "github_not_connected"}, "came from the device (the"),
        ({"event": "waiting", "reason": "checks", "code": None}, "a check of the head is red"),
        ({"event": "readied", "reason": "draft", "code": None}, "had the draft marked ready for review"),
        ({"event": "waiting", "reason": "merge_method", "code": None}, "neither a merge commit nor a squash"),
    ],
)
def test_the_notice_names_the_pull_request_the_head_and_why(tell: dict[str, Any], words: str) -> None:
    text = automerge.tell_text({**tell, "head_key": HEAD_KEY}, REPO, 5, HEAD)
    assert text is not None
    assert words in text
    assert HEAD in text


@pytest.mark.parametrize(
    ("source", "words"),
    [
        ("status", "the guard's commit status A38 / report on the head is red"),
        ("approval", "the approval gate's check run agent/approval is red"),
        (None, "the guard's verdict on the head is red"),  # facts that named no source
        ("workflow", "the guard's verdict on the head is red"),
    ],
)
def test_a_red_guard_is_named_by_its_source(source: Any, words: str) -> None:
    tell = {"event": "waiting", "reason": "guard", "code": None, "head_key": HEAD_KEY}
    text = automerge.tell_text(tell, REPO, 5, HEAD, source)
    assert text is not None
    assert f"merge it: {words}." in text


def test_an_outcome_of_a_head_the_device_did_not_read_is_told_without_it() -> None:
    tell = {"event": "merged", "reason": None, "code": None, "head_key": HEAD_KEY}
    text = automerge.tell_text(tell, REPO, 5, None)
    assert text is not None
    assert f"The hub merged pull request {REPO}#5 at head {automerge.UNKNOWN_HEAD}:" in text


@pytest.mark.parametrize(
    "tell",
    [None, {"event": "ordered"}, {"event": "waiting", "reason": "draft"}, {"event": "waiting", "reason": None}],
)
def test_a_tell_out_of_form_has_no_notice(tell: Any) -> None:
    assert automerge.tell_text(tell, REPO, 5, HEAD) is None


def test_every_reason_the_hub_tells_has_a_text() -> None:
    """The texts cover the reasons of the hub's `agent_hub.automerge.store.TOLD`, pinned here (the device does not
    import the hub)."""
    told = {
        "guard",
        "checks",
        "migrations",
        "not_mergeable",
        "changes_requested",
        "pr_text",
        "merge_criteria",
        "protected_path",
        "merge_method",
    }
    assert set(automerge.REASON_TEXTS) == told
    # the hub's events, and the device's own notices of a start or a Ready that failed
    assert set(automerge.TELL_TEXTS) == {
        "merged",
        "refused",
        "stopped",
        "readied",
        "waiting",
        automerge.NO_WORKFLOW,
        automerge.NOT_DISPATCHED,
        automerge.NOT_READY,
    }
