"""U-HUB-vnc (passes): the pass that hands one screen to the helper (ADR-106 section 3a) opens exactly its request,
once and within its time, a new one replaces the one before, and the hub keeps no pass it issued."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from agent_hub.vnc.passes import PASS_BYTES, PASS_SECONDS, Passes

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
LAST = NOW + timedelta(seconds=PASS_SECONDS) - timedelta(milliseconds=1)
REQUEST, OTHER = uuid.UUID(int=1), uuid.UUID(int=2)


def test_a_pass_opens_its_request_once() -> None:
    passes = Passes()
    token = passes.issue(REQUEST, NOW)
    assert len(token) == PASS_BYTES
    assert not passes.spend(OTHER, token, NOW)  # another request
    assert not passes.spend(REQUEST, bytes(PASS_BYTES), NOW)  # a wrong pass uses up nothing
    assert passes.spend(REQUEST, token, LAST)
    assert not passes.spend(REQUEST, token, LAST)


def test_a_pass_ends_with_its_time() -> None:
    passes = Passes()
    token = passes.issue(REQUEST, NOW)
    assert not passes.spend(REQUEST, token, NOW + timedelta(seconds=PASS_SECONDS))


def test_a_new_pass_replaces_the_one_before() -> None:
    passes = Passes()
    first, second = passes.issue(REQUEST, NOW), passes.issue(REQUEST, NOW)
    assert not passes.spend(REQUEST, first, NOW)
    assert passes.spend(REQUEST, second, NOW)


def test_the_hub_keeps_no_pass_and_drops_the_expired_ones() -> None:
    passes = Passes()
    token = passes.issue(REQUEST, NOW)
    assert token not in [digest for digest, _until in passes._open.values()]
    passes.issue(OTHER, NOW + timedelta(seconds=PASS_SECONDS))
    assert list(passes._open) == [OTHER]
