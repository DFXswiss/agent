"""U-HUB-github-calls (ADR-2032 package S0): every exit of the hub to GitHub is counted.

The plan's inventory of the hub (`docs/platform/github-request-inventory/hub.md` section 1) names the exits E1 to E9.
This file fails on an exit without a count, in three ways:

- every `httpx` client of `src/agent_hub` is built on a counted transport (`github_calls.transport`,
  `github_calls.async_transport`), unless it is one of the named clients of other services (`OTHER_SERVICES`), and no
  other HTTP library is imported there;
- the files of E1 to E5 in the inventory are exactly the files with a counted client, each with its own exit, and E6
  (`prflow/live.py`) has no client of its own;
- each of E1 to E5, driven once through its exit function against a double, adds exactly one request to its exit.

E7 to E9 (the legacy hub's person token, the platform CLI's commands) run outside the hub process and spend no budget
of the platform (plan section 6.1); they are not counted, and `src/agent_core` and `src/agent_platform` are not
scanned.
"""

from __future__ import annotations

import ast
import asyncio
import re
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub import github_access, github_calls
from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app.provider import DfxAppCredentials, DfxAppProvider
from agent_hub.http import timing
from agent_hub.merging.github_writer import AppWriter
from agent_hub.merging.policy import Pinned
from agent_hub.pulls.github_app import AppCredentials, GitHubApp
from agent_hub.release import facts
from tests.platform.hub.dfx_app import support

ROOT = Path(__file__).resolve().parents[3]
HUB = ROOT / "src" / "agent_hub"
INVENTORY = ROOT / "docs" / "platform" / "github-request-inventory" / "hub.md"
OTHER_SERVICES = {
    "loki/client.py": "the log store (Loki), ADR-1191",
    "push/sender.py": "web push to browsers",
    "platform/cli.py": "the hub's own API, the operator's command line",
}
"""The `httpx` clients of `src/agent_hub` that never talk to GitHub, with the service they talk to."""
EXIT_OF = {
    "E1": github_calls.READER,
    "E2": github_calls.DFX_APP,
    "E3": github_calls.INSTALLATION,
    "E4": github_calls.MERGE_WRITER,
    "E5": github_calls.RELEASE_FACTS,
}
"""The counted exits of the inventory; E6 has no client of its own (module docstring)."""
CONSTANT_OF = {
    github_calls.READER: "READER",
    github_calls.DFX_APP: "DFX_APP",
    github_calls.INSTALLATION: "INSTALLATION",
    github_calls.MERGE_WRITER: "MERGE_WRITER",
    github_calls.RELEASE_FACTS: "RELEASE_FACTS",
}
OTHER_LIBRARIES = ("aiohttp", "requests", "urllib.request", "http.client", "pycurl", "urllib3")
_ROW_RE = re.compile(r"^\| (E\d) \| `src/agent_hub/([^`]+)` \|", re.MULTILINE)


def _clients(tree: ast.AST) -> list[ast.Call]:
    """Every `httpx.Client(...)` and `httpx.AsyncClient(...)` of a module."""
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("Client", "AsyncClient")
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "httpx"
    ]


def _counted_exit(client: ast.Call) -> str | None:
    """The exit constant a client's transport is counted under (`github_calls.READER`, ...), None when it is not."""
    for keyword in client.keywords:
        value = keyword.value
        if (
            keyword.arg == "transport"
            and isinstance(value, ast.Call)
            and isinstance(value.func, ast.Attribute)
            and value.func.attr in ("transport", "async_transport")
            and isinstance(value.func.value, ast.Name)
            and value.func.value.id == "github_calls"
            and value.args
            and isinstance(value.args[0], ast.Attribute)
        ):
            return value.args[0].attr
    return None


def _modules() -> Iterator[tuple[str, ast.Module]]:
    for path in sorted(HUB.rglob("*.py")):
        yield path.relative_to(HUB).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def test_every_http_client_of_the_hub_is_counted_or_talks_to_another_service() -> None:
    counted: dict[str, set[str]] = {}
    uncounted: list[str] = []
    for name, tree in _modules():
        for client in _clients(tree):
            found = _counted_exit(client)
            if found is not None:
                counted.setdefault(name, set()).add(found)
            elif name not in OTHER_SERVICES:
                uncounted.append(f"{name}:{client.lineno}")
    assert uncounted == [], "an httpx client of the hub that is not counted (agent_hub.github_calls)"
    rows = _ROW_RE.findall(INVENTORY.read_text(encoding="utf-8"))
    assert [row for row, _name in rows] == ["E1", "E2", "E3", "E4", "E5", "E6"]  # E7 to E9 are outside the hub
    assert dict(rows)["E6"] == "prflow/live.py"
    assert counted == {name: {CONSTANT_OF[EXIT_OF[row]]} for row, name in rows if row in EXIT_OF}


def test_the_live_writer_of_e6_has_no_client_of_its_own() -> None:
    tree = ast.parse((HUB / "prflow" / "live.py").read_text(encoding="utf-8"))
    assert _clients(tree) == []


def test_no_other_http_library_is_imported_by_the_hub() -> None:
    found = []
    for name, tree in _modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found += [f"{name}: {alias.name}" for alias in node.names if alias.name.startswith(OTHER_LIBRARIES)]
            elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith(OTHER_LIBRARIES):
                found.append(f"{name}: {node.module}")
    assert found == []


@pytest.fixture
def job() -> Iterator[None]:
    token = timing.CURRENT.set(timing.Owner("", "exits", kind="job"))
    yield
    timing.CURRENT.reset(token)


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _added(before: Mapping[tuple[str, str, str, str, str], int]) -> dict[tuple[str, str, str, str, str], int]:
    after = github_calls.CALLS.snapshot()
    return {k: v - before.get(k, 0) for k, v in after.items() if v != before.get(k, 0) and k[1] == "job exits"}


def _answering(status: int, body: Any = None) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _request: httpx.Response(status, json={} if body is None else body))


class Tokens:
    """A token source of one organization (`merging.policy.TokenSource`)."""

    def ready(self) -> bool:
        return True

    def organizations(self) -> frozenset[str]:
        return frozenset({"o"})

    def token(self, repo: str, permissions: Mapping[str, str], *, org: str) -> str:
        return "t0ken"

    def drop(self, repo: str, permissions: Mapping[str, str], token: str, *, org: str) -> None:
        return None


def test_e1_the_reader_app_counts_its_request(job: None, key: rsa.RSAPrivateKey) -> None:
    before = github_calls.CALLS.snapshot()
    app = GitHubApp(AppCredentials(42, 77, key), transport=_answering(200, {"data": {}}))
    status, _headers, _body = asyncio.run(app._send("/graphql", "Bearer x", {"query": "q"}))
    assert status == 200
    assert _added(before) == {("reader", "job exits", "POST /graphql", "counted", "ok"): 1}


def test_e2_the_dfx_app_provider_counts_its_request(job: None, key: rsa.RSAPrivateKey) -> None:
    before = github_calls.CALLS.snapshot()
    provider = DfxAppProvider(
        DfxAppCredentials(support.INSTALLATION, key),
        identity_file.load(),
        tenant=support.TENANT,
        origin=support.PRD,
        binding=support.Bindings(),
        transport=_answering(401),
        clock=time.time,
    )
    status, _headers, _body = provider._exchange("GET", "/app", {"Authorization": "Bearer x"}, None, None)
    assert status == 401
    assert _added(before) == {("dfx_app", "job exits", "GET /app", "counted", "unauthorized"): 1}


def test_e3_the_installation_s_own_client_counts_its_request(job: None, key: rsa.RSAPrivateKey) -> None:
    before = github_calls.CALLS.snapshot()
    installation = github_access.Installation("org", AppCredentials(42, 77, key), "https://api.github.test")
    assert github_access.InstalledRepositories(installation, transport=_answering(401))() is None
    minted = ("installation", "job exits", "POST /app/installations/*/access_tokens", "counted", "unauthorized")
    assert _added(before) == {minted: 1}


def test_e4_the_merge_writer_counts_its_request(job: None) -> None:
    before = github_calls.CALLS.snapshot()
    writer = AppWriter(Tokens(), access=lambda _org, _repo: True, transport=_answering(200))
    request = Pinned(
        id="r", org="o", repo="o/n", number=7, base="develop", head_sha="b" * 40, policy_version="v", attempts=0
    )
    assert writer.merged_at(request) is None
    assert _added(before) == {("merge_writer", "job exits", "GET /repos/{r}/pulls/*", "counted", "ok"): 1}


def test_e5_the_release_facts_count_their_request(job: None) -> None:
    before = github_calls.CALLS.snapshot()
    reader = facts.Reader(Tokens(), transport=_answering(502))
    with pytest.raises(facts.FactError):
        reader.read_one("o", 7)
    reader.close()
    assert _added(before) == {("release_facts", "job exits", "POST /graphql", "counted", "server_error"): 1}
