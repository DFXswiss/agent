"""U-HUB-github-events-feed: the feed of GitHub events answers in one statement of its own, with the answer develop's
five statements gave, on two pages of the feed and one read per position. The response time at production's volume is
measured by `test_github_events_feed_timing.py`, whose scene and reads this file uses."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.webhooks import store
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_github_events_feed_timing import feed_scene, reads


def test_the_feed_answers_in_one_statement(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    newest = feed_scene(watch, owner, 2 * store.FEED_LIMIT)
    reads(watch, monkeypatch, newest, rounds=1, warm=1, calls=1)
