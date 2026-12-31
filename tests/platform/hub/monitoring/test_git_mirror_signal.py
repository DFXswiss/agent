"""U-HUB-webhooks (ADR-4717): the relay of the stored deliveries names each one to the Git mirror's signal once it is
committed - also the events no reader of the hub uses -, and a mirror that does not answer holds nothing up."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace

import httpx
import pytest

from agent_doubles.github import webhooks as gh
from agent_hub.config import GitMirror
from agent_hub.gitmirror import signal
from agent_hub.webhooks import store
from tests.platform.hub.gitmirror.test_signal import Mirror
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_webhooks import create, post, relayed, repo, secret_of

ORIGIN = "http://mirror.example:8095"


@pytest.fixture
def mirrored(watch: Watch) -> Iterator[Watch]:
    """The hub of `watch` with a Git mirror that covers `dfx-org/agent`."""
    state = watch.hub.app.state
    original = state.hub
    mirror = GitMirror(ORIGIN, frozenset({"dfx-org/agent"}))
    state.hub = replace(original, config=replace(original.config, git_mirror=mirror))
    yield watch
    state.hub = original


def test_each_relayed_delivery_that_changes_refs_signals_its_repository(
    mirrored: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    noted: list[tuple[str, str | None, str | None]] = []
    monkeypatch.setattr(signal, "note", lambda _context, event, action, repo: noted.append((event, action, repo)))
    secret = secret_of(create(admin(mirrored), watch=mirrored))
    found = repo()
    sent = [("push", None), ("create", None), ("delete", None), ("pull_request", "synchronize"), ("issues", "opened")]
    for event, action in sent:
        payload = gh.event_payload(event, found, action)
        assert post(mirrored, gh.deliver(event, payload, secret)).status_code == 200
    assert relayed(mirrored) == len(sent)
    assert noted == [(event, action, "dfx-org/agent") for event, action in sent]


@pytest.mark.parametrize("down", [False, True])
def test_the_relay_goes_on_whatever_the_mirror_answers(
    mirrored: Watch, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, down: bool
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content) == {"repo": "dfx-org/agent"}
        if down:
            raise httpx.ConnectError("refused")
        return httpx.Response(202)

    mirror = Mirror(answer)
    request.addfinalizer(mirror.sender.close)
    monkeypatch.setattr(signal, "SENDER", mirror.sender)
    secret = secret_of(create(admin(mirrored), watch=mirrored))
    for name in ("Agent", "Elsewhere"):
        payload = gh.event_payload("push", repo(name=name))
        assert post(mirrored, gh.deliver("push", payload, secret)).status_code == 200
    assert relayed(mirrored) == 2
    mirror.counted(*((0, 1) if down else (1, 0)))
    with mirrored.hub.pool.connection() as connection:
        assert store.next_step(connection) == (2, None)
