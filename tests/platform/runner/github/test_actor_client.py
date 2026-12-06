"""U-RUN-github: `ops.actor_client` when the acting user's GitHub credential cannot be opened. A hub that does not
answer (`HubTransportError`) is GitHub's retryable `unreachable`, so the operation waits and goes on; a credential
that is missing or refused (`CredentialUnavailable`, `HubRefusal`) is `NotConnected`."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.credentials import acting
from agent_runner.github import ops
from agent_runner.github.client import GitHubError
from agent_runner.sync.http import HubRefusal, HubTransportError


class Unopened:
    """`acting.opened` for a credential that cannot be opened: entering it raises `failure`."""

    def __init__(self, failure: Exception) -> None:
        self.failure = failure

    async def __aenter__(self) -> dict[str, Any]:
        raise self.failure

    async def __aexit__(self, *_exc: object) -> None:  # pragma: no cover - never entered
        return None


def opening(failure: Exception) -> Any:
    return lambda *_args: Unopened(failure)


async def enter(operation: Any) -> None:
    async with ops.actor_client(SimpleNamespace(), operation):
        pass  # pragma: no cover - the credential never opens


def test_a_hub_that_does_not_answer_is_a_retryable_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(acting, "opened", opening(HubTransportError("hub_unreachable")))
    operation = SimpleNamespace(actor_id="alice", type="github.push", params={"repo": "octo-org/hello"})
    with pytest.raises(GitHubError) as failed:
        asyncio.run(enter(operation))
    assert (failed.value.kind, failed.value.retryable) == ("unreachable", True)
    # the data client of an operation without `github_identity` opens the acting user's credential the same way
    with pytest.raises(GitHubError) as through:
        asyncio.run(_data(operation))
    assert (through.value.kind, through.value.retryable) == ("unreachable", True)


async def _data(operation: Any) -> None:
    async with ops.data_client(SimpleNamespace(), operation, {}):
        pass  # pragma: no cover - the credential never opens


def test_a_refused_credential_is_not_connected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(acting, "opened", opening(HubRefusal(403, "forbidden")))
    with pytest.raises(ops.NotConnected):
        asyncio.run(enter(SimpleNamespace(actor_id="alice", type="github.push", params={})))
