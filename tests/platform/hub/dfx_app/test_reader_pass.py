"""I-HUB-dfx-app (ADR-1759 section 7): the real pull reader (`agent_hub.pulls.reader.Reader`) on a real PostgreSQL,
reading through the one GitHub App of DFX Agent (`ReaderApp` over the provider's role `reader`), feeds `hub.core_repo`
and `hub.core_pull` exactly as with its own App.

GitHub is the reader's double (`tests/platform/hub/pulls/github_double.py`) behind the identity reads and the token
exchange of App 6080269; nothing leaves the process and no repository or person is real.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import psycopg
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app.binding import Binding
from agent_hub.dfx_app.provider import DfxAppCredentials, DfxAppProvider
from agent_hub.dfx_app.reader_app import ReaderApp
from agent_hub.pulls import reader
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
