"""ADR-695 section 10: what is left of auto-merge on the watching device (`agent_runner.github.automerge`) - it reads
the hub's order, reports and settles the outcome of an attempt a hub before WP-29a ordered, and carries out the hub's
`dispatch` and `ready` orders; it merges nothing since WP-29a (RG-04), the hub's merge executor merges. GitHub is a
recorded fake client (`FakeClient`): every answer form is simulated and every request sent is asserted; the attempts
are kept in the real store (PostgreSQL)."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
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
    migration_numbers,
    ops,
    pull_update,
    quota,
    ready_rule,
    ready_shapes,
    review2_decision,
    review_rule,
)
from agent_runner.github.a38 import Transient
from agent_runner.github.client import GitHubError
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.settings import WorkgroupSettings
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
"""The guard's readers themselves (`guard_world` replaces what they read)."""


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


# --- GitHub's answers of the device's facts read before ADR-1316 P5 (`rules.device_original`), for
# `tests/platform/hub/automerge/test_production_defects.py` -----------------------------------------------------------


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


AUTHOR_ID = 3
"""The pull request's author (`AUTHORED`, `routes`)."""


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
NAMES = (frozenset({"staging", "main"}), frozenset({"develop", "staging", "main"}))
"""The release branches the hub sends (`limits.release_bases`, `limits.release_heads`)."""


def facts_read(
    client: Any,
    order: automerge.Order = ORDER,
    settings: WorkgroupSettings = SETTINGS,
    gate: Any = None,
    names: Any = NAMES,
) -> Any:
    """The facts as the device read them before ADR-1316 P5 (`rules.device_original.read_facts`), for
    `test_production_defects.py`."""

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


APPROVAL_APP = 6080269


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
CONFIG_ROUTE = ("GET", f"/repos/{REPO}/contents/.github/pr-guard.json")


def fake(routes: dict[tuple[str, str], Any] | None = None) -> Any:
    """A `FakeClient` where a `GitHubClient` is asked for."""
    return FakeClient(routes)


def test_the_trusted_file_reads_or_fails_in_its_form() -> None:
    """`trusted_config`: the file of the default branch, `{}` without one, `Unread` for an answer without content or a
    file out of form, and any other failure of GitHub raised. Since WP-29a no attempt of the device reads it, and since
    #2106 no module of `src` calls it; only the frozen light-check rule `checks_rule_original` of the hub's parity tests
    does (its removal is a follow-up)."""

    async def body() -> None:
        assert await automerge.trusted_config(fake({CONFIG_ROUTE: contents(CONFIG)}), REPO, "main") == CONFIG
        assert await automerge.trusted_config(fake(), REPO, "main") == {}
        with pytest.raises(automerge.Unread):
            await automerge.trusted_config(fake({CONFIG_ROUTE: {"type": "dir"}}), REPO, "main")
        with pytest.raises(automerge.Unread):
            await automerge.trusted_config(fake({CONFIG_ROUTE: {"content": "bm90IGpzb24="}}), REPO, "main")
        refused = GitHubError("forbidden", status=403)
        with pytest.raises(GitHubError):
            await automerge.trusted_config(fake({CONFIG_ROUTE: refused}), REPO, "main")

    asyncio.run(body())


def test_the_lifecycle_requires_its_conditional_workflows_by_base_or_label() -> None:
    assert automerge.required_lifecycle(CONFIG, "develop", frozenset()) == ((), ())
    assert automerge.required_lifecycle(REQUIRING, "develop", frozenset()) == ((CI,), ("Test",))
    both = ((CI, E2E), ("Test", "E2E"))
    assert automerge.required_lifecycle(REQUIRING, "release", frozenset()) == both
    assert automerge.required_lifecycle(REQUIRING, "develop", frozenset({"e2e"})) == both
    # the newest run decides, also when GitHub lists an older one after it
    newer, older = {"order": 2}, {"order": 1}
    assert automerge._newest([newer, older]) is newer


def test_the_branches_and_labels_of_a_pull_request() -> None:
    """`_branches` takes the default branch from the pull request, else from the repository, and refuses a pull
    request whose branches do not read; `_labels` reads only names in their form."""
    unnamed = pull_data(base={"ref": "develop", "repo": {"full_name": REPO}})

    async def body() -> None:
        assert await automerge._branches(fake(), REPO, pull_data()) == ("develop", "main")
        repository = fake({("GET", f"/repos/{REPO}"): {"default_branch": "trunk"}})
        assert await automerge._branches(repository, REPO, unnamed) == ("develop", "trunk")
        with pytest.raises(GitHubError):
            await automerge._branches(fake({("GET", f"/repos/{REPO}"): {}}), REPO, unnamed)

    asyncio.run(body())
    assert automerge._labels(pull_data(labels=[{"name": "ci"}, {"name": 5}])) == frozenset({"ci"})
    assert automerge._labels(pull_data(labels=None)) == frozenset()


def wf(
    path: str = CI,
    conclusion: str | None = "success",
    status_word: str = "completed",
    *,
    at: str | None = "2026-12-11T10:00:00Z",
    ident: Any = 1,
    links: Any = None,
) -> dict[str, Any]:
    """A workflow run of `GET /actions/runs` (`test_production_defects.py`)."""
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


# --- the guard's readers --------------------------------------------------------------------------------------------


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
    model does not count - `missing`, also for a one-review opener. A base it names none for takes any. Since ADR-1882
    the base also names a preferred model, so the hub's decision of the model is held as the device took it
    (`review2_decision`); without one the policy names no model on the device."""
    monkeypatch.setattr(review2_decision, "_HELD", [{"develop": "claude-fable-5-2"}])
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


# --- the device's records of attempts before WP-29a -----------------------------------------------------------------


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
"""The pull request's author (`user`)."""
REVIEWER_ONE = 41
REVIEWER_TWO = 42
"""The posters of the counted Review 1 and Review 2 comments (`Merger.reviews`)."""


def reviewed(poster: Any) -> dict[str, Any]:
    """A counted review comment as the guard's selection names it (`review_rule.Reviews.first`, `second`)."""
    return {"id": 7000 + (poster if type(poster) is int else 0), "user": {"id": poster, "login": f"r{poster}"}}


def read_as(head: str = HEAD, base: str = "develop", **changes: Any) -> dict[str, Any]:
    """The pull request as the merge account's client reads it (`dispatch`, `ready`, `merged_now`)."""
    return pull_data(
        **{
            "head": {"sha": head, "ref": "feature-x", "repo": {"full_name": REPO}},
            "base": {"ref": base, "repo": {"full_name": REPO, "default_branch": "main"}},
            "user": AUTHORED,
            **changes,
        }
    )


READING = (ops.READ_CONTENTS, automerge.READS)
"""The merge account's client that reads the pull request to settle an outcome (`merged_now`)."""


class Merger:
    """The merge account's client (`merger_client`) as a recorded fake: every client it opens and every call. GitHub
    would accept a merge (`PUT .../merge`), so `puts` shows that the device sends none (WP-29a)."""

    def __init__(self, answer: Any = None, settings: WorkgroupSettings = SETTINGS) -> None:
        self.client = FakeClient(
            {
                ("PUT", f"/repos/{REPO}/pulls/5/merge"): answer or {"merged": True, "sha": MERGE},
                ("GET", f"/repos/{REPO}/pulls/5"): read_as(),
            }
        )
        self.settings = settings
        # the Review 1 and Review 2 comments the guard counts for the head (`review_rule.facts`), which the Ready rule
        # reads
        self.reviews = review_rule.Reviews("ok", "clean", reviewed(REVIEWER_ONE), reviewed(REVIEWER_TWO))
        self.reviewed: list[tuple[str, int, str, Any]] = []
        self.opened: list[tuple[str, tuple[str, ...]]] = []
        self.scopes: list[frozenset[str]] = []  # the reading scope (`app.READING`) each client is opened in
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

        async def facts(github: Any, repo: str, number: int, head: str, need: Any) -> review_rule.Reviews:
            assert github is self.client
            self.reviewed.append((repo, number, head, need))
            if isinstance(self.reviews, BaseException):
                raise self.reviews
            return self.reviews

        monkeypatch.setattr(automerge, "merger_client", merger_client)
        monkeypatch.setattr(review_rule, "facts", facts)

    def puts(self) -> list[Any]:
        return [body for method, _path, body in self.client.calls if method == "PUT"]


BEGUN = (
    "INSERT INTO runner.auto_merge_attempt (id, task_id, wg_id, epoch, tag, head_key, head_sha)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING RETURNING id"
)
"""A row as a device before WP-29a wrote it when it began an attempt (its outcome still open)."""


async def begun(env: Any, target: Any, attempt: automerge.Attempt) -> bool:
    """The row of an attempt a device before WP-29a began (RG-04): the device never begins one any more, but such a row
    may still lie in its store after the update and is settled and reported as before."""
    row = (attempt.id, target.task_id, target.wg_id, target.epoch, target.tag, attempt.head_key, attempt.head_sha)
    async with env.transaction() as conn:
        cur = await conn.execute(BEGUN, row)
        return await cur.fetchone() is not None


def test_an_outcome_is_reported_until_the_hub_took_it_and_survives_a_restart(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    merger = Merger()
    merger.install(monkeypatch)
    other = automerge.Target(WG, 1, "u" * 43, TASK, SESSION, REPO, 6, KEYS)

    async def body(env: Any) -> None:
        assert await automerge.outcome_of(env, TARGET, ORDER) is None
        assert await begun(env, TARGET, ATTEMPT)
        await automerge.finish(env, ATTEMPT_ID, automerge.MERGED, None)
        second = replace(ATTEMPT, id=str(uuid7()))
        assert await begun(env, TARGET, second)
        await automerge.finish(env, second.id, automerge.OUTDATED, None)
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
        assert merger.puts() == []

    with_env(store_dsn, body)
    with_env(store_dsn, _restarted)  # a new pool on the same store: a restart


async def _restarted(env: Any) -> None:
    """A daemon that starts again holds the same store: the reported rows stay reported."""
    assert await automerge.outcome_of(env, TARGET, ORDER) is None
    assert [row[5] for row in await rows(env)] == [True, True]


@pytest.mark.parametrize(("merged", "expected"), [(True, "merged"), (False, "outdated")])
def test_an_attempt_the_daemon_stopped_in_is_settled_by_the_pull_request(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, merged: bool, expected: str
) -> None:
    """The daemon stopped between the row and its outcome: whether the merge happened is read from GitHub."""
    merger = Merger()
    merger.client.routes[("GET", f"/repos/{REPO}/pulls/5")] = pull_data(merged=merged)
    merger.install(monkeypatch)

    async def body(env: Any) -> None:
        assert await begun(env, TARGET, ATTEMPT)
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
        assert await begun(env, TARGET, ATTEMPT)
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
            assert await begun(env, TARGET, ATTEMPT)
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
        await begun(env, TARGET, ATTEMPT)
        assert await automerge.outcome_of(env, TARGET, ORDER) is None
        assert (await rows(env))[0][2] is None

    with_env(store_dsn, body)


def test_the_report_item_records_an_ordered_attempt_outdated_and_never_merges(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RG-04 (WP-29a, ADR-1932): only the hub's merge executor merges. An attempt an older hub still orders is recorded
    `outdated` like a pending one the device never began - no client opened, no GitHub read or write - and reported
    until the hub took it; ADR-1316 P5: the device reads no facts either."""
    merger = Merger()
    merger.install(monkeypatch)
    raw = order_json(attempt=FULL)

    async def body(env: Any) -> None:
        found = await automerge.item(env, TARGET, raw)
        assert found == {"facts": None, "attempt": {"id": ATTEMPT_ID, "outcome": "outdated", "code": None}}
        assert (merger.puts(), merger.opened, merger.client.calls) == ([], [], [])
        again = await automerge.item(env, TARGET, raw)
        assert again["attempt"] == found["attempt"]  # not taken by the hub yet: reported again, written once
        assert [row[:5] for row in await rows(env)] == [(ATTEMPT_ID, TASK, "outdated", None, True)]
        broken = await automerge.item(env, TARGET, {**raw, "checks": "e2e"})
        assert broken == {"facts": None, "attempt": found["attempt"]}  # no order: nothing recorded anew
        assert await automerge.item(env, TARGET, order_json()) == {"facts": None, "attempt": found["attempt"]}
        assert (merger.puts(), merger.opened) == ([], [])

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
        assert await begun(env, TARGET, ATTEMPT)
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
    keeps a later full order of the same ID from being carried out or merged."""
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
        assert [row[2] for row in await rows(env)] == ["outdated"]  # the row stays as it was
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
        assert await begun(env, TARGET, ATTEMPT)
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
        async with automerge.merger_client(env, TARGET, ORDER, automerge.DISPATCH_TYPE) as (client, settings):
            assert client is SENTINEL
            assert settings is SETTINGS
        async with automerge.merger_client(env, TARGET, ORDER, ops.READ_CONTENTS, automerge.READS) as _found:
            pass
        assert opened == [
            (automerge.DISPATCH_TYPE, {"repo": REPO}, {"github_identity": IDENTITY}, frozenset()),
            (ops.READ_CONTENTS, {"repo": REPO}, {"github_identity": IDENTITY}, frozenset(automerge.READS)),
        ]
        scope["data"] = None
        with pytest.raises(ops.NotConnected):
            await automerge.merger_client(env, TARGET, ORDER, automerge.DISPATCH_TYPE).__aenter__()
        scope["value"] = None
        with pytest.raises(ops.NotConnected):
            await automerge.merger_client(env, TARGET, ORDER, automerge.DISPATCH_TYPE).__aenter__()
        assert len(opened) == 2

    asyncio.run(body())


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


# --- the owner's rule of 2026-12-14: the facts of a finished pull request, the method, the start and the notice -------

FINISHED = replace(ORDER, finished=True)
# GitHub's answers `test_production_defects.py` adds to `routes`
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


def _lanes(merger: Merger) -> list[tuple[tuple[str, str | None], str]]:
    """Record the caller and the lane of every REST request of the merger's client (`quota.CALLER`, `quota.lane_of`)."""
    seen: list[tuple[tuple[str, str | None], str]] = []
    original = merger.client.request

    async def recording(method: str, path: str, **kwargs: Any) -> Any:
        caller = quota.CALLER.get()
        seen.append((caller, quota.lane_of(method, caller[0])))
        return await original(method, path, **kwargs)

    merger.client.request = recording  # type: ignore[method-assign]
    return seen


@pytest.mark.parametrize("failing", [False, True])
def test_the_hubs_ready_and_dispatch_orders_read_in_the_write_lane(
    monkeypatch: pytest.MonkeyPatch, failing: bool
) -> None:
    """Incident of 2026-12-22: the device carried out the hub's orders under the caller `other`, so their reads of the
    head and the draft were in the read lane, were held for the quota, and the order of the head was lost. Red on the
    old state: the caller is `("other", None)` and the lane `read`. The caller is the one of the step again after the
    order, also after a failed read."""
    pulls = f"/repos/{REPO}/pulls/5"
    for carry, wanted, kind, made in (
        (automerge.ready, READY, automerge.READY_TYPE, readier),
        (automerge.dispatch, START, automerge.DISPATCH_TYPE, dispatcher),
    ):
        merger = made(monkeypatch)
        if failing:
            # a 503 as the client classifies it (`client.KINDS` is closed; `unavailable` is none of its kinds)
            merger.client.routes[("GET", pulls)] = GitHubError("server_error", status=503, retryable=True)
        seen = _lanes(merger)
        env: Any = SimpleNamespace(log=lambda _line: None)

        async def body(carry: Any = carry, wanted: Any = wanted, env: Any = env) -> tuple[bool, tuple[str, str | None]]:
            done = await carry(env, TARGET, ORDER, wanted)
            return done, quota.CALLER.get()

        done, after = asyncio.run(body())
        assert done is not failing, kind
        assert seen, kind
        assert seen[0] == ((kind, TARGET.session_id), "write"), kind
        assert after == ("other", None), kind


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
        ({"event": "refused", "reason": "refused", "code": "rights_denied"}, "or the hub's merge executor"),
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
