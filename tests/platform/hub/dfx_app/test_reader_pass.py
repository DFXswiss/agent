"""I-HUB-dfx-app (ADR-1759 section 7): the real pull reader (`agent_hub.pulls.reader.Reader`) on a real PostgreSQL,
reading through the one GitHub App of DFX Agent (`ReaderApp` over the provider's role `reader`), feeds `hub.core_repo`
and `hub.core_pull` exactly as with its own App.

GitHub is the reader's double (`tests/platform/hub/pulls/github_double.py`) behind the identity reads and the token
exchange of App 6080269; nothing leaves the process and no repository or person is real.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.coordinator import nextstore
from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app.binding import Binding
from agent_hub.dfx_app.provider import DfxAppCredentials, DfxAppProvider
from agent_hub.dfx_app.reader_app import ReaderApp
from agent_hub.pulls import overview, reader, shown
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.dfx_app.support import FULL, PRD
from tests.platform.hub.pulls.test_pull_reader import (  # noqa: F401 - the reader tests' fixtures
    NAME,
    ORG,
    Scene,
    entries,
    frames,
    key,
    pool,
    world,
)

INSTALLATION = 77


class OneAppGitHub:
    """The reader's double behind App 6080269's identity reads and token exchange, recording every mint."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.mints: list[dict[str, Any]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/app":
            return httpx.Response(200, json={"id": 6080269, "slug": "dfx-agent", "owner": {"login": "DFXswiss"}})
        if request.method == "GET" and path == f"/app/installations/{INSTALLATION}":
            return httpx.Response(
                200,
                json={
                    "id": INSTALLATION,
                    "app_id": 6080269,
                    "account": {"id": 3003, "login": "DFXswiss", "type": "Organization"},
                    "target_type": "Organization",
                    "suspended_at": None,
                    "permissions": FULL,
                },
            )
        if path == f"/app/installations/{INSTALLATION}/access_tokens":
            body = json.loads(request.content)
            self.mints.append(body)
            return httpx.Response(
                201,
                json={
                    "token": f"ghs_{len(self.mints):04d}" + "z" * 36,
                    "expires_at": "2026-11-30T13:00:00Z",
                    "permissions": body["permissions"],
                    "repository_selection": "selected",
                    "repositories": [{"full_name": f"DFXswiss/{name}"} for name in body["repositories"]],
                },
            )
        response: httpx.Response = self.inner.handle(request)
        return response


def test_the_reader_feeds_core_repo_and_core_pull_through_the_one_app(
    writer: psycopg.Connection[Any],
    pool: Any,  # noqa: F811
    key: rsa.RSAPrivateKey,  # noqa: F811
    frames: MemoryPublisher,  # noqa: F811
) -> None:
    scene = Scene(writer, pool, key, world())
    github = OneAppGitHub(scene.github)
    provider = DfxAppProvider(
        DfxAppCredentials(INSTALLATION, key),
        identity_file.load(),
        binding=lambda org, app: Binding(INSTALLATION, 3003) if (org, app) == (ORG, 6080269) else None,
        tenant=ORG,
        origin=PRD,
        transport=httpx.MockTransport(github.handle),
        clock=scene.now,
        api_url="https://api.github.test",
    )
    scene.reader = reader.Reader(ReaderApp(provider, clock=scene.now), queue=scene.queue)

    scene.run()

    read_error, state, read_at = scene.one(
        "SELECT read_error, reader, read_at FROM hub.core_repo WHERE full_name = %s", NAME
    )
    assert (read_error, state) == (None, "ok")
    assert read_at is not None
    assert scene.one("SELECT count(*) FROM hub.core_pull WHERE state = 'open'")[0] == 3
    assert scene.operations() == ["reconcile", "pull", "pull", "pull"]
    wanted = dict(identity_file.load().operations["pulls.read"].permissions)
    assert github.mints
    assert all(mint == {"repositories": ["invented-core"], "permissions": wanted} for mint in github.mints)
    assert "write" not in wanted.values()


class PermissionedGitHub(OneAppGitHub):
    """`OneAppGitHub` that answers a query as GitHub answers it for the permissions of the token it carries: the count
    of open issues of a private repository (`issues(states: OPEN) { totalCount }`, the reconciliation's first page)
    without issues at read is refused `FORBIDDEN` on its path, and since the field is non-null GitHub nulls the whole
    `repository`; a public repository's issues are readable without the permission. Invented data only."""

    def __init__(self, inner: Any) -> None:
        super().__init__(inner)
        self.granted: dict[str, dict[str, str]] = {}

    def handle(self, request: httpx.Request) -> httpx.Response:
        response = super().handle(request)
        path = request.url.path
        if path == f"/app/installations/{INSTALLATION}/access_tokens":
            body = json.loads(response.content)
            self.granted[body["token"]] = dict(body["permissions"])
            return response
        if path != "/graphql":
            return response
        token = request.headers["Authorization"].removeprefix("Bearer ")
        query = json.loads(request.content)
        variables = query["variables"]
        repo = self.inner.repos.get(f"{variables['owner']}/{variables['name']}".lower())
        asks_issues = "issues(states: OPEN)" in query["query"] and variables.get("first") is True
        if repo is None or not repo.private or not asks_issues or "issues" in self.granted[token]:
            return response
        return httpx.Response(
            200,
            json={
                "data": {"rateLimit": {"remaining": 4990, "resetAt": "2026-11-21T13:00:00Z"}, "repository": None},
                "errors": [
                    {
                        "type": "FORBIDDEN",
                        "path": ["repository", "issues"],
                        "extensions": {"saml_failure": False},
                        "locations": [{"line": 6, "column": 5}],
                        "message": "Resource not accessible by integration",
                    }
                ],
            },
        )


def _without_issues() -> identity_file.Identity:
    """The catalogue before the fix: `pulls.read` without issues at read, everything else as shipped."""
    document = json.loads(identity_file.PATH.read_text())
    del document["operations"]["pulls.read"]["permissions"]["issues"]
    return identity_file.parse(document)


def _reader(scene: Scene, github: PermissionedGitHub, signing: rsa.RSAPrivateKey, found: Any) -> reader.Reader:
    provider = DfxAppProvider(
        DfxAppCredentials(INSTALLATION, signing),
        found,
        binding=lambda org, app: Binding(INSTALLATION, 3003) if (org, app) == (ORG, 6080269) else None,
        tenant=ORG,
        origin=PRD,
        transport=httpx.MockTransport(github.handle),
        clock=scene.now,
        api_url="https://api.github.test",
    )
    return reader.Reader(ReaderApp(provider, clock=scene.now), queue=scene.queue)


def _repo(scene: Scene) -> tuple[Any, ...]:
    return tuple(
        scene.one(
            "SELECT read_error, github_id, private, open_issues, reconciled_at IS NOT NULL FROM hub.core_repo"
            " WHERE full_name = %s",
            NAME,
        )
    )


@pytest.mark.parametrize(
    "case",
    [
        # the defect: a private repository read with a token without issues is refused and keeps no facts
        (True, False, ("forbidden", None, None, None, False)),
        # why only private repositories showed it: a public repository's issues need no permission
        (False, False, (None, 4242, False, 3, True)),
        # the fix: issues at read lets the reconciliation read the private repository
        (True, True, (None, 4242, True, 3, True)),
        (False, True, (None, 4242, False, 3, True)),
    ],
)
def test_a_private_repository_is_read_only_with_issues_at_read(
    writer: psycopg.Connection[Any],
    pool: Any,  # noqa: F811
    key: rsa.RSAPrivateKey,  # noqa: F811
    frames: MemoryPublisher,  # noqa: F811
    case: tuple[bool, bool, tuple[Any, ...]],
) -> None:
    private, issues, outcome = case
    scene = Scene(writer, pool, key, world())
    scene.github.repos[NAME].private = private
    github = PermissionedGitHub(scene.github)
    scene.reader = _reader(scene, github, key, identity_file.load() if issues else _without_issues())

    scene.run()

    assert _repo(scene) == outcome
    refused = outcome[0] is not None
    # a refused repository reads none of its pull requests; a read one reads all three
    assert scene.operations() == (["reconcile"] if refused else ["reconcile", "pull", "pull", "pull"])
    granted = {name for mint in github.mints for name in mint["permissions"]}
    assert ("issues" in granted) == issues
    assert all(set(mint["permissions"].values()) == {"read"} for mint in github.mints)


def test_after_the_fix_a_refused_private_repository_gets_its_fresh_facts_and_counts(
    writer: psycopg.Connection[Any],
    pool: Any,  # noqa: F811
    key: rsa.RSAPrivateKey,  # noqa: F811
    frames: MemoryPublisher,  # noqa: F811
) -> None:
    """The production state (`read_error` `forbidden`, no `github_id`, a dash on the overview) heals at the first
    reconciliation after the deploy: the reader of the new process mints with issues at read, writes the facts as
    GitHub answers them now, clears the read error, and the overview counts the open pull requests once that
    reconciliation completed - never a zero before."""
    scene = Scene(writer, pool, key, world())
    scene.github.repos[NAME].private = True
    with writer.transaction():
        writer.execute(
            "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s)",
            (ORG, ["DFXswiss/Invented-Core"], ORG, scene.clock()),
        )

    def counted() -> Any:
        """What `open-counts` answers after the end of a pass of the job `coordinator.next_steps`."""
        with writer.transaction():
            pulls = [row[0] for row in writer.execute("SELECT id FROM hub.core_pull WHERE state = 'open'").fetchall()]
            _changed, worked, _levels = nextstore.keep(writer, pulls, scene.clock(), records=False)
            shown.settle(writer, UUID(ORG), scene.clock(), worked=worked)
            answer = overview.counts(writer, UUID(ORG))
        return {name: answer[name] for name in ("repos", "total", "uncounted")}

    before = PermissionedGitHub(scene.github)
    scene.reader = _reader(scene, before, key, _without_issues())
    scene.run()
    assert _repo(scene) == ("forbidden", None, None, None, False)
    assert counted() == {"repos": [{"repo": "DFXswiss/Invented-Core", "open": None}], "total": None, "uncounted": 1}

    # GitHub moved meanwhile: other open issue count; the deploy brings the new catalogue and a new reader
    scene.github.repos[NAME].open_issues = 7
    after = PermissionedGitHub(scene.github)
    scene.reader = _reader(scene, after, key, identity_file.load())
    scene.run(60)

    assert _repo(scene) == (None, 4242, True, 7, True)
    assert scene.one("SELECT count(*) FROM hub.core_pull WHERE state = 'open'")[0] == 3
    assert counted() == {"repos": [{"repo": "DFXswiss/Invented-Core", "open": 3}], "total": 3, "uncounted": 0}
    assert all(
        mint["permissions"] == dict(identity_file.load().operations["pulls.read"].permissions) for mint in after.mints
    )
