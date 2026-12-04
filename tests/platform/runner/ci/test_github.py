"""The controller's calls with the GitHub App "agent CI" against the GitHub double (`agent_doubles.ci.github`): open
pull requests, `.agent/ci.json`, the head archive and commit statuses - no GitHub Actions."""

from __future__ import annotations

import asyncio
import base64
import json
import stat
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

from agent_doubles.ci.github import CiGitHub, Installation
from agent_runner.ci.github import AppGitHub, GitHubUnavailable, Pull, app_jwt, web_url
from agent_runner.ci.repos import parse

from .kit import REPO, SHA, config, config_data, pull_item

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
NOW = 1_800_000_000.0
DEFINITION = b'{"checks": [{"name": "unit", "command": "pytest"}]}'
ARCHIVE = b"\x1f\x8b fake tarball"
PERMISSIONS = {"pull_requests": "read", "contents": "read", "statuses": "write"}


def _part(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def test_the_app_jwt_is_signed_with_the_app_key() -> None:
    token = app_jwt("Iv23-test", PEM, NOW)
    header, claims, signature = token.split(".")
    assert json.loads(_part(header)) == {"alg": "RS256", "typ": "JWT"}
    assert json.loads(_part(claims)) == {"iat": int(NOW) - 60, "exp": int(NOW) + 540, "iss": "Iv23-test"}
    KEY.public_key().verify(_part(signature), f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())


def test_a_key_that_is_not_rsa_is_refused() -> None:
    other = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    with pytest.raises(ValueError, match="RSA"):
        app_jwt("Iv23-test", other, NOW)


def test_the_web_host_of_the_api() -> None:
    assert web_url("https://api.github.com") == "https://github.com"
    assert web_url("https://api.github.test") == "https://api.github.test"


def _github(**permissions: str) -> CiGitHub:
    double = CiGitHub("Iv23-test", expires_at="2027-01-15T09:00:00Z")
    double.installations[11] = Installation({REPO}, permissions or dict(PERMISSIONS))
    double.pulls[REPO] = [
        pull_item(7),
        pull_item(8, sha="b" * 40, base="main", draft=True),
        {"number": "x"},  # items of the wrong shape are skipped
        {"number": 9, "head": {"sha": "short"}, "base": {"ref": "develop"}},
        {"number": 10, "head": {"sha": SHA}, "base": {"ref": "bad ref!"}},
        {"number": True, "head": {"sha": SHA}, "base": {"ref": "develop"}},
        {"number": 11, "head": "x", "base": "y"},
        "not an object",
    ]
    double.files[(REPO, SHA, ".agent/ci.json")] = DEFINITION
    double.archives[(REPO, SHA)] = ARCHIVE
    return double


def _app(double: CiGitHub, clock: list[float] | None = None, **changes: Any) -> AppGitHub:
    def handler(request: httpx.Request) -> httpx.Response:
        status, headers, body = double.handle(
            request.method, request.url.path, dict(request.headers), request.url.query.decode(), request.content
        )
        return httpx.Response(status, headers=headers, content=body)

    now = clock or [NOW]

    async def sleep(_seconds: float) -> None:
        return None

    return AppGitHub(
        config(**changes), lambda: PEM, transport=httpx.MockTransport(handler), wall=lambda: now[0], sleep=sleep
    )


def test_the_slug_of_the_app_is_read_with_the_app_jwt() -> None:
    """`GET /app` names the slug whose `<slug>[bot]` the merge gate counts; an answer without a slug, a refusal and an
    unreadable key are `GitHubUnavailable`."""
    double = _github()
    app = _app(double)
    assert asyncio.run(app.app_slug()) == "agent-ci"
    assert ("GET", "/app") in double.journal
    double.faults["/app"] = [(200, {"slug": "Not A Slug"}), (200, "[1]"), (404, {"message": "Not Found"})]
    for kind in ("invalid_response", "invalid_response", "not_found"):
        with pytest.raises(GitHubUnavailable, match=kind):
            asyncio.run(app.app_slug())

    def unreadable() -> bytes:
        raise OSError("gone")

    with pytest.raises(GitHubUnavailable, match="key_invalid"):
        asyncio.run(AppGitHub(config(), unreadable).app_slug())


def test_the_open_pull_requests_are_listed() -> None:
    double = _github()
    app = _app(double)
    found = asyncio.run(app.open_pulls(config().repositories[0]))
    assert found == [Pull(7, SHA, "develop"), Pull(8, "b" * 40, "main", draft=True)]
    assert [path for method, path in double.journal if method == "POST"] == ["/app/installations/11/access_tokens"]


def test_the_definition_is_read_at_the_ref_asked_for() -> None:
    double = _github()
    double.files[(REPO, "develop", ".agent/ci.json")] = b'{"checks": []}'
    app = _app(double)
    repository = config().repositories[0]
    assert asyncio.run(app.definition(repository, "develop")) == b'{"checks": []}'
    assert asyncio.run(app.definition(repository, SHA)) == DEFINITION
    assert asyncio.run(app.definition(repository, "c" * 40)) is None


def test_the_head_archive_goes_into_the_spool_without_the_token_at_codeload(tmp_path: Path) -> None:
    double = _github()
    app = _app(double)
    target = tmp_path / "head.tar.gz"
    assert asyncio.run(app.archive(config().repositories[0], SHA, target)) == len(ARCHIVE)
    assert target.read_bytes() == ARCHIVE
    assert stat.S_IMODE(target.stat().st_mode) & 0o007 == 0
    assert ("GET", f"/codeload/{REPO}/legacy.tar.gz/{SHA}") in double.journal


def test_a_failed_archive_leaves_no_file(tmp_path: Path) -> None:
    app = _app(_github())
    target = tmp_path / "head.tar.gz"
    with pytest.raises(GitHubUnavailable, match="not_found"):
        asyncio.run(app.archive(config().repositories[0], "c" * 40, target))
    assert not target.exists()


def test_a_status_is_written_on_the_head() -> None:
    double = _github()
    app = _app(double)
    repository = config().repositories[0]
    asyncio.run(
        app.status(
            repository, SHA, state="pending", context="agent/unit", description="queued", target_url="https://t/1"
        )
    )
    asyncio.run(app.status(repository, SHA, state="failure", context="agent/unit", description="x" * 200))
    assert double.statuses == [
        (
            REPO,
            SHA,
            {"state": "pending", "context": "agent/unit", "description": "queued", "target_url": "https://t/1"},
        ),
        (REPO, SHA, {"state": "failure", "context": "agent/unit", "description": "x" * 137 + "..."}),
    ]
    with pytest.raises(ValueError, match="neutral"):
        asyncio.run(app.status(repository, SHA, state="neutral", context="agent/unit", description="x"))


def test_the_installation_token_is_kept_until_shortly_before_it_expires() -> None:
    double = _github()
    double.expires_at = "2027-01-15T08:20:00Z"  # NOW + 1200 s (NOW is 2027-01-15T08:00:00Z)
    clock = [NOW]
    app = _app(double, clock)
    repository = config().repositories[0]
    asyncio.run(app.open_pulls(repository))
    asyncio.run(app.open_pulls(repository))
    clock[0] = NOW + 1000  # within the margin of 300 s before the expiry
    asyncio.run(app.open_pulls(repository))
    assert sum(1 for method, _path in double.journal if method == "POST") == 2


@pytest.mark.parametrize(
    ("permissions", "call"),
    [
        ({"contents": "read", "statuses": "write"}, "open_pulls"),
        ({"pull_requests": "read", "statuses": "write"}, "definition"),
        ({"pull_requests": "read", "contents": "read", "statuses": "read"}, "status"),
    ],
)
def test_without_its_permission_a_call_is_forbidden(permissions: dict[str, str], call: str) -> None:
    app = _app(_github(**permissions))
    repository = config().repositories[0]

    async def main() -> None:
        if call == "open_pulls":
            await app.open_pulls(repository)
        elif call == "definition":
            await app.definition(repository, SHA)
        else:
            await app.status(repository, SHA, state="success", context="agent/unit", description="ok")

    with pytest.raises(GitHubUnavailable, match="forbidden"):
        asyncio.run(main())


def test_a_revoked_token_is_dropped() -> None:
    double = _github()
    app = _app(double)
    repository = config().repositories[0]
    asyncio.run(app.open_pulls(repository))
    double.tokens.clear()
    with pytest.raises(GitHubUnavailable, match="unauthorized"):
        asyncio.run(app.open_pulls(repository))
    assert app.tokens == {}


@pytest.mark.parametrize(
    ("route", "fault", "kind"),
    [
        ("token", (500, {"message": "boom"}), "server_error"),
        ("token", (201, {"token": "", "expires_at": "x"}), "invalid_response"),
        ("token", (201, ["not", "an", "object"]), "invalid_response"),
        ("token", (201, {"token": "t", "expires_at": "not a time"}), "invalid_response"),
        ("pulls", (200, {"not": "a list"}), "invalid_response"),
        ("contents", (200, {"encoding": "none", "content": "x"}), "invalid_response"),
        ("contents", (200, ["no object"]), "invalid_response"),
        ("contents", (200, {"encoding": "base64", "content": "abc"}), "invalid_response"),
        ("contents", (500, {"message": "boom"}), "server_error"),
    ],
)
def test_answers_of_the_wrong_shape_are_unavailable(route: str, fault: tuple[int, Any], kind: str) -> None:
    double = _github()
    double.faults[route] = [fault]
    app = _app(double)
    repository = config().repositories[0]

    async def main() -> None:
        await app.open_pulls(repository)
        await app.definition(repository, SHA)

    with pytest.raises(GitHubUnavailable, match=kind):
        asyncio.run(main())


def test_a_key_that_cannot_be_read_is_key_invalid() -> None:
    def missing() -> bytes:
        raise FileNotFoundError("app.pem")

    for read_key in (missing, lambda: b"not a key"):
        app = AppGitHub(config(), read_key)
        with pytest.raises(GitHubUnavailable, match="key_invalid"):
            asyncio.run(app.open_pulls(app.config.repositories[0]))


def test_a_repository_without_an_installation_cannot_be_read() -> None:
    entry = {k: v for k, v in config_data()["repositories"][0].items() if k != "installation_id"}
    app = AppGitHub(parse(config_data(repositories=[entry])), lambda: PEM)
    with pytest.raises(GitHubUnavailable, match="not_installed"):
        asyncio.run(app.open_pulls(app.config.repositories[0]))


def test_the_double_refuses_what_github_refuses() -> None:
    double = _github()
    assert double.handle("GET", "/unknown", {})[0] == 404
    bad = [
        "Bearer x.y",
        "Bearer a.b.c",
        "Bearer "
        + ".".join(
            base64.urlsafe_b64encode(json.dumps(part).encode()).decode().rstrip("=")
            for part in ({"alg": "HS256"}, {"iat": 1, "exp": 2})
        )
        + ".s",
        "Bearer "
        + ".".join(
            base64.urlsafe_b64encode(json.dumps(part).encode()).decode().rstrip("=")
            for part in ({"alg": "RS256"}, {"iat": 1, "exp": 10_000})
        )
        + ".s",
    ]
    for authorization in bad:
        status, _headers, _body = double.handle(
            "POST", "/app/installations/11/access_tokens", {"Authorization": authorization}
        )
        assert status == 401
    assert double.handle("POST", "/app/installations/99/access_tokens", {})[0] == 404
    assert double.handle("GET", f"/repos/{REPO}/pulls", {"authorization": "Bearer nope"})[0] == 401
    double.installations[12] = Installation({"example-org/other"}, dict(PERMISSIONS))
    double.tokens["t12"] = 12
    assert double.handle("GET", f"/repos/{REPO}/pulls", {"authorization": "Bearer t12"})[0] == 404
    double.tokens["t11"] = 11
    double.faults["pulls"] = [(200, "not json")]
    assert double.handle("GET", f"/repos/{REPO}/pulls", {"authorization": "Bearer t11"})[2] == b"not json"
    assert double.handle("GET", "/repos/example-org/none/pulls", {"authorization": "Bearer t12"})[0] == 404
    double.installations[12].repos.add("example-org/none")
    assert double.handle("GET", "/repos/example-org/none/pulls", {"authorization": "Bearer t12"})[2] == b"[]"
    codeload = f"/codeload/{REPO}/legacy.tar.gz/{SHA}"
    assert double.handle("GET", codeload, {"authorization": "Bearer t11"})[0] == 400
    assert double.handle("GET", f"/codeload/{REPO}/legacy.tar.gz/{'c' * 40}", {})[0] == 404
    assert double.handle("GET", f"/repos/{REPO}/tarball/{'c' * 40}", {"authorization": "Bearer t11"})[0] == 404
    double.faults[f"/repos/{REPO}/pulls"] = [(503, {"message": "down"})]
    assert double.handle("GET", f"/repos/{REPO}/pulls", {})[0] == 503
