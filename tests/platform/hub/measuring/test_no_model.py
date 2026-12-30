"""A measuring run needs no model (ADR-2852): it ends while every model provider is down. No module of its path, from
the start to the pull request, reaches one that starts a session or an agent, asks a model or reads a subscription."""

from __future__ import annotations

import ast
import json
from importlib.util import find_spec
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

import agent_hub.measuring
from agent_hub.measuring import writer as results
from tests.platform.hub.dfx_app import support as app
from tests.platform.hub.measuring import support
from tests.platform.hub.measuring.test_publish import ORG, Scene, files, result

MODEL = (
    "model",
    "subscription",
    "llm",
    "prompt",
    "subagent",
    "orchestrat",
    "claude",
    "codex",
    "quota",
    "coordinator.jobs",
)
"""Parts of the names of the modules that lead to a model or to a session that needs one."""
OWN = "agent_hub.measuring"


def imports(module: str) -> set[str]:
    """The modules of the hub this one names in an import, also inside a function."""
    spec = find_spec(module)
    assert spec is not None, module
    assert spec.origin is not None, module
    found = set()
    for node in ast.walk(ast.parse(Path(spec.origin).read_text("utf-8"))):
        if isinstance(node, ast.Import):
            found |= {name.name for name in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module is not None and node.level == 0:
            found |= {node.module, *(f"{node.module}.{name.name}" for name in node.names)}
    return {name for name in found if name.startswith("agent_")}


def test_no_module_of_a_measuring_run_names_a_model_or_a_session() -> None:
    folder = Path(agent_hub.measuring.__path__[0])
    modules = [f"{OWN}.{path.stem}" for path in folder.glob("*.py") if path.stem != "__init__"]
    assert {f"{OWN}.{name}" for name in ("plan", "place", "orders", "publish", "writer", "sources", "text")} <= set(
        modules
    )
    named = {(module, name) for module in modules for name in imports(module)}
    assert not {pair for pair in named if any(part in pair[1] for part in MODEL)}


class Answers(app.GitHub):
    """GitHub behind the real provider of the App: the measured repository for what the installation reaches."""

    def __init__(self, repository: support.GitHub) -> None:
        owner, name = support.CORE.split("/")
        installation = app.installation_of(app.INSTALLATION, owner, app.ACCOUNT_ID, app.FULL)
        super().__init__(installation=installation, selected=frozenset({name}))
        self.repository = repository

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.github.com"
        if not request.url.path.startswith("/repos/"):
            return super().handler(request)
        sent = json.loads(request.content) if request.content else None
        found = self.repository.request(request.method, request.url.path, json=sent, params=dict(request.url.params))
        return httpx.Response(found.status, json=found.data)


class Reach:
    known = True

    def permits(self, org: str, repo: str) -> bool:
        return (org, repo) == (str(ORG), support.CORE)


def test_a_run_ends_while_nothing_but_github_answers(
    writer: psycopg.Connection[Any], hub_pool: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From the start to the pull request with the hub's own writer and the App's scoped client: every other request
    fails, as while every model provider is down, and the organization has no session."""

    def down(*_args: Any) -> Any:
        raise AssertionError("a request to somebody else")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", down)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", down)
    github = support.GitHub(files(red="pass"))
    bindings = app.Bindings({(str(ORG), app.APP_ID): app.OURS})
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    provider = app.provider(Answers(github), key, tenant=str(ORG), binding=bindings)
    held = results.ResultWriter(source=lambda: provider, scope=Reach)  # type: ignore[arg-type]
    monkeypatch.setattr(results, "WRITER", [held])
    scene = Scene(writer, hub_pool, github)
    run = scene.run(result("red", "fail", "pass"))
    github.refused["POST pulls"] = 502  # GitHub fails after the commit and the branch: the next pass goes on from there
    assert (scene.publish(), scene.state(run)[0], github.pulls) == (0, "publishing", [])
    assert scene.publish() == 1
    assert scene.state(run)[:3] == ("done", None, 7)
    assert (len(github.pulls), github.writes.count("POST git/commits")) == (1, 1)
    assert writer.execute("SELECT count(*) FROM hub.session").fetchone() == (0,)


def test_the_text_and_the_commit_are_the_same_for_the_same_run() -> None:
    """Made from a template: the words of the pull request depend on the facts of the run alone."""
    source = (Path(agent_hub.measuring.__path__[0]) / "text.py").read_text("utf-8")
    assert imports(f"{OWN}.text") == {OWN, f"{OWN}.rules"}  # the names and the bounds of the run
    assert "random" not in source
    assert "now(" not in source
