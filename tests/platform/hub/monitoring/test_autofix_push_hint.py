"""U-HUB-autofix (ADR-1088 section 2 point 3): a stored `push` delivery of GitHub's webhooks hints the devices that
watch a linked pull request with auto-fix in effect (`agent_hub.autofix.store.push_devices`, which
`tests/platform/hub/autofix/test_autofix.py` tests with its gap), only while the feature `auto_fix_conflicts` is on.

Red on the old state: a push to a base reached the watch only with the device's next tick (120 s).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_doubles.github import webhooks as gh
from agent_hub.autofix import store as autofix
from agent_hub.crypto.ids import uuid7
from agent_hub.stream import publish
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_webhooks import SHA, create, published, repo, secret_of, send

__all__ = ["published"]
WATCHING = UUID(uuid7())


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The calls of `push_devices`, which names the device `WATCHING`."""
    calls: list[Any] = []

    def devices(connection: Any, *, now: Any, online_seconds: int) -> list[UUID]:
        calls.append((now, online_seconds))
        return [WATCHING]

    monkeypatch.setattr(autofix, "push_devices", devices)
    return calls


def hinted(published: publish.MemoryPublisher) -> list[UUID]:
    return [item.audience.id for item in published.items() if item.frame == autofix.HINT]


def test_a_stored_push_hints_the_devices_that_watch_with_auto_fix(
    watch: Watch, published: publish.MemoryPublisher, asked: list[Any]
) -> None:
    hook = create(admin(watch), watch=watch)
    delivery = gh.deliver("push", gh.push(repo(), "refs/heads/main", "0" * 40, SHA, 1000), secret_of(hook))
    assert send(watch, delivery).status_code == 200
    assert hinted(published) == [WATCHING]
    assert len(asked) == 1
    # a replay stores nothing and hints nothing
    published.clear()
    assert send(watch, delivery, checked=False).status_code == 409
    assert hinted(published) == []
    assert len(asked) == 1


@switched_off
def test_without_the_feature_a_push_hints_no_watching_device(
    watch: Watch, published: publish.MemoryPublisher, asked: list[Any]
) -> None:
    hook = create(admin(watch), watch=watch)
    delivery = gh.deliver("push", gh.push(repo(), "refs/heads/main", "0" * 40, SHA, 1000), secret_of(hook))
    assert send(watch, delivery).status_code == 200
    assert (hinted(published), asked) == ([], [])
