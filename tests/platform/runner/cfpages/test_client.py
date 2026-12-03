"""U-RUN-cfpages-client (ADR-524 section 4): the pieces of the Cloudflare client the executor tests do not reach on
their own - upload buckets, the commit message bound, the manifest, the forms of a deployment object and the smoke
test's probe."""

from __future__ import annotations

import asyncio
import hashlib
import json

import httpx
import pytest

from agent_runner.cfpages import client

from .kit import DEPLOYMENT


def test_uploads_go_in_buckets_of_files_and_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    assert client.buckets([]) == []
    monkeypatch.setattr(client, "BUCKET_FILES", 2)
    monkeypatch.setattr(client, "BUCKET_BYTES", 10)
    items = [("a", 4), ("b", 4), ("c", 1), ("d", 9), ("e", 30), ("f", 1)]
    assert client.buckets(items) == [["a", "b"], ["c", "d"], ["e"], ["f"]]


def test_the_commit_message_is_cut_at_384_bytes_without_breaking_a_character() -> None:
    assert client.commit_message("short") == "short"
    assert client.commit_message("x" * 500) == "x" * 384
    assert client.commit_message("x" * 383 + "äb") == "x" * 383  # ä takes two bytes: it does not fit whole
    assert len(client.commit_message("ü" * 300).encode()) == 384


def test_the_manifest_names_every_path_with_its_key() -> None:
    assert json.loads(client.manifest({"index.html": "k1", "a/b.js": "k2"})) == {"/index.html": "k1", "/a/b.js": "k2"}


def test_a_deployment_object_keeps_only_what_has_the_contracts_form() -> None:
    found = client.deployment_of(
        {
            "id": DEPLOYMENT,
            "url": "https://x.example.pages.dev/",
            "aliases": ["https://main.example.pages.dev", "http://insecure", 7],
            "environment": "production",
            "latest_stage": "deploy",
        },
        "deploy",
    )
    assert (found.url, found.aliases, found.environment, found.stage, found.status) == (
        "https://x.example.pages.dev",
        ["https://main.example.pages.dev"],
        "production",
        None,
        None,
    )
    brokens: list[object] = [None, [], {"id": 7}, {"id": DEPLOYMENT.upper()}]
    for broken in brokens:
        with pytest.raises(client.Refused) as refused:
            client.deployment_of(broken, "status")
        assert (refused.value.status, refused.value.stage) == (200, "status")
    bare = client.deployment_of({"id": DEPLOYMENT, "url": "ftp://x", "aliases": "x"}, "deploy")
    assert (bare.url, bare.aliases, bare.environment) == (None, [], None)


def _site(answers: dict[str, httpx.Response]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        return answers.get(request.url.path, httpx.Response(404))

    return httpx.MockTransport(handle)


def test_the_smoke_test_follows_redirects_and_compares_the_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    async def pause(_seconds: float) -> None:
        return None

    monkeypatch.setattr(client, "sleep", pause)
    monkeypatch.setattr(client, "SMOKE_ATTEMPTS", 2)
    content = b"deployed"
    digest = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(
        client,
        "transport",
        _site(
            {
                "/": httpx.Response(301, headers={"location": "https://app.example.test/home"}),
                "/home": httpx.Response(200, content=b"<html>"),
                "/probe.js": httpx.Response(200, content=content),
            }
        ),
    )
    live = asyncio.run(client.smoke("https://app.example.test", ("probe.js", digest), "op"))
    assert live.result() == {
        "url": "https://app.example.test",
        "ok": True,
        "status": 200,
        "attempts": 1,
        "probe": "probe.js",
        "matched": True,
    }
    stale = asyncio.run(client.smoke("https://app.example.test", ("probe.js", "0" * 64), "op"))
    assert (stale.ok, stale.attempts, stale.matched) == (False, 2, False)
    missing = asyncio.run(client.smoke("https://app.example.test", ("gone.js", digest), "op"))
    assert (missing.ok, missing.matched) == (False, False)
