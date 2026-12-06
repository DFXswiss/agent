"""The GitHub App probe (ADR-681 section 8) against the GitHub double.

`probelib.github_app.run` and the command `scripts/probes/probe_github_app.py` talk HTTP to a started double with a
seeded App; the App's key pair is generated for the test (a test-only key, never a real one)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import probe_github_app
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from probelib.github_app import Sender, run, senders
from probelib.github_identity import Account, Send

from agent_doubles.github.server import GitHubDouble

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
PUBLIC = (
    KEY.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
)
REPO = "probe-org/probe"
OTHER = "probe-org/other"
NOW = 1_800_000_000.0
PERSON = Account("probe-person", 301)


SEED = {
    "users": [{"login": "probe-person", "id": 301}],
    "repositories": [
        {"full_name": REPO, "branches": [{"name": "main", "commits": [{"files": {"README.md": "x\n"}}]}]},
        {"full_name": OTHER, "branches": [{"name": "main", "commits": [{}]}]},
    ],
    "apps": [
        {
            "id": 88,
            "slug": "probe-app",
            "client_id": "Iv23.probe",
            "owner": "probe-org",
            "bot_id": 8800,
            "public_key": PUBLIC,
        }
    ],
    "installations": [{"id": 61, "account": "probe-org", "app_id": 88, "repository_selection": "all"}],
}


@pytest.fixture
def double() -> Iterator[GitHubDouble]:
    """A double at the probe's fixed time (its JWTs and branch names use `NOW`)."""
    with GitHubDouble(clock=lambda: NOW) as started:
        started.seed(SEED)
        yield started


def probe(sender: Sender, **kwargs: Any) -> dict[str, Any]:
    report = run(sender, REPO, app_id=88, key_pem=PEM, other_repo=OTHER, co_author=PERSON, now=lambda: NOW, **kwargs)
    result: dict[str, Any] = report.json()
    return result


def test_the_app_commits_signed_by_github_and_opens_the_pull_request_as_its_bot(double: GitHubDouble) -> None:
    report = probe(senders(double.url))
    assert report["app"] == {"id": 88, "slug": "probe-app", "owner": "probe-org", "owner_type": "Organization"}
    assert report["installation"] == 61
    results = report["results"]
    assert results["user"] == {"status": 403}
    assert results["other_repository"] == {"status": 404}
    signed = results["signed"]
    assert {k: v for k, v in signed.items() if k != "sha"} == {
        "verified": True,
        "reason": "valid",
        "author": "probe-app[bot]",
        "committer": "probe-app[bot]",
        "trailer_kept": True,
        "bot": True,
    }
    assert {k: v for k, v in results["with_author"].items() if k != "sha"} == {"verified": False, "reason": "unsigned"}
    assert results["pull_request"] == {
        "branch": f"probe-app-{int(NOW)}",
        "status": 201,
        "number": 1,
        "user": "probe-app[bot]",
        "type": "Bot",
        "bot": True,
        # GitHub decides a write to a pull request's issue number by `pull_requests`, not by `issues`
        "issue_writes": {
            "issues_only": {"comment": 403, "update": 403},
            "pull_requests_only": {"comment": 201, "update": 200},
        },
        "closed": True,
    }
    # the client ID as the JWT's issuer works as well (above: the App ID), and a second run in the same second finds
    # its branch taken
    again = probe(senders(double.url), client_id="Iv23.probe")["results"]["pull_request"]
    assert again == {"skipped": "POST git/refs: HTTP 422"}
    assert double.failures == []


def test_answers_the_probe_reports_without_failing(double: GitHubDouble) -> None:
    """A commit lookup that fails, an answer without `verification`, a pull request GitHub refuses and odd account
    objects are reported, not fatal."""
    real = senders(double.url)

    def tampered(credential: str) -> Send:
        inner = real(credential)

        def send(method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any, dict[str, str]]:
            if method == "GET" and "/commits/" in path and "/git/" not in path:
                return 500, None, {}
            if method == "POST" and path.endswith("/pulls"):
                return 422, {"message": "Validation Failed"}, {}
            status, payload, headers = inner(method, path, body)
            if path == "/app" and isinstance(payload, dict):
                payload["owner"] = "probe-org"  # not an object
            if method == "POST" and path.endswith("/git/commits") and isinstance(payload, dict):
                payload["verification"] = None
            return status, payload, headers

        return send

    report = probe(tampered)
    assert report["app"]["owner"] is None
    assert report["app"]["owner_type"] is None
    assert {k: v for k, v in report["results"]["signed"].items() if k != "sha"} == {
        "verified": None,
        "reason": None,
        "status": 500,
    }
    assert report["results"]["pull_request"] == {"branch": f"probe-app-{int(NOW)}", "status": 422}


def test_a_pull_request_answered_without_its_user(double: GitHubDouble) -> None:
    real = senders(double.url)

    def tampered(credential: str) -> Send:
        inner = real(credential)

        def send(method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any, dict[str, str]]:
            status, payload, headers = inner(method, path, body)
            if method == "POST" and path.endswith("/pulls") and isinstance(payload, dict):
                payload["user"] = None
            if method == "GET" and "/commits/" in path and "/git/" not in path and isinstance(payload, dict):
                payload["commit"] = None
            return status, payload, headers

        return send

    results = probe(tampered)["results"]
    assert (results["pull_request"]["user"], results["pull_request"]["type"], results["pull_request"]["bot"]) == (
        None,
        None,
        False,
    )
    assert results["signed"]["trailer_kept"] is False


def test_refused_requests(double: GitHubDouble) -> None:
    sender = senders(double.url)
    with pytest.raises(RuntimeError, match=r"GET /repos/probe-org/none/installation: HTTP 404"):
        run(sender, "probe-org/none", app_id=88, key_pem=PEM, other_repo=OTHER, co_author=PERSON, now=lambda: NOW)
    with pytest.raises(RuntimeError, match=r"GET /app: HTTP 401"):  # no App 99: the JWT does not decode
        run(sender, REPO, app_id=99, key_pem=PEM, other_repo=OTHER, co_author=PERSON, now=lambda: NOW)


def test_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    key = tmp_path / "app.pem"
    key.write_bytes(PEM)
    with GitHubDouble() as live:  # the command signs its JWT at the current time
        live.seed(SEED)
        command_line(live.url, key, capsys)


def command_line(api: str, key: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["--app-id", "88", "--private-key", str(key), "--repo", REPO, "--other-repo", OTHER, "--api", api]
    assert probe_github_app.main([*args, "--co-author", "probe-person:301"]) == 0
    out = capsys.readouterr().out
    assert "PRIVATE KEY" not in out
    assert "ghs_" not in out
    assert json.loads(out)["results"]["signed"]["verified"] is True
    assert probe_github_app.main([*args, "--co-author", "probe-person:301", "--client-id", "Iv23.unknown"]) == 1
    assert json.loads(capsys.readouterr().out) == {"error": "GET /app: HTTP 401"}
    key.write_bytes(b"not a key")
    assert probe_github_app.main([*args, "--co-author", "probe-person:301"]) == 1
    assert "error" in json.loads(capsys.readouterr().out)
    with pytest.raises(SystemExit) as exit_info:
        probe_github_app.main([*args, "--co-author", "probe-person"])
    assert exit_info.value.code == 2
