"""U-RUN-cfpages-client (ADR-524 section 4): the pieces of the Cloudflare client the executor tests do not reach on
their own - upload buckets, the commit message bound, the manifest, the forms of a deployment object and the smoke
test's probe."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from collections.abc import AsyncIterator

import httpx
import pytest

from agent_runner.cfpages import access, client

from .kit import DEPLOYMENT, JWT, JWT_EXP, multipart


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


def test_a_deployment_is_created_as_multipart_also_without_a_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cloudflare documents `POST .../deployments` as `multipart/form-data`: the fields are text parts without a file
    name, with or without special files."""
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        request.read()
        seen.append(request)
        return httpx.Response(200, json={"success": True, "errors": [], "messages": [], "result": {"id": DEPLOYMENT}})

    monkeypatch.setattr(client, "transport", httpx.MockTransport(handle))
    token = access.Token(record_id="record", owner_id="owner", token="t", account_id="a" * 32)
    fields = {"manifest": '{"/index.html":"k"}', "branch": "main"}

    async def both() -> None:
        async with client.Api(token) as api:
            assert (await api.deploy("app", fields, [])).id == DEPLOYMENT
            assert (await api.deploy("app", fields, [("_headers", b"/*\n")])).id == DEPLOYMENT

    asyncio.run(both())
    for request in seen:
        assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    bare, full = (multipart(request) for request in seen)
    assert bare == fields
    assert full == {**fields, "_headers": b"/*\n"}
    assert b'name="branch"\r\n\r\nmain' in seen[0].content  # a text part: no file name, no content type


def _jwt(payload: bytes) -> str:
    return "eyJhbGciOiJIUzI1NiJ9." + base64.urlsafe_b64encode(payload).decode().rstrip("=") + ".c2ln"


def test_the_expiry_of_an_upload_jwt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client, "wall", lambda: 1000.0)
    assert client.jwt_expiry(JWT) == JWT_EXP
    assert client.jwt_expiry(_jwt(b'{"exp": 1700000000.5}')) == 1700000000.5
    default = 1000.0 + client.JWT_DEFAULT_SECONDS
    for broken in ("no-dots", "a.!!!.c", _jwt(b"not json"), _jwt(b"[1]"), _jwt(b'{"iat": 1}'), _jwt(b'{"exp": "x"}')):
        assert client.jwt_expiry(broken) == default, broken
    assert client.jwt_expiry(_jwt(b'{"exp": true}')) == default  # a boolean is no time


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
    seen: list[str] = []

    def encoded(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.raw_path.decode())
        return httpx.Response(200, content=content)

    monkeypatch.setattr(client, "transport", httpx.MockTransport(encoded))
    odd = asyncio.run(client.smoke("https://app.example.test", ("static/a b#c%.js", digest), "op"))
    assert odd.matched is True
    assert seen == ["/", "/static/a%20b%23c%25.js?agent-smoke=op"]  # the probe's name is no query or fragment


@pytest.mark.parametrize(
    "location",
    [
        "https://elsewhere.example.test/",  # another host
        "http://app.example.test/",  # no https
        "http://127.0.0.1:8080/admin",  # the device's own network
        "https://app.example.test:8443/home",  # another port of the same host: followed
    ],
)
def test_the_smoke_test_follows_no_redirect_off_the_address(monkeypatch: pytest.MonkeyPatch, location: str) -> None:
    """The deployed site belongs to the session: a redirect is followed only to https on the same host, else its
    status is the answer."""
    monkeypatch.setattr(client, "SMOKE_ATTEMPTS", 1)
    requested: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path == "/":
            return httpx.Response(302, headers={"location": location})
        return httpx.Response(200, content=b"followed")

    monkeypatch.setattr(client, "transport", httpx.MockTransport(handle))
    found = asyncio.run(client.smoke("https://app.example.test", None, "op"))
    followed = location.startswith("https://app.example.test")
    assert (found.ok, found.status) == ((True, 200) if followed else (False, 302))
    assert len(requested) == (2 if followed else 1)


@pytest.mark.parametrize("status", [300, 304, 305, 306, 399])
def test_a_location_that_is_no_url_is_a_failed_try(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    """httpx raises `InvalidURL` (no `HTTPError`) for a `Location` it cannot join on a status it does not follow
    itself; the deployed site decides it, so it is a failed try, never an error of the operation."""
    monkeypatch.setattr(client, "SMOKE_ATTEMPTS", 1)

    def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers={"location": "https://app.example.test:abc/"})

    monkeypatch.setattr(client, "transport", httpx.MockTransport(handle))
    found = asyncio.run(client.smoke("https://app.example.test", ("a.js", "0" * 64), "op"))
    assert (found.ok, found.status, found.matched) == (False, None, None)  # `/` answered nothing: no probe read


def test_an_address_that_is_no_url_is_a_failed_smoke_test(monkeypatch: pytest.MonkeyPatch) -> None:
    async def pause(_seconds: float) -> None:
        return None

    monkeypatch.setattr(client, "sleep", pause)
    monkeypatch.setattr(client, "SMOKE_ATTEMPTS", 2)
    monkeypatch.setattr(client, "transport", httpx.MockTransport(lambda _request: httpx.Response(200)))
    plain = asyncio.run(client.smoke("https://a:b", None, "op"))
    assert (plain.ok, plain.status, plain.attempts, plain.matched) == (False, None, 2, None)
    probed = asyncio.run(client.smoke("https://a:b", ("a.js", "0" * 64), "op"))
    assert (probed.ok, probed.matched) == (False, False)


def test_the_smoke_test_bounds_redirects_bodies_and_time(monkeypatch: pytest.MonkeyPatch) -> None:
    async def pause(_seconds: float) -> None:
        return None

    monkeypatch.setattr(client, "sleep", pause)
    monkeypatch.setattr(client, "SMOKE_ATTEMPTS", 1)

    def loop(request: httpx.Request) -> httpx.Response:  # a redirect to itself, forever
        return httpx.Response(301, headers={"location": "/"})

    monkeypatch.setattr(client, "transport", httpx.MockTransport(loop))
    endless_redirects = asyncio.run(client.smoke("https://app.example.test", None, "op"))
    assert (endless_redirects.ok, endless_redirects.status) == (False, 301)
    content = b"x" * 64
    digest = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(client, "PROBE_LIMIT", 16)
    monkeypatch.setattr(client, "transport", httpx.MockTransport(lambda _request: httpx.Response(200, content=content)))
    oversized = asyncio.run(client.smoke("https://app.example.test", ("big.js", digest), "op"))
    assert (oversized.ok, oversized.status, oversized.matched) == (False, 200, False)

    async def endless() -> AsyncIterator[bytes]:
        while True:
            await asyncio.sleep(0.05)
            yield b"."

    monkeypatch.setattr(client, "SMOKE_DEADLINE", 0.2)
    monkeypatch.setattr(client, "PROBE_LIMIT", 1024 * 1024)

    def slow(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, content=b"")
        return httpx.Response(200, content=endless())

    monkeypatch.setattr(client, "transport", httpx.MockTransport(slow))
    stuck = asyncio.run(client.smoke("https://app.example.test", ("slow.js", digest), "op"))
    assert (stuck.ok, stuck.status, stuck.matched) == (False, None, False)
    plain = asyncio.run(client.smoke("https://app.example.test", None, "op"))
    assert plain.ok is True
