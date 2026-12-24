"""A pre-check whose identity could not be opened for a moment is held, not refused (`precheck.access_failed`).

Test (a) of 2026-12-23, gap 12: five `github.commit` were refused with `upstream_error` "The repository could not be
checked at GitHub." while reads worked. A failure of the moment - the hub that could not hand the identity's token
(`ops.identity_body` turns `HubTransportError` into a retryable `unreachable`) - did not mark the step's note
transient (`quota.Note.transient`), so the pipeline refused the operation instead of holding it (`github_unavailable`)
and checking it again by itself. `github.commit`, `github.checkout`, `github.push` and the others built on
`access.client` open GitHub there, the other types in `precheck.connection` and `precheck.repo_access`."""

from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import access, commit, identity, ops, precheck, quota, reach
from agent_runner.github.client import GitHubError
from agent_runner.operations.extensions import CheckFailed

REPO = "invented-org/invented-repo"


class _Failing:
    """An identity client that does not open: `ops.identity_body` raises the error on entering."""

    def __init__(self, error: GitHubError) -> None:
        self.error = error

    async def __aenter__(self) -> Any:
        raise self.error

    async def __aexit__(self, *_args: object) -> None:
        return None


async def _through_access(request: Any) -> None:
    async with access.client(request):
        pass


def _checked(check: Any, monkeypatch: pytest.MonkeyPatch, error: GitHubError) -> tuple[CheckFailed, quota.Note]:
    monkeypatch.setattr(ops, "identity_client", lambda *_args: _Failing(error))
    monkeypatch.setattr(identity, "current", lambda: SimpleNamespace(data=dict))
    request: Any = SimpleNamespace(
        params={"repo": REPO}, operation=SimpleNamespace(type="github.commit"), context=None, settings=None
    )
    note = quota.Note()
    token = quota.NOTE.set(note)
    try:
        with pytest.raises(CheckFailed) as failed:
            asyncio.run(check(request))
    finally:
        quota.NOTE.reset(token)
    return failed.value, note


CHECKS = [_through_access, precheck.repo_access, precheck.connection]


def test_the_commit_pre_check_opens_github_through_access_client() -> None:
    """The path of gap 12: `github.commit`'s pre-check uses `access.client`, which this file drives."""
    assert "access.client(" in inspect.getsource(commit)


@pytest.mark.parametrize("check", CHECKS)
def test_a_token_the_hub_could_not_hand_marks_the_step_transient(monkeypatch: pytest.MonkeyPatch, check: Any) -> None:
    refused, note = _checked(check, monkeypatch, GitHubError("unreachable", retryable=True))
    assert (refused.code, refused.message) == ("upstream_error", precheck.ACCESS_FAILED)
    assert note.transient  # the pipeline holds it as `github_unavailable` and checks it again


@pytest.mark.parametrize("check", CHECKS)
def test_a_lasting_failure_is_refused_as_before(monkeypatch: pytest.MonkeyPatch, check: Any) -> None:
    refused, note = _checked(check, monkeypatch, GitHubError("unprocessable", status=422))
    assert (refused.code, refused.message) == ("upstream_error", precheck.ACCESS_FAILED)
    assert not note.transient


def test_an_organisation_that_requires_sso_is_named_and_not_held(monkeypatch: pytest.MonkeyPatch) -> None:
    refused, note = _checked(_through_access, monkeypatch, GitHubError("forbidden", status=403, sso=True))
    assert (refused.code, refused.message) == ("upstream_error", ops.SSO_REQUIRED)
    assert not note.transient


@pytest.mark.parametrize(
    ("error", "expected", "transient"),
    [
        (GitHubError("forbidden", status=403, sso=True), ("upstream_error", ops.SSO_REQUIRED), False),
        (GitHubError("unreachable", retryable=True), ("upstream_error", precheck.ACCESS_FAILED), True),
        (GitHubError("unprocessable", status=422), ("upstream_error", precheck.ACCESS_FAILED), False),
    ],
)
def test_the_owner_s_own_connection_holds_only_a_failure_of_the_moment(
    monkeypatch: pytest.MonkeyPatch, error: GitHubError, expected: tuple[str, str], transient: bool
) -> None:
    """`verified_connection` (`github.request_connection`): `GET /user` with the owner's own record; SSO keeps its own
    sentence and is not held, a failure of the moment is held, a lasting one refused."""
    monkeypatch.setattr(ops, "actor_client", lambda *_args: _Failing(error))
    refused, note = _checked(precheck.verified_connection, monkeypatch, error)
    assert (refused.code, refused.message) == expected
    assert note.transient is transient


class _Opened:
    """An identity client that opens; the block's own request fails."""

    async def __aenter__(self) -> Any:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None


def test_a_refusal_of_a_read_inside_the_block_names_the_repository_check_s_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`access.client`: a `403` of a later read in the block is what the repository check would answer for it
    (`reach.forbidden`, with the opened client and the repository), never held."""
    opened = _Opened()
    denied = GitHubError("forbidden", status=403)
    step = CheckFailed("repo_not_accessible", message="named step")
    calls: list[tuple[Any, object, GitHubError]] = []

    def forbidden(client: Any, repo: object, error: GitHubError) -> CheckFailed:
        calls.append((client, repo, error))
        return step

    async def read_in_block(request: Any) -> None:
        async with access.client(request):
            raise denied

    monkeypatch.setattr(reach, "forbidden", forbidden)
    monkeypatch.setattr(ops, "identity_client", lambda *_args: opened)
    monkeypatch.setattr(identity, "current", lambda: SimpleNamespace(data=dict))
    request: Any = SimpleNamespace(params={"repo": REPO}, operation=SimpleNamespace(type="github.commit"), context=None)
    note = quota.Note()
    token = quota.NOTE.set(note)
    try:
        with pytest.raises(CheckFailed) as failed:
            asyncio.run(read_in_block(request))
    finally:
        quota.NOTE.reset(token)
    assert failed.value is step
    assert calls == [(opened, REPO, denied)]
    assert not note.transient
