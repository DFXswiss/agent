"""ADR-695 section 10 points 3 and 5: the watching device measures the facts of an auto-merge candidate and carries out
the merge the hub ordered (`agent_runner.github.automerge`). GitHub is a recorded fake client (`FakeClient`): every
answer form the reader takes is simulated and every request it sends is asserted; the attempts are kept in the real
store (PostgreSQL). Each fact is read fail closed: a fact that cannot be read is its failing value, never a pass.

Red on the old state: the device read no facts, carried out no merge and the module did not exist."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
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
    approval_policy,
    automerge,
    checks_rule,
    merge,
    migration_numbers,
    ops,
    pull_update,
    ready_rule,
    ready_shapes,
    review2_decision,
    review_rule,
)
from agent_runner.github.a38 import Transient
from agent_runner.github.client import GitHubError
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.settings import MergeCriteria, WorkgroupSettings
from agent_runner.orgs.db import session as store_session
from agent_runner.sessions import records
from agent_runner.store.pool import open_pool
from tests.platform.hub.automerge.rules import device_original as original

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
GUARD_SYNC = original.guard_sync
"""The guard's readers themselves (the facts' tests replace them, `_guard_read`)."""
REAL_LIGHT = checks_rule.refusal
"""The light-check rule of every merge itself (`_guard_read` replaces it; its tests put it back)."""


def key_of(byte: int) -> str:
    """A b64u key of 32 bytes (43 characters) as the contract's `b64u_32`."""
    return base64.urlsafe_b64encode(bytes([byte]) * 32).decode().rstrip("=")


ATTEMPT_ID = "01930005-0000-7000-8000-0000000000f1"
FULL = {"id": ATTEMPT_ID, "head_key": key_of(8), "facts_key": key_of(9), "merge_method": "merge", "head_sha": HEAD}
"""An attempt as the hub orders it (ADR-1316 P5): its keys are the hub's own and opaque to the device, the head is in
the clear (`ATTEMPT`)."""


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
        self.permits: list[frozenset[str]] = []  # the Ready permit each GraphQL call went out under (ADR-1298)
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
        self.permits.append(ready_shapes.PERMIT.get())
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
    """The base declares migration series. The review rule of every merge
    (`review_rule.refusal`) is proved in `test_review_rule.py` and `test_merge_reviews.py`; here it lets the head
    merge, and `test_the_review_rule_refuses_the_attempt_before_the_merge_call` puts it back."""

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
    async def body() -> original.Read:
        return await original.read_facts(
            client,
            pool=None,
            settings=settings,
            target=cast(Any, TARGET),
            order=cast(Any, order),
            gate=gate,
            names=names,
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
    attempt = {
        "id": ATTEMPT_ID,
        "head_key": key_of(1),
        "facts_key": key_of(2),
        "merge_method": "merge",
        "head_sha": HEAD,
    }
    found = automerge.order_of(order_json(checks=["e2e"], attempt=attempt))
    assert found is not None
    assert found.checks == ("e2e",)
    assert found.attempt == automerge.Attempt(ATTEMPT_ID, key_of(1), key_of(2), "merge", HEAD)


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
        {"identity_id": None, "attempt": FULL},
        {"pending_attempt": {"id": ATTEMPT_ID}, "attempt": FULL},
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


UNHEADED = {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": key_of(2), "merge_method": "merge"}
"""An attempt a hub before ADR-1316 P5 ordered: in its form, without the head in the clear."""


@pytest.mark.parametrize("attempt", [UNHEADED, {**UNHEADED, "head_sha": None}])
def test_an_attempt_of_the_previous_hub_is_read_as_a_pending_one(attempt: dict[str, Any]) -> None:
    """Review 2 of #1325 at 0a7357a1: an attempt without the head in the clear (a link the previous hub left `merging`)
    is never carried out, but taken as a pending attempt, so it is recorded `outdated` and reported (`unheaded_of`)."""
    found = automerge.order_of(order_json(attempt=attempt))
    assert found == automerge.Order(IDENTITY, ORDER.protected_paths, ORDER.release_bases, (), None, ATTEMPT_ID)
    # still out of form: another field out of form, a head that is no SHA, no merge account, or a pending attempt too
    for wrong in (
        {**UNHEADED, "merge_method": "rebase"},
        {**UNHEADED, "head_sha": "x"},
    ):
        assert automerge.unheaded_of(wrong) is None
        assert automerge.order_of(order_json(attempt=wrong)) is None
    assert automerge.unheaded_of("x") is None
    assert automerge.order_of(order_json(identity_id=None, attempt=UNHEADED)) is None
    assert automerge.order_of(order_json(attempt=UNHEADED, pending_attempt={"id": ATTEMPT_ID})) is None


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
        # ADR-1316 P5: without the head in the clear the device has nothing to check the head against
        {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": key_of(2), "merge_method": "merge"},
        {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": key_of(2), "merge_method": "merge", "head_sha": None},
        {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": key_of(2), "merge_method": "merge", "head_sha": "x"},
        {**{"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": key_of(2)}, "merge_method": "merge", "head_sha": HEAD}
        | {"change_class": "none"},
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


def base(ref: str, default: str = "main") -> dict[str, Any]:
    return {"ref": ref, "repo": {"full_name": REPO, "default_branch": default}}


APPROVAL_APP = 6080269


@pytest.fixture
def guard_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shipped policy with the guard of `REPO` removed (ADR-871 section 7 phase 3)."""
    shipped = approval_policy.load()
    removed = replace(shipped, a38_inline=(REPO,), a38_guard_removed=(REPO,))
    monkeypatch.setattr(approval_policy, "load", lambda: removed)


def test_the_shipped_policy_reads_the_verdict_for_this_repository_only() -> None:
    shipped = approval_policy.load()
    assert shipped.a38_for("DFXswiss/agent") == (True, True)
    # the six adopters whose guard the owner retired on 2026-12-18 read the gate's verdict as well (`REPO` among them);
    # any other adopter keeps the guard's status (`guard_of` above)
    assert shipped.a38_for(REPO) == (True, True)
    assert shipped.a38_for("DFXswiss/other")[1] is False
    assert shipped.check_app_id == APPROVAL_APP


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


def test_the_merger_is_no_session_of_the_links_workgroup() -> None:
    found = automerge.merger_session(TARGET)
    assert (found.id, found.wg_id, found.task_id, found.parent_id) == ("", WG, TASK, None)
    refusal = automerge.Refusal("rights_denied", message="no")
    assert (refusal.code, str(refusal)) == ("rights_denied", "no")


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


def test_a_review_2_of_another_model_than_the_policy_names_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1153 (#1087): the shipped policy names the model of Review 2 for `develop`; a clean second run of another
    model does not count - `missing`, also for a one-review opener. A base it names none for takes any.

    Since ADR-1882 `develop` also names a preferred model, so the device takes the model from the hub's decision in its
    device state (`review2_decision`); the test hands it the decision for the policy's model of `FABLE_LANES`, as the
    parity test does (`test_review_parity`); without it the frozen reader names no model (`central_model`), and the
    device's gates refuse instead (`review2_decision.MISSING`)."""
    guard_world(monkeypatch)
    other = [{**lane, "model_number": "claude-opus-5-5"} for lane in FABLE_LANES]
    monkeypatch.setattr(
        a38_review, "parse_review_block", lambda body: {**V2, "defects": 0, "head": HEAD, "lanes": other}
    )
    api: Any = StubApi()
    review2_decision.forget()
    try:
        review2_decision.take({"review2_models": {"develop": FABLE_LANES[0]["model_number"]}})
        assert GUARD_SYNC(api, REPO, 5, HEAD, {}).review2 == "missing"
        assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG).review2 == "missing"
        guard_world(monkeypatch, fetch_pull=replace(SNAP, base_ref="feature-base"))
        monkeypatch.setattr(
            a38_review, "parse_review_block", lambda body: {**V2, "defects": 0, "head": HEAD, "lanes": other}
        )
        assert GUARD_SYNC(api, REPO, 5, HEAD, {}).review2 == "clean"
    finally:
        review2_decision.forget()


def test_a_one_review_opener_has_no_review_2_waived(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1153: the opener is listed in `one_review_authors` of the trusted file (`CONFIG`); without a second run its
    Review 2 is `missing`, so the hub orders no auto-merge."""
    guard_world(monkeypatch, second=("absent", None))
    api: Any = StubApi()
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG).review2 == "missing"
    assert GUARD_SYNC(api, REPO, 5, HEAD, {}).review2 == "missing"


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


ATTEMPT = automerge.Attempt(ATTEMPT_ID, key_of(8), key_of(9), "merge", HEAD)
"""`FULL` as the device reads it (`attempt_of`)."""
AUTHORED = {"id": AUTHOR_ID, "login": "dev-one"}
"""The pull request's author (`user`), whom decision D4 compares with the merge account (`duties_hold`)."""
REVIEWER_ONE = 41
REVIEWER_TWO = 42
"""The posters of the counted Review 1 and Review 2 comments (`Merger.reviews`)."""


def reviewed(poster: Any) -> dict[str, Any]:
    """A counted review comment as the guard's selection names it (`review_rule.Reviews.first`, `second`)."""
    return {"id": 7000 + (poster if type(poster) is int else 0), "user": {"id": poster, "login": f"r{poster}"}}


KEEP: Any = object()
"""`carried` without a pull request of its own: the routes the test set stay."""


def read_as(head: str = HEAD, base: str = "develop", **changes: Any) -> dict[str, Any]:
    """The pull request as the attempt reads it under the lock (`automerge.still`)."""
    return pull_data(
        **{
            "head": {"sha": head, "ref": "feature-x", "repo": {"full_name": REPO}},
            "base": {"ref": base, "repo": {"full_name": REPO, "default_branch": "main"}},
            "user": AUTHORED,
            **changes,
        }
    )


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
                ("GET", f"/repos/{REPO}/pulls/5"): read_as(),
                # decision D4 under the lock (`automerge.duties_hold`): the merger's own user, the reviews and the
                # commits
                ("GET", "/user"): {"id": MERGER_ID, "login": MERGER_LOGIN},
                ("ITEMS", f"/repos/{REPO}/pulls/5/reviews"): [],
                ("ITEMS", f"/repos/{REPO}/pulls/5/commits"): [commit(AUTHOR_ID)],
            }
        )
        self.settings = settings
        # the Review 1 and Review 2 comments the guard counts for the head (`review_rule.facts`), whose posters decision
        # D4 compares with the merge account (`duties_hold`)
        self.reviews = review_rule.Reviews("ok", "clean", reviewed(REVIEWER_ONE), reviewed(REVIEWER_TWO))
        self.reviewed: list[tuple[str, int, str, Any]] = []
        self.opened: list[tuple[str, tuple[str, ...]]] = []
        self.scopes: list[frozenset[str]] = []  # the reading scope (`app.READING`) each client is opened in
        self.migration: str | None = None
        self.migrations: list[tuple[str, frozenset[str]]] = []
        self.leaving: BaseException | None = None
        self.checked: list[tuple[str, int, str]] = []  # the Ready rule's calls of `ready` (`readier`, ADR-1298)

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

        async def facts(github: Any, repo: str, number: int, head: str, need: Any) -> review_rule.Reviews:
            assert github is self.client
            self.reviewed.append((repo, number, head, need))
            if isinstance(self.reviews, BaseException):
                raise self.reviews
            return self.reviews

        monkeypatch.setattr(automerge, "merger_client", merger_client)
        monkeypatch.setattr(merge, "migration_refusal", migration_refusal)
        monkeypatch.setattr(review_rule, "facts", facts)
        INSTALLED[:] = [self]

    def puts(self) -> list[Any]:
        return [body for method, _path, body in self.client.calls if method == "PUT"]


INSTALLED: list[Merger] = []
"""The merge account the test installed last (`carried`)."""


def carried(env: Any, read: Any = KEEP, attempt: automerge.Attempt = ATTEMPT) -> Any:
    """Carry out `attempt`; `read` is the pull request the attempt reads under the lock (None: GitHub does not answer
    it), after the read of its base (`merge._pull`) found the pull request as the hub decided on it."""
    if read is not KEEP:
        under_lock = GitHubError("server_error", status=502) if read is None else read
        INSTALLED[-1].client.routes[("GET", f"/repos/{REPO}/pulls/5")] = [ANSWERS, [read_as(), under_lock]]
    return automerge.carry_out(env, TARGET, ORDER, attempt)


def test_an_attempt_on_the_same_head_and_facts_merges_exactly_that_head_once(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The merge call: `sha` = the head the hub decided on, method `merge`, with the merge account's client of the merge
    scope; an attempt ID is carried out at most once."""
    merger = Merger()
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env) == automerge.MERGED
        assert merger.puts() == [{"sha": HEAD, "merge_method": "merge"}]
        assert merger.opened == [READING, MERGING]
        assert merger.scopes == [frozenset(), frozenset()]  # the merge client: no read of the facts' client
        assert merger.migrations == [("develop", frozenset(automerge.READS))]
        assert await rows(env) == [(ATTEMPT_ID, TASK, "merged", None, True, False)]
        assert await carried(env) is None  # the same ID again: never carried out twice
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
        assert await carried(env) == (automerge.MERGED if settled else automerge.UNSETTLED)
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
        assert await carried(env) == automerge.UNSETTLED
        assert [row[2:4] for row in await rows(env)] == [(None, None)]
        assert await automerge.outcome_of(env, TARGET, order, unsettled=ATTEMPT_ID) is None
        head = {"sha": HEAD, "ref": "feature-x", "repo": {"full_name": REPO}}
        lost.routes[("GET", f"/repos/{REPO}/pulls/5")] = pull_data(state="closed", merged=True, head=head)
        assert await automerge.outcome_of(env, TARGET, order) == {"id": ATTEMPT_ID, "outcome": "merged", "code": None}
        assert [row[2:4] for row in await rows(env)] == [("merged", None)]
        assert await carried(env) is None  # never carried out twice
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

    monkeypatch.setattr(automerge, "carry_out", carry_out)
    monkeypatch.setattr(automerge, "outcome_of", outcome_of)
    attempt = FULL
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
        assert await carried(env) == automerge.UNSETTLED
        assert merger.puts() == [{"sha": HEAD, "merge_method": "merge"}]
        assert [row[2:4] for row in await rows(env)] == [(None, None)]
        assert any("outcome=unsettled" in line for line in env.lines)
        assert await automerge.outcome_of(env, TARGET, order) is None  # GitHub still cannot tell: nothing reported
        assert [row[2:4] for row in await rows(env)] == [(None, None)]
        lost.unreadable = False
        code = None if merged else "upstream_error"  # counted against the head by the hub
        assert await automerge.outcome_of(env, TARGET, order) == {"id": ATTEMPT_ID, "outcome": expected, "code": code}
        assert [row[2:4] for row in await rows(env)] == [(expected, code)]
        assert await carried(env) is None  # never carried out twice
        assert len(merger.puts()) == 1

    with_env(store_dsn, body)


@pytest.mark.parametrize(
    "read",
    [
        read_as(head=OTHER),  # a stale head: the hub decided on another one
        read_as(base="main"),  # retargeted between the base's read and the lock
        read_as(mergeable=None),  # GitHub has not computed whether it merges cleanly
        read_as(mergeable_state="dirty"),  # a conflict since the hub decided
        read_as(state="closed"),  # closed since the hub decided
        None,  # the pull request cannot be read right before the call
    ],
)
def test_an_attempt_on_another_head_or_other_facts_is_outdated_without_a_merge_call(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, read: dict[str, Any] | None
) -> None:
    """ADR-1316 P5: under the lock the attempt reads only the pull request again - exactly the ordered head on the
    locked base, open and mergeable without a conflict (`automerge.still`); every other fact is the hub's."""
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
        assert await carried(env) == automerge.REFUSED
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
        assert await carried(env) == automerge.UNSETTLED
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
    """ADR-855: the attempt holds `github.merge`'s lock of the repository and base while it reads the pull request
    again, checks and merges; a merge that holds it already makes the attempt wait, and a wait that runs out is
    `outdated`."""
    merger = Merger()
    merger.install(monkeypatch)
    key = merge.lock_key(REPO, "develop")
    held: list[bool] = []
    real = automerge.duties_hold

    async def body(env: Any) -> None:
        async def duties_hold(client: Any, repo: str, number: int, pull: Any, head: str) -> bool:
            held.append(merge.here(key).locked())
            async with store_session(env.context.pool) as conn:
                cur = await conn.execute(merge.TRY_LOCK, (key,))
                row = await cur.fetchone()
                held.append(row is not None and row[0] is False)  # another connection cannot take it
            return await real(client, repo, number, pull, head)

        monkeypatch.setattr(automerge, "duties_hold", duties_hold)
        assert await carried(env) == automerge.MERGED
        assert held == [True, True]
        assert not merge.here(key).locked()
        # another merge onto the same base holds the lock: the wait runs out, nothing is called, no refusal
        monkeypatch.setattr(merge, "LOCK_WAIT_S", 0.05)
        second = replace(ATTEMPT, id=str(uuid7()))
        async with merge.here(key):
            assert await carried(env, read_as(), second) == automerge.OUTDATED
        assert len(merger.puts()) == 1
        assert (await rows(env))[-1][2:4] == ("outdated", None)

    with_env(store_dsn, body)


@pytest.mark.parametrize(
    ("user", "commits", "author", "expected"),
    [
        # the merger is neither the author nor a committer: the merge is called
        ({"id": MERGER_ID, "login": MERGER_LOGIN}, [commit(AUTHOR_ID)], AUTHORED, ("merged", None)),
        # the merge account made a commit of the change, or committed one (decision D4): refused loudly
        ({"id": MERGER_ID, "login": MERGER_LOGIN}, [commit(MERGER_ID)], AUTHORED, ("refused", "rights_denied")),
        (
            {"id": MERGER_ID, "login": MERGER_LOGIN},
            [commit(AUTHOR_ID, MERGER_ID)],
            AUTHORED,
            ("refused", "rights_denied"),
        ),
        # the merge account opened the pull request
        (
            {"id": MERGER_ID, "login": MERGER_LOGIN},
            [commit(AUTHOR_ID)],
            {"id": MERGER_ID, "login": MERGER_LOGIN},
            ("refused", "rights_denied"),
        ),
        # the merger's own user or the author does not read: nobody is known, nothing merges (fail closed)
        (GitHubError("server_error", status=502), [commit(AUTHOR_ID)], AUTHORED, ("refused", "rights_denied")),
        # a transient failure of the merger's own user (the guard's interface raises `a38.Transient`): `outdated`, never
        # counted against the head
        (
            GitHubError("server_error", status=502, retryable=True),
            [commit(AUTHOR_ID)],
            AUTHORED,
            ("outdated", None),
        ),
        ({"login": MERGER_LOGIN}, [commit(AUTHOR_ID)], AUTHORED, ("refused", "rights_denied")),
        ({"id": MERGER_ID, "login": MERGER_LOGIN}, [commit(AUTHOR_ID)], None, ("refused", "rights_denied")),
        # a list of GitHub's bound may be cut: a commit of the merger could be missing
        (
            {"id": MERGER_ID, "login": MERGER_LOGIN},
            [commit(AUTHOR_ID)] * automerge.MAX_COMMITS,
            AUTHORED,
            ("refused", "rights_denied"),
        ),
        # GitHub refuses the commits: nobody is known, nothing merges - refused loudly like a breach
        (
            {"id": MERGER_ID, "login": MERGER_LOGIN},
            GitHubError("not_found", status=404),
            AUTHORED,
            ("refused", "rights_denied"),
        ),
        # a transient failure of GitHub (a 5xx): nothing merges, `outdated`, never counted against the head
        (
            {"id": MERGER_ID, "login": MERGER_LOGIN},
            GitHubError("server_error", status=502, retryable=True),
            AUTHORED,
            ("outdated", None),
        ),
    ],
)
def test_the_merger_is_no_author_or_committer_under_the_lock(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, user: Any, commits: Any, author: Any, *, expected: tuple[str, Any]
) -> None:
    """Decision D4 of ADR-695 (decision A of ADR-1316 P5): `merge._decide` judges the workgroup's criteria and separate
    duties of sessions, not that the merge account is neither the author nor a committer of the change. So the attempt
    reads exactly that under the lock - the pull request's commits and the merger's own user (`duties_hold`) -, never a
    fact a device reports; a breach is `refused` `rights_denied`, which the hub names to the session."""
    merger = Merger()
    merger.client.routes[("GET", "/user")] = user
    merger.client.routes[("ITEMS", f"/repos/{REPO}/pulls/5/commits")] = commits
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env, read_as(user=author)) == expected[0]
        assert (await rows(env))[0][2:4] == expected
        assert len(merger.puts()) == (1 if expected[0] == "merged" else 0)

    with_env(store_dsn, body)


@pytest.mark.parametrize(
    ("reviews", "expected"),
    [
        # the counted reviews are posted by others: the merge is called
        (review_rule.Reviews("ok", "clean", reviewed(REVIEWER_ONE), reviewed(REVIEWER_TWO)), ("merged", None)),
        # a base without a counted Review 2 (no A38 reviews): the posters of the runs there are
        (review_rule.Reviews("ok", "missing", reviewed(REVIEWER_ONE), None), ("merged", None)),
        # the merge account posted the counted Review 1 or Review 2 (decision D4: the merger is no reviewer)
        (review_rule.Reviews("ok", "clean", reviewed(MERGER_ID), reviewed(REVIEWER_TWO)), ("refused", "rights_denied")),
        (review_rule.Reviews("ok", "clean", reviewed(REVIEWER_ONE), reviewed(MERGER_ID)), ("refused", "rights_denied")),
        # a counted comment names no poster, or the reviews do not read: nobody is known, nothing merges
        (review_rule.Reviews("ok", "clean", reviewed(None), reviewed(REVIEWER_TWO)), ("refused", "rights_denied")),
        (review_rule.UNREAD_FACTS, ("refused", "rights_denied")),
        # GitHub refuses the read under the lock: nothing is called, refused loudly like a breach (ADR-695 section 10)
        (GitHubError("forbidden", status=403), ("refused", "rights_denied")),
        # GitHub's rate limit: nothing is called, `outdated`, never counted against the head
        (GitHubError("rate_limited", status=429, retryable=True), ("outdated", None)),
    ],
    ids=[
        "others",
        "no-review-2",
        "merger-review-1",
        "merger-review-2",
        "no-poster",
        "unread",
        "refused-read",
        "rate-limited",
    ],
)
def test_the_merger_is_no_reviewer_of_the_head_under_the_lock(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, reviews: Any, expected: tuple[str, Any]
) -> None:
    """Review 1 of #1325 at 1d76c921 (decision D4 of ADR-695, D-7 of ADR-1316): the device's old facts refused a merge
    account among the people of the head - its author and the posters of the Review 1 and Review 2 comments the guard
    counts. The attempt reads those comments under the lock for exactly the ordered head (`review_rule.facts`, the
    guard's selection) and refuses `rights_denied` when the merger posted one of them."""
    merger = Merger()
    merger.reviews = reviews
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == expected[0]
        assert (await rows(env))[0][2:4] == expected
        assert len(merger.puts()) == (1 if expected[0] == "merged" else 0)
        assert merger.reviewed[0][:3] == (REPO, 5, HEAD)

    with_env(store_dsn, body)


def approval(user: dict[str, Any], state: str = "APPROVED", sha: str = HEAD) -> dict[str, Any]:
    """A review of GitHub's list `GET /pulls/{n}/reviews`."""
    return {"id": 1, "user": user, "state": state, "commit_id": sha}


@pytest.mark.parametrize(
    ("reviews", "expected"),
    [
        # another account approved the head, or the merger approved an older head or only commented: merged
        ([approval({"id": REVIEWER_ONE, "login": "person"})], ("merged", None)),
        ([approval({"id": MERGER_ID, "login": MERGER_LOGIN}, sha=OTHER)], ("merged", None)),
        ([approval({"id": MERGER_ID, "login": MERGER_LOGIN}, "COMMENTED")], ("merged", None)),
        # the merge account approved exactly the head (by its ID, or by its login without case where no ID is named)
        ([approval({"id": MERGER_ID, "login": MERGER_LOGIN})], ("refused", "rights_denied")),
        ([approval({"login": MERGER_LOGIN.lower()}, sha=HEAD.upper())], ("refused", "rights_denied")),
        # GitHub refuses the reviews (an answer out of form): nobody is known, nothing merges
        (GitHubError("invalid_response", status=200), ("refused", "rights_denied")),
        # a network error: nothing merges, `outdated`, never counted against the head
        (GitHubError("unreachable", retryable=True, cause="ReadError"), ("outdated", None)),
    ],
    ids=[
        "other-approver",
        "older-head",
        "commented",
        "merger-approved",
        "merger-login",
        "refused-read",
        "unreachable",
    ],
)
def test_the_merger_is_no_approver_of_the_head_under_the_lock(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, reviews: Any, expected: tuple[str, Any]
) -> None:
    """Review 2 of #1325 at ea8c256e: the device's facts never counted the merge account's own approval
    (contracts/changes/ADR-695.md); the hub's facts cannot know the merger's login, so the attempt reads the reviews
    under the lock and refuses `rights_denied` when the merger approved exactly the ordered head (`approved_by`)."""
    merger = Merger()
    merger.client.routes[("ITEMS", f"/repos/{REPO}/pulls/5/reviews")] = reviews
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env, read_as()) == expected[0]
        assert (await rows(env))[0][2:4] == expected
        assert len(merger.puts()) == (1 if expected[0] == "merged" else 0)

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
        assert await carried(env) == expected[0]
        assert merger.puts() == []
        assert (await rows(env))[0][2:4] == expected

    with_env(store_dsn, body)


def test_a_merge_gate_without_an_app_refuses_before_the_merge_call(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gated repository whose CI controller named no app yet: `github.merge`'s gate holds the head for good
    (`merge.GATE_NO_APP`), so the attempt is `refused` `rights_denied` and counted - never ordered again without a
    bound (Review 2 of #1325 at 430ca057)."""
    merger = Merger()
    merger.client.routes.update(commit_routes(HEAD, [run("lint")], []))
    merger.install(monkeypatch)
    asked: list[str] = []

    def gate_of(context: Any, repo: str) -> merge.Gate:
        asked.append(repo)
        return merge.Gate(None)

    monkeypatch.setattr(merge, "gate_of", gate_of)

    async def body(env: Any) -> None:
        assert await carried(env) == automerge.REFUSED
        assert (await rows(env))[0][2:4] == ("refused", "rights_denied")
        assert merger.puts() == []
        assert asked == [REPO]

    with_env(store_dsn, body)


def test_a_merge_gate_that_waits_for_the_checks_holds_the_attempt_outdated(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1325 at 0a7357a1: the hub cannot know which repositories the CI controller gates, so a head whose
    checks the gate waits for (`merge.GATE`: pending) waits for its CI - `outdated`, never counted against the head."""
    merger = Merger()
    merger.install(monkeypatch)

    async def decide(client: Any, **kwargs: Any) -> str:
        raise kwargs["failure"]("rights_denied", message=merge.GATE.format(state="pending"))

    monkeypatch.setattr(merge, "_decide", decide)

    async def body(env: Any) -> None:
        assert await carried(env) == automerge.OUTDATED
        assert (await rows(env))[0][2:4] == ("outdated", None)
        assert merger.puts() == []

    with_env(store_dsn, body)


@pytest.mark.parametrize(
    ("message", "held"),
    [
        # a gate that holds for good is refused and counted (no app named, no valid definition)
        (merge.GATE_NO_APP, False),
        (merge.GATE_UNDEFINED, False),
        (merge.GATE.format(state="pending"), True),
        (merge.GATE.format(state="missing agent/test"), True),
        # the workgroup's criteria and separate duties refuse with their own texts: refused and counted
        ("Separate duties: the merging session wrote a commit of the pull request.", False),
        ("", False),
    ],
)
def test_only_the_merge_gates_refusals_hold_the_attempt(message: str, *, held: bool) -> None:
    assert automerge.gate_held(message) is held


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
        assert await carried(env) == automerge.REFUSED
        assert (await rows(env))[0][2:4] == ("refused", "github_not_connected")

    with_env(store_dsn, body)


def test_a_failure_after_the_merge_call_keeps_its_outcome(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Letting go of the reader's client fails once GitHub merged: the attempt is still `merged`."""
    merger = Merger()
    merger.leaving = RuntimeError("closed")
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env) == automerge.MERGED
        assert (await rows(env))[0][2:4] == ("merged", None)
        # the same failure before the call (the facts moved): no merge, outdated
        second = replace(ATTEMPT, id=str(uuid7()))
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
        assert await carried(env) == automerge.MERGED

    with_env(store_dsn, body)


def test_an_outcome_is_reported_until_the_hub_took_it_and_survives_a_restart(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    merger = Merger()
    merger.install(monkeypatch)
    other = automerge.Target(WG, 1, "u" * 43, TASK, SESSION, REPO, 6, KEYS)

    async def body(env: Any) -> None:
        assert await automerge.outcome_of(env, TARGET, ORDER) is None
        await carried(env)
        second = replace(ATTEMPT, id=str(uuid7()))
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
        assert await carried(env) is None  # acknowledged, kept: still never carried out again

    with_env(store_dsn, body)
    with_env(store_dsn, lambda env: _restarted(env, merger))  # a new pool on the same store: a restart


async def _restarted(env: Any, merger: Merger) -> None:
    """A daemon that starts again holds the same store: the attempt is not carried out again."""
    assert await carried(env) is None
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


def test_the_report_item_carries_out_the_ordered_attempt_and_reads_no_facts(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1316 P5: the item carries the attempt's outcome only - the hub builds the facts itself, so the device reads
    none, neither for the report nor for an order without an attempt."""
    merger = Merger()
    merger.install(monkeypatch)
    raw = order_json(attempt=FULL)

    async def body(env: Any) -> None:
        found = await automerge.item(env, TARGET, raw)
        assert found == {"facts": None, "attempt": {"id": ATTEMPT_ID, "outcome": "merged", "code": None}}
        assert merger.puts() == [{"sha": HEAD, "merge_method": "merge"}]
        assert merger.opened == [READING, MERGING]  # the attempt's reads and its merge call, nothing else
        again = await automerge.item(env, TARGET, raw)
        assert again["attempt"] == found["attempt"]  # not taken by the hub yet: reported again, not merged again
        assert len(merger.puts()) == 1
        broken = await automerge.item(env, TARGET, {**raw, "checks": "e2e"})
        assert broken == {"facts": None, "attempt": found["attempt"]}  # no order: nothing carried out
        assert await automerge.item(env, TARGET, order_json()) == {"facts": None, "attempt": found["attempt"]}
        # reporting the outcome read no facts: only the outcome's own read of the pull request when it is unsettled
        assert merger.opened == [READING, MERGING]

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
        assert merger.opened == []  # nothing read: the device reads no facts (ADR-1316 P5)

    with_env(store_dsn, body)


def recorded(monkeypatch: pytest.MonkeyPatch) -> tuple[Merger, list[Any]]:
    """The merge account's client, recorded; the device reads no facts any more (ADR-1316 P5), so the reads stay
    empty."""
    merger = Merger()
    merger.install(monkeypatch)
    return merger, []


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
        assert await carried(env) is None
        await automerge.acknowledge(env, [ATTEMPT_ID])
        assert (await automerge.item(env, TARGET, raw))["attempt"] is None
        assert merger.puts() == []

    with_env(store_dsn, body)


def test_an_attempt_of_the_previous_hub_is_reported_outdated_and_never_carried_out(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1325 at 0a7357a1: a link the previous hub left `merging` with an attempt without the head in the
    clear is released under the new hub - the device records it `outdated` and reports it, nothing read, nothing
    merged; the hub takes `outdated` without counting it and decides the link again on its own facts."""
    merger, reads = recorded(monkeypatch)
    raw = order_json(attempt=UNHEADED)

    async def body(env: Any) -> None:
        found = await automerge.item(env, TARGET, raw)
        assert found == {"facts": None, "attempt": {"id": ATTEMPT_ID, "outcome": "outdated", "code": None}}
        assert [row[:5] for row in await rows(env)] == [(ATTEMPT_ID, TASK, "outdated", None, True)]
        assert (reads, merger.puts(), merger.opened) == ([], [], [])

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
        assert await automerge.merged_now(env, TARGET, order, ATTEMPT.head_sha) is None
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


# --- the pull request text (owner decision of 2026-12-14, ADR-702 amendment) ----------------------------------------

RULES_TEXT = (Path(__file__).resolve().parents[4] / "CONTRIBUTING.md").read_text("utf-8")
RULES = {
    ("GET", f"/repos/{REPO}/contents/CONTRIBUTING.md"): {"content": base64.b64encode(RULES_TEXT.encode()).decode()}
}
"""The repository's written rule of the pull request text on the base branch (`.github/` has none: GitHub's 404)."""
PROSE_TEXT = {
    "title": "01a27446 - Feature",
    "body": "EN:\nThe feature.\n\n## Production impact\n\nNone.\n\n## Depends on\n\nNothing.\n",
}
"""#1184's form: both headings, prose instead of the lines of the template (ADR-702 second amendment)."""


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
        assert await carried(env) == automerge.REFUSED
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
        assert await carried(env) == outcome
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
    merger.client.routes[("GET", f"/repos/{REPO}/pulls/5")] = read_as(**text)
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env) == automerge.REFUSED
        assert (await rows(env))[0][2:4] == ("refused", "rights_denied")
        assert merger.puts() == []

    with_env(store_dsn, body)


# --- the classes (ADR-695, addendum of 2026-12-14) -----------------------------------------------------------------

BY_CLASS = replace(ORDER, by_class=True)


def test_an_order_of_the_classes_is_read_and_only_true_is_its_form() -> None:
    assert automerge.order_of(order_json(by_class=True)) == BY_CLASS
    for value in (False, None, 1, "true"):
        assert automerge.order_of(order_json(by_class=value)) is None, value


def test_a_hubs_read_errors_asks_this_device_for_nothing_and_only_true_is_its_form() -> None:
    """A hub before ADR-1316 P5 built the facts asks with `read_errors: true` why the read of the facts failed; this
    device reads no facts, so the order is the same without it, and any other value is out of form."""
    assert automerge.order_of(order_json(read_errors=True)) == ORDER
    for value in (False, None, 1, "true"):
        assert automerge.order_of(order_json(read_errors=value)) is None, value


def test_a_merge_without_a_class_in_its_order_posts_no_comment(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The class comes with the hub's order (`Attempt.change_class`, ADR-1316 P5); an order without one, or a class out
    of form, posts nothing."""
    merger = Merger()
    merger.install(monkeypatch)
    env: Any = SimpleNamespace(log=lambda _line: None)
    assert asyncio.run(automerge.report_merge(env, TARGET, BY_CLASS, "none", HEAD)) is False
    assert merger.opened == []
    assert automerge.attempt_of({**FULL, "change_class": "none"}) is None
    assert automerge.attempt_of({**FULL, "change_class": "tests"}) == replace(ATTEMPT, change_class="tests")

    async def body(env: Any) -> None:
        assert await automerge.carry_out(env, TARGET, BY_CLASS, ATTEMPT) == automerge.MERGED
        assert merger.opened == [READING, MERGING]

    with_env(store_dsn, body)


COMMENTING = ("github.comment", ())


def test_a_merge_of_the_classes_reports_itself_on_the_pull_request(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    merger = Merger()
    merger.client.routes[("POST", f"/repos/{REPO}/issues/5/comments")] = {"id": 1}
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        outcome = await automerge.carry_out(env, TARGET, BY_CLASS, replace(ATTEMPT, change_class="tests"))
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
        assert await carried(env) == automerge.MERGED
        assert merger.opened == [READING, MERGING]
        assert [call for call in merger.client.calls if call[0] == "POST"] == []

    with_env(store_dsn, body)


def test_a_comment_that_fails_leaves_the_merge_as_it_is(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    merger = Merger()
    merger.client.routes[("POST", f"/repos/{REPO}/issues/5/comments")] = GitHubError("server_error", status=500)
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        classed = replace(ATTEMPT, change_class="markdown")
        assert await automerge.carry_out(env, TARGET, BY_CLASS, classed) == automerge.MERGED
        assert await rows(env) == [(ATTEMPT_ID, TASK, "merged", None, True, False)]
        assert any("comment_failed" in line for line in env.lines)

    with_env(store_dsn, body)


# --- the owner's rule of 2026-12-14: the facts of a finished pull request, the method, the start and the notice -------

FINISHED = replace(ORDER, finished=True)
RULES_ROUTE = ("GET", f"/repos/{REPO}/rules/branches/develop")
REPO_ROUTE = ("GET", f"/repos/{REPO}")
EVERY_SETTING = {"allow_merge_commit": True, "allow_squash_merge": True, "allow_rebase_merge": True}
HUB_SERIES = (migration_numbers.Series("hub", "src/agent_hub/db/migrations", True),)


def test_an_order_of_the_owners_rule_is_read_and_only_true_is_its_form() -> None:
    assert automerge.order_of(order_json(finished=True)) == FINISHED
    for value in (False, None, 1, "true"):
        assert automerge.order_of(order_json(finished=value)) is None, value


@pytest.mark.parametrize("method", ["merge", "squash"])
def test_an_attempt_names_the_method_the_hub_chose(method: str) -> None:
    raw = {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": key_of(2), "merge_method": method, "head_sha": HEAD}
    assert automerge.attempt_of(raw) == automerge.Attempt(ATTEMPT_ID, key_of(1), key_of(2), method, HEAD)


@pytest.mark.parametrize("method", [..., None, "rebase", "MERGE", 1])
def test_an_attempt_without_a_method_of_the_hub_is_out_of_form(method: Any) -> None:
    """ADR-820: the device chooses no method of its own; an attempt without one is never carried out."""
    raw: dict[str, Any] = {"id": ATTEMPT_ID, "head_key": key_of(1), "facts_key": key_of(2), "head_sha": HEAD}
    if method is not ...:
        raw["merge_method"] = method
    assert automerge.attempt_of(raw) is None
    assert automerge.order_of(order_json(attempt=raw)) is None


def test_the_guard_reader_reports_review_1(monkeypatch: pytest.MonkeyPatch) -> None:
    """`guard_sync` reports the first run it chose (`review1`), `missing` when the review's facts fail."""
    guard_world(monkeypatch)
    api: Any = StubApi()
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG).review1 == "clean"
    guard_world(monkeypatch, collect_comments=RuntimeError("boom"))
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG).review1 == "missing"
    guard_world(monkeypatch, hold=RuntimeError("boom"))
    assert GUARD_SYNC(api, REPO, 5, HEAD, CONFIG).review1 == "clean"  # a hold that does not read keeps the review


def test_a_squash_the_hub_ordered_is_called_as_a_squash(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The merge call takes the hub's method: DFXswiss/agent's ruleset allows only a squash, and a merge commit was
    refused with 405 (#1181, #1196)."""
    merger = Merger()
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await carried(env, attempt=replace(ATTEMPT, merge_method="squash")) == automerge.MERGED
        assert merger.puts() == [{"sha": HEAD, "merge_method": "squash"}]

    with_env(store_dsn, body)


# --- the start of the light checks ------------------------------------------------------------------------------------

DISPATCHES = f"/repos/{REPO}/actions/workflows/ci-after-review-1.yml/dispatches"
HEAD_KEY = ATTEMPT.head_key
START = {"head_key": HEAD_KEY, "head_sha": HEAD, "workflow": "ci-after-review-1.yml"}
"""The hub's order to start the light checks, with the head in the clear (ADR-1316 P5)."""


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
        (ORDER, {**START, "head_sha": None}),  # an order of a hub without the head in the clear
        (ORDER, {**START, "head_sha": "not a sha"}),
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
    moved = {**START, "head_sha": OTHER}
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
    expected = {"event": "no_workflow", "reason": None, "code": None, "head_key": HEAD_KEY, "head_sha": HEAD}
    assert told == [{**expected, "workflow": "ci-after-review-1.yml"}]
    text = automerge.tell_text(told[0], REPO, 5)
    assert text is not None
    assert "no workflow ci-after-review-1.yml" in text
    assert HEAD in text
    # a workflow name out of form is not written into the notice
    assert "of the CI gate" in str(automerge.tell_text({**told[0], "workflow": "../x"}, REPO, 5))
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
    expected = {
        "event": "dispatch_failed",
        "reason": None,
        "head_key": HEAD_KEY,
        "head_sha": HEAD,
        "workflow": "ci-after-review-1.yml",
    }
    assert told == [{**expected, "code": "GitHub 403"}]
    text = automerge.tell_text(told[0], REPO, 5)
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

READY = {"head_key": HEAD_KEY, "head_sha": HEAD}
NODE = "PR_kwDOAbc123"


def readier(monkeypatch: pytest.MonkeyPatch, answer: Any = None, *, refuse: str | None = None, **pull: Any) -> Merger:
    """The merge account's client of a draft whose Ready rule (ADR-1298) passes, or refuses with `refuse`; the rule's
    reads are its own tests' (`test_ready_rule`), here it records the pull request and head it was asked for
    (`Merger.checked`), and the client records the permit each mutation went out under (`FakeClient.permits`)."""
    merger = Merger()
    merger.client.routes[("GET", f"/repos/{REPO}/pulls/5")] = pull_data(**{"draft": True, "node_id": NODE, **pull})
    merger.client.routes[("GRAPHQL", "")] = answer
    merger.install(monkeypatch)

    async def check(_client: Any, repo: str, number: int, found: Any) -> ready_rule.Permit:
        merger.checked.append((repo, number, found["head"]["sha"]))
        if refuse is not None:
            raise ready_rule.Denied(refuse)
        return ready_rule.Permit(found["node_id"], repo, number, ready_rule._SEAL)

    monkeypatch.setattr(ready_rule, "check", check)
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
    # the device's own Ready rule passed for exactly the head it read, and the mutation went out under its permit
    assert merger.checked == [(REPO, 5, HEAD)]
    assert merger.client.permits == [frozenset({NODE, ready_shapes.pull_key(REPO, 5)})]
    assert ready_shapes.PERMIT.get() == frozenset()
    assert app.WANTED[automerge.READY_TYPE] == {**app.META, "pull_requests": "write", "contents": "write"}
    assert any("readied" in line for line in lines)


@pytest.mark.parametrize("code", ["review1_missing", "review2_defects", "review_head_mismatch", "review2_missing"])
def test_the_ready_rule_refuses_the_hubs_order_without_both_reviews_of_the_head(
    monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    """ADR-1298 after the merge of ADR-695's Ready step: the hub's order is no permit. The device runs its own Ready
    rule on the head it read and sends nothing when it refuses; the task is told `ready_refused` with the rule's code,
    not the merge account's rights (`not_ready`)."""
    lines: list[str] = []
    env: Any = SimpleNamespace(log=lines.append)
    merger = readier(monkeypatch, refuse=code)
    told: list[dict[str, Any]] = []
    assert asyncio.run(automerge.ready(env, TARGET, ORDER, READY, told)) is False
    assert merger.checked == [(REPO, 5, HEAD)]
    assert mutations(merger) == []
    assert told == [
        {
            "event": automerge.READY_REFUSED,
            "reason": None,
            "code": f"ready_rule={code}",
            "head_key": HEAD_KEY,
            "head_sha": HEAD,
        }
    ]
    assert any(f"ready_refused session_id={TARGET.session_id} code={code}" in line for line in lines)
    text = automerge.tell_text(told[0], REPO, 5)
    assert text is not None
    assert f"refused it (ready_rule={code}, ADR-1298, ADR-1905)" in text
    assert "A38 guard owns Ready" not in text  # Review 2 of 1dc41ba: withdrawn by ADR-1905
    assert "only a person's Ready ends the hold" in text
    assert HEAD in text
    # without `told` (its default): still nothing sent, the refusal only in the log
    quiet_lines: list[str] = []
    quiet = readier(monkeypatch, refuse=code)
    env = SimpleNamespace(log=quiet_lines.append)
    assert asyncio.run(automerge.ready(env, TARGET, ORDER, READY)) is False
    assert quiet.checked == [(REPO, 5, HEAD)]
    assert mutations(quiet) == []
    assert any(f"ready_refused session_id={TARGET.session_id} code={code}" in line for line in quiet_lines)
    assert not any("readied" in line for line in quiet_lines)


@pytest.mark.parametrize(
    ("order", "wanted"),
    [
        (replace(ORDER, identity_id=None), READY),
        (ORDER, {**READY, "head_key": "short"}),
        (ORDER, {"head_key": HEAD_KEY}),  # an order of a hub without the head in the clear
        (ORDER, {}),
        (ORDER, None),
    ],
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
    moved = {**READY, "head_sha": OTHER}
    merger = readier(monkeypatch)
    assert asyncio.run(automerge.ready(env, TARGET, ORDER, moved)) is False
    assert mutations(merger) == []
    assert merger.checked == []  # the rule is not asked for a head that moved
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
    assert told == [
        {"event": "not_ready", "reason": None, "code": "GitHub 403", "head_key": HEAD_KEY, "head_sha": HEAD}
    ]
    text = automerge.tell_text(told[0], REPO, 5)
    assert text is not None
    assert "failed (GitHub 403), so it is still a draft" in text
    assert HEAD in text
    quiet: list[dict[str, Any]] = []
    readier(monkeypatch, draft=False)
    assert asyncio.run(automerge.ready(env, TARGET, ORDER, READY, quiet)) is False
    readier(monkeypatch)
    moved = {**READY, "head_sha": OTHER}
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
    """The head of the notice is the one the hub names in the clear (ADR-1316 P5: the device reads no head)."""
    text = automerge.tell_text({**tell, "head_key": HEAD_KEY, "head_sha": HEAD}, REPO, 5)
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
    """The source comes with the hub's tell (`guard_source` of its own facts, ADR-1316 P5)."""
    tell = {"event": "waiting", "reason": "guard", "code": None, "head_key": HEAD_KEY, "head_sha": HEAD}
    text = automerge.tell_text({**tell, "guard_source": source}, REPO, 5)
    assert text is not None
    assert f"merge it: {words}." in text


@pytest.mark.parametrize("sha", [None, "not a sha", 5])
def test_an_outcome_whose_tell_names_no_head_is_told_without_it(sha: Any) -> None:
    tell = {"event": "merged", "reason": None, "code": None, "head_key": HEAD_KEY, "head_sha": sha}
    text = automerge.tell_text(tell, REPO, 5)
    assert text is not None
    assert f"The hub merged pull request {REPO}#5 at head {automerge.UNKNOWN_HEAD}:" in text


@pytest.mark.parametrize(
    "tell",
    [None, {"event": "ordered"}, {"event": "waiting", "reason": "draft"}, {"event": "waiting", "reason": None}],
)
def test_a_tell_out_of_form_has_no_notice(tell: Any) -> None:
    assert automerge.tell_text(tell, REPO, 5) is None


@pytest.mark.parametrize("reason", ["read_throttled", "read_failed", "not_tied", "not_core", "not_read_yet"])
def test_a_reason_without_facts_hands_no_notice(reason: str) -> None:
    """ADR-1316 P5 (Review 1 of #1319): no device writes a notice of a reason without facts - the hub shows it with
    the link and its own notice tells the session; the device has no text for it."""
    tell: dict[str, Any] = {
        "event": "waiting",
        "reason": reason,
        "code": None,
        "head_key": None,
        "head_sha": None,
        "detail": {},
    }
    assert automerge.tell_text(tell, REPO, 5) is None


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
        automerge.READY_REFUSED,
    }
