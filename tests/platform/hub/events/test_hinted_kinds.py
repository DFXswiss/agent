"""ADR-1191, ADR-820: the hub's one list of kinds it hints a device for (`agent_hub.events.notify.HINTED_KINDS`) and
the runner's consumers, kept in step (a consistency test of closed lists, without a database)."""

from __future__ import annotations

from agent_hub.device import pull
from agent_hub.events import notify, watched
from agent_runner.inbox.dispatch import consumers


def test_every_kind_a_runner_consumes_is_hinted() -> None:
    """The hub hints only the kinds a device consumes, so a consumer of the runner (discovered from
    `agent_runner/<area>/consumers.py` as the inbox discovers them) whose kind is not in `HINTED_KINDS` would wait for
    the runner's period instead of its hint. Only the kinds every reader fetches by name (`FETCHED_KINDS`) have none. A
    new consumer kind fails here until one of the hub's lists names it."""
    consumed = frozenset().union(*(consumer.kinds for consumer in consumers()))
    assert consumed, "no consumer discovered"
    assert sorted(consumed - notify.HINTED_KINDS) == sorted(notify.FETCHED_KINDS)
    assert notify.HINTED_KINDS.isdisjoint(notify.FETCHED_KINDS)


def test_every_hinted_kind_is_one_a_device_pull_returns() -> None:
    """A hint for a kind the pull never returns would wake a pull for nothing: every hinted kind is served to devices
    by its scope's pull, and none is watched (browsers only, ADR-085)."""
    assert notify.HINTED_KINDS <= pull.WG_KINDS | pull.ORG_KINDS
    assert not notify.HINTED_KINDS & watched.KINDS
