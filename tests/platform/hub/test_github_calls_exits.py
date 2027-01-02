"""U-HUB-github-calls (ADR-2032 package S0): every exit of the hub to GitHub is counted.

The plan's inventory of the hub (`docs/platform/github-request-inventory/hub.md` section 1) names the exits E1 to E9.
This file fails on an exit without a count, in three ways:

- every `httpx.Client` and `httpx.AsyncClient` of `src/agent_hub` is built as the first argument of
  `github_calls.counted(..., github_calls.<EXIT>)`, unless it is one of the named clients of other services
  (`OTHER_SERVICES`); no module sends with httpx's module-level functions (`httpx.get`, `httpx.request`,
  `httpx.stream`, ...), imports from httpx by name (`from httpx import ...`), imports httpx under another name, or
  imports another HTTP library (`sending`, whose finder has its own tests below);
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
    "gitmirror/signal.py": "the Git mirror, a server of our own that is told of a change, ADR-4717",
    "loki/client.py": "the log store (Loki), ADR-1191",
    "pulls/skips.py": "GitHub's archive host: a download without a credential, no request of the API and of no budget",
    "push/sender.py": "web push to browsers",
    "opssources/probe.py": "the health routes of the registered hub environments, ADR-4755",
    "platform/cli.py": "the hub's own API, the operator's command line",
}
"""The `httpx` clients of `src/agent_hub` that never talk to GitHub's API, with the service they talk to."""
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
CLIENTS = ("Client", "AsyncClient")
SENDING_FUNCTIONS = ("request", "stream", "get", "options", "head", "post", "put", "patch", "delete")
"""httpx's module-level functions, each of which builds a client of its own and sends with it."""
OTHER_LIBRARIES = ("aiohttp", "requests", "urllib.request", "http.client", "pycurl", "urllib3")
_ROW_RE = re.compile(r"^\| (E\d) \| `src/agent_hub/([^`]+)` \|", re.MULTILINE)


def _counted_by(node: ast.Call, parents: Mapping[ast.AST, ast.AST]) -> str | None:
    """The exit constant of `github_calls.counted(<this client>, github_calls.<EXIT>)` around a client, else None."""
    parent = parents.get(node)
    if not (
        isinstance(parent, ast.Call)
        and isinstance(parent.func, ast.Attribute)
        and parent.func.attr == "counted"
        and isinstance(parent.func.value, ast.Name)
        and parent.func.value.id == "github_calls"
        and len(parent.args) == 2
        and parent.args[0] is node
    ):
        return None
    named = parent.args[1]
    if isinstance(named, ast.Attribute) and isinstance(named.value, ast.Name) and named.value.id == "github_calls":
        return named.attr
    return None


def _imported(node: ast.AST) -> list[str]:
    """An import of httpx by name or under another name, or of another HTTP library (`sending`)."""
    if isinstance(node, ast.Import):
        found = []
        for alias in node.names:
            if alias.name == "httpx" and alias.asname not in (None, "httpx"):
                found.append(f"{node.lineno}: httpx imported as {alias.asname}")
            elif alias.name.startswith(OTHER_LIBRARIES):
                found.append(f"{node.lineno}: {alias.name}")
        return found
    if isinstance(node, ast.ImportFrom) and node.module:
        if node.module == "httpx" or node.module.startswith("httpx."):
            return [f"{node.lineno}: from {node.module} import ..."]
        if node.module.startswith(OTHER_LIBRARIES):
            return [f"{node.lineno}: {node.module}"]
    return []


def sending(tree: ast.AST, *, other_service: bool = False) -> tuple[set[str], list[str]]:
    """The exits a module's counted clients are counted under, and every way it sends with httpx without a count (an
    uncounted client unless `other_service`, a module-level function, a named or aliased import) or imports another
    HTTP library."""
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    exits: set[str] = set()
    problems: list[str] = []
    for node in ast.walk(tree):
        problems += _imported(node)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "httpx"
        ):
            if node.func.attr in SENDING_FUNCTIONS:
                problems.append(f"{node.lineno}: httpx.{node.func.attr}")
            elif node.func.attr in CLIENTS:
                found = _counted_by(node, parents)
                if found is not None:
                    exits.add(found)
                elif not other_service:
                    problems.append(f"{node.lineno}: httpx.{node.func.attr} without github_calls.counted")
    return exits, problems


def _modules() -> Iterator[tuple[str, ast.Module]]:
    for path in sorted(HUB.rglob("*.py")):
        yield path.relative_to(HUB).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def test_every_way_of_the_hub_to_send_with_httpx_is_counted_or_talks_to_another_service() -> None:
    counted: dict[str, set[str]] = {}
    problems: list[str] = []
    for name, tree in _modules():
        exits, found = sending(tree, other_service=name in OTHER_SERVICES)
        if exits:
            counted[name] = exits
        problems += [f"{name}:{problem}" for problem in found]
    assert problems == [], "a way to send with httpx that is not counted (agent_hub.github_calls)"
    rows = _ROW_RE.findall(INVENTORY.read_text(encoding="utf-8"))
    assert [row for row, _name in rows] == ["E1", "E2", "E3", "E4", "E5", "E6"]  # E7 to E9 are outside the hub
    assert dict(rows)["E6"] == "prflow/live.py"
    assert counted == {name: {CONSTANT_OF[EXIT_OF[row]]} for row, name in rows if row in EXIT_OF}


@pytest.mark.parametrize(
    ("source", "problem"),
    [
        ("import httpx\nc = httpx.Client(timeout=1)", "httpx.Client without github_calls.counted"),
        ("import httpx\nc = httpx.AsyncClient()", "httpx.AsyncClient without github_calls.counted"),
        ("import httpx\nc = other.counted(httpx.Client(), github_calls.READER)", "without github_calls.counted"),
        ("import httpx\nc = github_calls.counted(x, httpx.Client())", "without github_calls.counted"),
        ("import httpx\nhttpx.get('https://api.github.com/')", "httpx.get"),
        ("import httpx\nhttpx.request('GET', 'u')", "httpx.request"),
        ("import httpx\nwith httpx.stream('GET', 'u') as s: pass", "httpx.stream"),
        ("import httpx\nhttpx.post('u')", "httpx.post"),
        ("from httpx import Client\nClient()", "from httpx import"),
        ("from httpx import get", "from httpx import"),
        ("import httpx as h\nh.Client()", "httpx imported as h"),
        ("import requests", "requests"),
        ("from urllib.request import urlopen", "urllib.request"),
    ],
)
def test_the_finder_names_every_uncounted_way_to_send(source: str, problem: str) -> None:
    exits, found = sending(ast.parse(source))
    assert exits == set()
    assert len(found) == 1
    assert problem in found[0]


def test_the_finder_takes_a_counted_client_and_lets_another_service_s_client_pass() -> None:
    counted = "import httpx\nc = github_calls.counted(httpx.Client(timeout=1), github_calls.MERGE_WRITER)"
    assert sending(ast.parse(counted)) == ({"MERGE_WRITER"}, [])
    unnamed = "import httpx\nc = github_calls.counted(httpx.Client(), EXIT)"
    assert sending(ast.parse(unnamed)) == (set(), ["2: httpx.Client without github_calls.counted"])
    assert sending(ast.parse("import httpx\nc = httpx.Client()"), other_service=True) == (set(), [])
    assert sending(ast.parse("import httpx\nhttpx.get('u')"), other_service=True)[1] == ["2: httpx.get"]


API_PREFIXES = ("/repos/", "/app/", "/installation/", "/graphql")
"""How a path of GitHub's API the hub sends begins (`path_templates`)."""
FILE_PATH_AFTER = "contents"
"""The segments after `contents/` are a file's path, a name (`REVIEW.md`), not a fixed segment of the endpoint."""


def path_templates(tree: ast.AST) -> list[str]:
    """Every path of GitHub's API a module writes as a literal or an f-string, each placeholder as `{}`; a pattern (a
    regular expression) is no path."""
    found = []
    inside = {id(part) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for part in node.values}
    for node in ast.walk(tree):
        if id(node) in inside:  # a piece of an f-string, taken with its f-string
            continue
        if isinstance(node, ast.JoinedStr):
            text = "".join(str(part.value) if isinstance(part, ast.Constant) else "{}" for part in node.values)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
        else:
            continue
        if text.startswith(API_PREFIXES) and not any(mark in text for mark in "[]^+ \n"):
            found.append(text.split("?", 1)[0])
    return found


def fixed_segments(template: str) -> list[str]:
    """The segments of a path template that name the endpoint: no placeholder, not the repository (`/repos/{}` or
    `/repos/{}/{}`), not a file's path after `contents`."""
    parts = template.strip("/").split("/")
    if parts[0] == "repos":
        one = parts[1:2] == ["{}"] and parts[2:3] != ["{}"]  # the repository as one placeholder (`{repo}`)
        parts = parts[2:] if one else parts[3:]
    if FILE_PATH_AFTER in parts:
        parts = parts[: parts.index(FILE_PATH_AFTER) + 1]
    return [part for part in parts if part and "{}" not in part]


def rendered(template: str) -> str:
    """A path of `template` with a value for each placeholder: `o/n` for a repository written as one placeholder."""
    if template.startswith("/repos/{}/") and not template.startswith("/repos/{}/{}"):
        template = "/repos/o/n/" + template[len("/repos/{}/") :]
    return template.replace("{}", "x1")


def test_every_fixed_segment_of_a_hub_path_stays_in_its_endpoint_label() -> None:
    """Review 2 of #2065: a fixed segment outside `github_calls.WORDS` would become `*` in the label, so a new caller
    with an unknown segment fails here instead of being counted under a blurred endpoint."""
    lost = []
    templates = 0
    for name, tree in _modules():
        for template in path_templates(tree):
            templates += 1
            label = github_calls.endpoint_of("GET", rendered(template))
            kept = label.split(" ", 1)[1].split("/")
            lost += [f"{name}: {template} loses {part}" for part in fixed_segments(template) if part not in kept]
    assert templates > 20  # the scan sees the hub's paths
    assert lost == []


@pytest.mark.parametrize(
    ("template", "segments"),
    [
        ("/repos/{}/activity", ["activity"]),
        ("/repos/{}/{}/issues/{}/timeline", ["issues", "timeline"]),
        ("/repos/{}/contents/REVIEW.md", ["contents"]),
        ("/app/installations/{}/access_tokens", ["app", "installations", "access_tokens"]),
        ("/app/hook/config", ["app", "hook", "config"]),
        ("/app/hook/deliveries/{}", ["app", "hook", "deliveries"]),
        ("/app/hook/deliveries/{}/attempts", ["app", "hook", "deliveries", "attempts"]),
        ("/graphql", ["graphql"]),
    ],
)
def test_the_fixed_segments_of_a_template(template: str, segments: list[str]) -> None:
    assert fixed_segments(template) == segments


def test_the_path_finder_takes_literals_and_f_strings_and_leaves_patterns() -> None:
    source = 'a = "/repos/o/n/pulls"\nb = f"/repos/{repo}/activity?x=1"\nc = r"/repos/[^/]+/x"\nd = "/v1/tasks"'
    assert path_templates(ast.parse(source)) == ["/repos/o/n/pulls", "/repos/{}/activity"]
    assert fixed_segments("/repos/o/n/pulls") == ["pulls"]


def test_the_live_writer_of_e6_has_no_client_of_its_own() -> None:
    tree = ast.parse((HUB / "prflow" / "live.py").read_text(encoding="utf-8"))
    assert sending(tree) == (set(), [])
    assert "httpx" not in (HUB / "prflow" / "live.py").read_text(encoding="utf-8")


@pytest.fixture
def job() -> Iterator[None]:
    token = timing.CURRENT.set(timing.Owner("", "exits", kind="job"))
    yield
    timing.CURRENT.reset(token)


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _added(before: Mapping[github_calls.Key, int]) -> dict[github_calls.Key, int]:
    after = github_calls.CALLS.snapshot()
    return {k: v - before.get(k, 0) for k, v in after.items() if v != before.get(k, 0) and k[2] == "job exits"}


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
    assert _added(before) == {("reader", "none", "job exits", "graphql", "POST /graphql", "counted", "ok"): 1}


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
    assert _added(before) == {("dfx_app", "none", "job exits", "app", "GET /app", "counted", "unauthorized"): 1}


def test_e3_the_installation_s_own_client_counts_its_request(job: None, key: rsa.RSAPrivateKey) -> None:
    before = github_calls.CALLS.snapshot()
    installation = github_access.Installation("org", AppCredentials(42, 77, key), "https://api.github.test")
    assert github_access.InstalledRepositories(installation, transport=_answering(401))() is None
    # the mint names the App's own bucket, the credential it spends (ADR-1914 section 2a)
    minted = (
        "installation",
        "app:42",
        "job exits",
        "app",
        "POST /app/installations/*/access_tokens",
        "counted",
        "unauthorized",
    )
    assert _added(before) == {minted: 1}


def test_e4_the_merge_writer_counts_its_request(job: None) -> None:
    before = github_calls.CALLS.snapshot()
    writer = AppWriter(Tokens(), access=lambda _org, _repo: True, transport=_answering(200))
    request = Pinned(
        id="r", org="o", repo="o/n", number=7, base="develop", head_sha="b" * 40, policy_version="v", attempts=0
    )
    assert writer.merged_at(request) is None
    assert _added(before) == {
        ("merge_writer", "none", "job exits", "core", "GET /repos/{r}/pulls/*", "counted", "ok"): 1
    }


def test_e5_the_release_facts_count_their_request(job: None) -> None:
    before = github_calls.CALLS.snapshot()
    reader = facts.Reader(Tokens(), transport=_answering(502))
    with pytest.raises(facts.FactError):
        reader.read_one("o", 7)
    reader.close()
    assert _added(before) == {
        ("release_facts", "none", "job exits", "graphql", "POST /graphql", "counted", "server_error"): 1
    }
