"""U-RUN-github (ADR-2032 pull request B): the checks around `github.update_pull_request` and `github.comment` take the
pull request's facts from the hub (`agent_runner.github.hubpull.facts`) and send no read of it to GitHub while the hub
keeps them fresh; with stale or unkept facts, a field the hub keeps none of, a release pull request, an older hub or the
switch `hub_pull_facts` off (`400`) and a hub out of reach they read GitHub exactly as before. Against the GitHub
double and a real PostgreSQL, and with recording clients where only the decision matters."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import comments, hubpull, text_gate
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..credentials.kit import Env
from .conftest import REPO, GitHub
from .test_executors import execute, precheck_request, with_env
from .test_hubpull import SESSION, Hub, context_for
from .test_pull_update import MAY_LABEL
from .test_review_once import HEAD, checked, review_body

PULL = f"/repos/{REPO}/pulls/1"
NOW = "2026-12-23T10:00:00.000Z"
FACTS = {
    "number": 1,
    "title": "01a2a2dd - Fewer GitHub requests",
    "state": "open",
    "draft": True,
    "labels": ["bug"],
    "author": "someone",
    "node_id": "PR_kwDO1",
    "head": {"ref": "feature", "sha": HEAD},
    "base": "main",
    "changed_files": 2,
    "release": False,
    "default_branch": "main",
    "as_of": NOW,
}
NOT_HELD = [
    {"kept": False, "reason": "stale"},
    {"kept": False, "reason": "written"},  # the hub may not have read the task's own write yet
    {"kept": True, "facts": {**FACTS, "release": True}},  # GitHub decides a release pull request
    {"kept": True, "facts": {**FACTS, "default_branch": None}},
    {"kept": True, "facts": {**FACTS, "number": 2}},
    {"kept": True, "pull": {}},  # the brief answer of a hub that ignored the query
    HubRefusal(400, "request_invalid"),  # the switch off, or a hub of before the query
    HubRefusal(404, "not_found"),  # a hub of before the route
    HubTransportError("unreachable"),
]


def use(monkeypatch: pytest.MonkeyPatch, answer: Any) -> Hub:
    hub = Hub(answer)
    monkeypatch.setattr(hubpull, "runtime", lambda _context: SimpleNamespace(client=hub))
    return hub


class Client:
    """A GitHub client that records its reads and answers the pull request of `pull`."""

    def __init__(self, pull: dict[str, Any]) -> None:
        self.pull = pull
        self.calls: list[str] = []

    async def request(self, method: str, path: str, **_kw: Any) -> Any:
        self.calls.append(f"{method} {path}")
        return SimpleNamespace(data=self.pull, status=200)


# --- the shape -------------------------------------------------------------------------------------------------------


def test_the_hub_s_facts_in_the_shape_of_github_s_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """The asking operation is named in the query; a merged pull request is GitHub's `closed` with `merged` true, and a
    field the caller needs that the hub keeps none of sends it to GitHub."""
    holder = SimpleNamespace(context=None, session=SimpleNamespace(id=SESSION), operation=SimpleNamespace(id="op"))
    hub = use(monkeypatch, {"kept": True, "facts": FACTS})
    found = asyncio.run(hubpull.facts(holder, REPO, 1, ("node_id", "changed_files")))
    assert hub.calls == [f"GET /v1/device/core-pulls/{REPO}/1?session={SESSION}&operation=op"]
    assert found == {
        "number": 1,
        "title": FACTS["title"],
        "state": "open",
        "merged": False,
        "draft": True,
        "labels": [{"name": "bug"}],
        "head": {"ref": "feature", "sha": HEAD},
        "base": {"ref": "main", "repo": {"default_branch": "main"}},
        "user": {"login": "someone"},
        "html_url": f"https://github.com/{REPO}/pull/1",
        "node_id": "PR_kwDO1",
        "changed_files": 2,
    }
    use(monkeypatch, {"kept": True, "facts": {**FACTS, "state": "merged", "node_id": None, "changed_files": None}})
    merged = asyncio.run(hubpull.facts(holder, REPO, 1))
    assert merged is not None
    assert (merged["state"], merged["merged"], "node_id" in merged, "changed_files" in merged) == (
        "closed",
        True,
        False,
        False,
    )
    assert asyncio.run(hubpull.facts(holder, REPO, 1, ("node_id",))) is None


@pytest.mark.parametrize("answer", NOT_HELD)
def test_what_the_hub_does_not_hold_is_read_at_github(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    holder = SimpleNamespace(context=None, session=SimpleNamespace(id=SESSION), operation=SimpleNamespace(id="op"))
    use(monkeypatch, answer)
    assert asyncio.run(hubpull.facts(holder, REPO, 1)) is None


# --- github.update_pull_request: the pre-check's text gate and the executor --------------------------------------


def test_the_text_gate_reads_the_pull_request_from_the_hub(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-037: the base, the release flag and the count of changed files of the text rule come from the hub; without the
    count (or with the switch off) GitHub answers; the Ready target (`need` None) always reads GitHub."""

    async def body(env: Env) -> None:
        request = precheck_request(env, "github.update_pull_request", {"repo": REPO, "number": 1, "body": "x"})
        client = Client({"number": 1})
        use(monkeypatch, {"kept": True, "facts": FACTS})
        found = await text_gate._pull_of(client, request, ("changed_files",))  # type: ignore[arg-type]
        assert found is not None
        assert (found["base"]["ref"], found["changed_files"], client.calls) == ("main", 2, [])
        use(monkeypatch, {"kept": True, "facts": {**FACTS, "changed_files": None}})
        assert await text_gate._pull_of(client, request, ("changed_files",)) == {"number": 1}  # type: ignore[arg-type]
        use(monkeypatch, HubRefusal(400, "request_invalid"))
        assert await text_gate._pull_of(client, request, ()) == {"number": 1}  # type: ignore[arg-type]
        hub = use(monkeypatch, {"kept": True, "facts": FACTS})
        assert await text_gate._pull_of(client, request) == {"number": 1}  # type: ignore[arg-type]
        assert hub.calls == []
        assert client.calls == [f"GET {PULL}"] * 3

    with_env(store_dsn, github, body)


def test_an_update_with_fresh_facts_reads_the_pull_request_nowhere_at_github(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-062 twice: the facts stand in for step 1, and the writes' own answers for step 5."""
    use(monkeypatch, {"kept": True, "facts": FACTS})

    async def body(env: Env) -> None:
        params = {"repo": REPO, "number": 1, "title": "Fix the login", "labels": ["bug", "ui"]}
        result = await execute(env, "github.update_pull_request", params, data=MAY_LABEL)
        assert (result["title"], result["labels"], result["state"]) == ("Fix the login", ["bug", "ui"], "open")
        assert github.journal() == [f"PATCH {PULL}", f"PATCH /repos/{REPO}/issues/1"]

    with_env(store_dsn, github, body)


@pytest.mark.parametrize("answer", [{"kept": False, "reason": "written"}, HubRefusal(400, "request_invalid")])
def test_an_update_without_fresh_facts_reads_github_as_before(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    use(monkeypatch, answer)

    async def body(env: Env) -> None:
        params = {"repo": REPO, "number": 1, "title": "Fix the login"}
        result = await execute(env, "github.update_pull_request", params)
        assert result["title"] == "Fix the login"
        assert github.journal() == [f"GET {PULL}", f"PATCH {PULL}", f"GET {PULL}"]

    with_env(store_dsn, github, body)


def test_a_draft_change_without_the_node_id_reads_github(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`draft` true needs the node ID for the mutation: facts without it send step 1 and step 5 to GitHub."""
    use(monkeypatch, {"kept": True, "facts": {**FACTS, "draft": False, "node_id": None}})

    async def body(env: Env) -> None:
        drafted = await execute(env, "github.update_pull_request", {"repo": REPO, "number": 1, "draft": True})
        assert drafted["draft"] is True
        assert github.journal() == [f"GET {PULL}", "POST /graphql", f"GET {PULL}"]

    with_env(store_dsn, github, body)


# --- github.comment: the label `ci` before a defect-free Review 1 -----------------------------------------------


def test_the_label_decision_of_a_review_1_takes_the_hub_s_facts(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-050: draft, state, labels and head of the decision come from the hub; without its facts GitHub answers."""

    async def body(env: Env) -> None:
        ctx = context_for(env, {})
        client = Client({"draft": True, "state": "open", "labels": [{"name": "ci"}], "head": {"sha": HEAD}})

        async def wanted() -> bool:
            return await comments.label_wanted(client, REPO, 1, checked(), review_body(), ctx=ctx)  # type: ignore[arg-type]

        use(monkeypatch, {"kept": True, "facts": FACTS})
        assert (await wanted(), client.calls) == (True, [])
        use(monkeypatch, {"kept": True, "facts": {**FACTS, "labels": ["CI"]}})
        assert (await wanted(), client.calls) == (False, [])
        use(monkeypatch, {"kept": False, "reason": "stale"})  # GitHub answers: ci is there
        assert (await wanted(), client.calls) == (False, [f"GET {PULL}"])

    with_env(store_dsn, github, body)
