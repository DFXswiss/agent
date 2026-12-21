"""ADR-871, addendum of 2026-12-19: `agent a38 attribution-parity`, the read-only evidence that the approval gate's
trusted attribution patterns cover the A38 variables. GitHub is a fake `Fetch`; every variable here carries a unique
marker, and no output - also not on an error - may contain it."""

from __future__ import annotations

import dataclasses
import email.message
import io
import json
import urllib.error
import urllib.request
from typing import Any

import pytest

from agent_cli import a38
from agent_cli import a38_attribution_parity as parity
from agent_runner.github import approval_policy, attribution

MARKER = "qx7marker"
"""A part of every variable entry of these tests: it must never be printed."""
ORG = "DFXswiss"
ORG_PATH = f"/orgs/{ORG}/actions/variables/{parity.VARIABLE}"
REPOS = ("DFXswiss/agent", "DFXswiss/app")


def repo_path(repo: str) -> str:
    return f"/repos/{repo}/actions/variables/{parity.VARIABLE}"


def variable(**extra: list[str]) -> dict[str, Any]:
    """A variable whose entries the trusted set covers, each holding `MARKER` where the guard's match allows it, with
    `extra` entries added per key."""
    data = {
        "tool_tokens": [f"{MARKER}-claude", "openai"],
        "session_headers": ["Claude-Session"],
        "noreply_emails": ["noreply@anthropic.com"],
    }
    for key, entries in extra.items():
        data[key] = [*data[key], *entries]
    return {"name": parity.VARIABLE, "value": json.dumps(data)}


def fetch_of(answers: dict[str, Any]) -> parity.Fetch:
    """GitHub of `answers` (path -> JSON of a 200, or an int status, or an exception); a path not named is a 404."""

    def fetch(path: str) -> tuple[int | None, Any]:
        found = answers.get(path, 404)
        if isinstance(found, BaseException):
            raise found
        if isinstance(found, int):
            return found, None
        return 200, found

    return fetch


def checked(answers: dict[str, Any]) -> tuple[int, str]:
    out = io.StringIO()
    code = parity.run(ORG, REPOS, fetch_of(answers), out)
    text = out.getvalue()
    assert MARKER not in text.lower()
    return code, text


def test_a_variable_the_trusted_set_covers_passes_with_counts_and_the_digest() -> None:
    code, text = checked({ORG_PATH: variable()})
    assert code == 0
    assert text.splitlines() == [
        f"trusted digest: {attribution.TRUSTED_PATTERNS.version}",
        f"organization {ORG}: read",
        "  tool_tokens: entries=2 uncovered=0",
        "  session_headers: entries=1 uncovered=0",
        "  noreply_emails: entries=1 uncovered=0",
        f"repository {REPOS[0]}: absent",
        f"repository {REPOS[1]}: absent",
        "result: pass",
    ]
    assert checked({})[0] == 0  # nothing to cover: every variable verified absent


@pytest.mark.parametrize(
    ("key", "entry"),
    [
        ("tool_tokens", f"{MARKER}tool"),
        # the combining character U+0345 next to a trusted token: no boundary the guard keeps (it also reads it as a
        # letter), so the entry is uncovered
        ("tool_tokens", f"claude\u0345{MARKER}"),
        ("session_headers", f"{MARKER}-Session"),
        ("noreply_emails", f"bot@{MARKER}.example"),
        ("noreply_emails", "@anthropic.com"),  # a domain alone: the guard compares whole addresses
        ("noreply_emails", "xnoreply@anthropic.com"),  # contains a trusted address, is none
        ("noreply_emails", "noreply@anthropic.com.example"),
    ],
)
def test_an_uncovered_entry_fails_and_only_its_count_is_shown(key: str, entry: str) -> None:
    code, text = checked({ORG_PATH: variable(**{key: [entry]}), repo_path(REPOS[1]): variable()})
    assert code == 1
    (line,) = [line for line in text.splitlines() if "uncovered=1" in line]  # the organization's, of that key only
    assert line.startswith(f"  {key}: entries=")
    assert text.endswith("result: fail\n")
    assert entry.lower() not in text.lower()


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        (403, "unreadable 403"),
        (401, "unreadable 401"),
        (500, "unreadable 500"),
        ({"name": parity.VARIABLE}, "unreadable without a value"),
        ({"name": parity.VARIABLE, "value": json.dumps({f"{MARKER}key": [1]})}, "invalid"),
        ({"name": parity.VARIABLE, "value": f"not json {MARKER}"}, "invalid"),
        (RuntimeError(f"boom {MARKER}"), "error RuntimeError"),
    ],
)
def test_a_source_that_cannot_be_verified_fails_without_showing_anything_of_it(answer: Any, state: str) -> None:
    code, text = checked({ORG_PATH: answer})
    assert code == 1
    assert f"organization {ORG}: {state}\n" in text
    assert text.endswith("result: fail\n")


def test_no_answer_at_all_fails() -> None:
    out = io.StringIO()
    assert parity.run(ORG, (), lambda path: (None, None), out) == 1
    assert f"organization {ORG}: unreadable no answer" in out.getvalue()


def test_the_command_reads_with_the_callers_token_and_prints_counts_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tokens: list[str] = []

    def github_fetch(token: str) -> parity.Fetch:
        tokens.append(token)
        return fetch_of({ORG_PATH: variable(tool_tokens=[f"{MARKER}tool"])})

    monkeypatch.setattr(parity, "github_fetch", github_fetch)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    args = a38.build_parser().parse_args(["attribution-parity", "--org", ORG, "--repo", REPOS[0]])
    assert args.func(args) == 2  # no token
    assert "GH_TOKEN or GITHUB_TOKEN is required" in capsys.readouterr().err
    monkeypatch.setenv("GH_TOKEN", " token-of-the-caller ")
    assert args.func(args) == 1
    captured = capsys.readouterr()
    assert tokens == ["token-of-the-caller"]
    assert MARKER not in (captured.out + captured.err).lower()
    assert "token-of-the-caller" not in captured.out + captured.err
    assert "uncovered=1" in captured.out
    bad = a38.build_parser().parse_args(["attribution-parity", "--org", "not an org"])
    assert bad.func(bad) == 2


class Opened:
    """`urlopen`'s answer: a status and a body, as a context manager."""

    def __init__(self, status: int, body: bytes) -> None:
        self.status, self.body = status, body

    def __enter__(self) -> Opened:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


def fetched(monkeypatch: pytest.MonkeyPatch, outcome: Any) -> tuple[tuple[int | None, Any], list[Any]]:
    """`github_fetch(token)(path)` with only `urllib.request.urlopen` replaced: it answers `outcome` (an `Opened`) or
    raises it; the requests it was handed."""
    requests: list[Any] = []

    def urlopen(request: Any, timeout: float) -> Any:
        requests.append((request, timeout))
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return parity.github_fetch("token-1")(ORG_PATH), requests


def test_a_200_answer_is_its_json_read_with_the_callers_token(monkeypatch: pytest.MonkeyPatch) -> None:
    found, requests = fetched(monkeypatch, Opened(200, b'{"name": "x", "value": "y"}'))
    assert found == (200, {"name": "x", "value": "y"})
    ((request, timeout),) = requests
    assert request.full_url == parity.API + ORG_PATH
    assert request.get_method() == "GET"
    assert request.get_header("Authorization") == "Bearer token-1"
    assert timeout == parity.TIMEOUT_S


@pytest.mark.parametrize("code", [404, 403])
def test_a_refusal_is_its_status_and_nothing_of_its_body(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    body = io.BytesIO(f'{{"message": "{MARKER}"}}'.encode())
    refusal = urllib.error.HTTPError(parity.API + ORG_PATH, code, "refused", email.message.Message(), body)
    found, _requests = fetched(monkeypatch, refusal)
    assert found == (code, None)
    assert body.closed  # closed unread


@pytest.mark.parametrize(
    "outcome",
    [
        urllib.error.URLError("unreachable"),
        OSError("reset"),
        Opened(200, b"not json"),
        Opened(200, b"\xff\xfe"),
    ],
)
def test_no_answer_or_no_json_is_no_status(monkeypatch: pytest.MonkeyPatch, outcome: Any) -> None:
    assert fetched(monkeypatch, outcome)[0] == (None, None)


def test_by_default_the_policys_repositories_of_the_organization_are_read() -> None:
    inline = approval_policy.load().a38_inline
    assert parity.policy_repositories(ORG) == [name for name in inline if name.startswith(f"{ORG}/")]
    assert parity.policy_repositories("someone-else") == []


def test_a_pattern_of_the_policy_is_never_read_as_a_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    """`a38.inline` may hold patterns (`DFXswiss/*`): a pattern names no variable to read, and another owner's
    repository is not the organization's; only the organization's exact names are returned."""
    policy = dataclasses.replace(
        approval_policy.load(), a38_inline=(f"{ORG}/*", f"{ORG}/agent", "someone-else/agent", f"{ORG}/app?")
    )
    monkeypatch.setattr(approval_policy, "load", lambda path=None: policy)
    assert parity.policy_repositories(ORG) == [f"{ORG}/agent"]
    assert parity.policy_repositories(ORG.lower()) == [f"{ORG}/agent"]
