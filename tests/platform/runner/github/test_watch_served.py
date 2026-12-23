"""U-RUN-github (ADR-2032, the hub's switch `rounds_from_hub`): what the conflict watch keeps of the hub's state for the
outcome round (`agent_runner.github.watch`, step 11: `_hub_pull`, `_keep_served`, `served_outcome`).

The hub decides how long a served state counts (`served_until`); the device keeps no time of its own and only compares
that time with its clock.

Red on the old state: the watch kept nothing of the hub's `pull` beyond its own round, so the outcome round read every
pull request at GitHub (`GET /repos/{r}/pulls/{n}`, inventory row B-032) also where the hub already served its end.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import watch

REPO, NUMBER = "example-org/example-repo", 17
KEY = ("0193002d-0000-7000-8000-000000000010", 1, "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAE")
NOW = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
UNTIL = NOW + timedelta(seconds=60)
"""The hub's `served_until` of the served states below: a minute after `NOW`."""
UNTIL_TEXT = "2026-12-23T10:01:00.000Z"
MERGED_AT = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)


def pull(state: str = "merged", **extra: Any) -> dict[str, Any]:
    """The `pull` of an assignment item as the hub names it."""
    return {
        "repo": REPO,
        "number": NUMBER,
        "state": state,
        "head": "feature",
        "head_sha": "a" * 40,
        "base": "develop",
        "base_sha": None,
        "text_due": False,
        "text_mark": "c" * 64,
        **extra,
    }


def link(hub: watch.HubPull | None) -> watch.Link:
    wg_id, epoch, tag = KEY
    return watch.Link(wg_id, epoch, tag, "task", "session", REPO, NUMBER, None, b"k", b"m", core=True, hub=hub)


def parsed(state: str = "merged", **extra: Any) -> watch.HubPull:
    found = watch._hub_pull(pull(state, **extra), REPO, NUMBER)
    assert found is not None
    return found


def test_the_hubs_end_is_parsed_only_where_the_hub_names_its_time() -> None:
    older = parsed()
    assert (older.served_until, older.ended_at) == (None, None)  # an older hub or the switch off
    named = parsed(ended_at="2026-12-23T09:00:00.000Z", served_until=UNTIL_TEXT)
    assert (named.served_until, named.ended_at) == (UNTIL, MERGED_AT)
    # an end without the hub's `served_until` is not served at all
    assert parsed(ended_at="2026-12-23T09:00:00.000Z").ended_at is None
    # nor one whose `served_until` does not parse
    assert parsed(ended_at="2026-12-23T09:00:00.000Z", served_until="soon").served_until is None
    timeless = parsed(ended_at=None, served_until=UNTIL_TEXT)
    assert (timeless.served_until, timeless.ended_at) == (UNTIL, None)
    # an open state never carries an end, whatever the field says
    opened = parsed("clean", ended_at="2026-12-23T09:00:00.000Z", served_until=UNTIL_TEXT)
    assert (opened.served_until, opened.ended_at) == (UNTIL, None)
    # nor a close: only a merge is final
    closed = parsed("closed", ended_at="2026-12-23T09:00:00.000Z", served_until=UNTIL_TEXT)
    assert (closed.served_until, closed.ended_at) == (UNTIL, None)


def test_only_a_served_state_is_kept_and_only_until_the_hubs_time() -> None:
    kept = watch.memory(SimpleNamespace())
    watch._keep_served(kept, [link(parsed())], NOW)
    assert kept.served == {}  # the hub named no `served_until`: nothing for the outcome round
    watch._keep_served(kept, [link(parsed("clean", ended_at=None, served_until=UNTIL_TEXT))], NOW)
    assert kept.served == {KEY: ("clean", None, UNTIL)}
    watch._keep_served(kept, [link(None)], NOW)  # the hub serves no state now (its reader's row is not current)
    assert kept.served == {}
    watch._keep_served(kept, [link(parsed("closed", ended_at=None, served_until=UNTIL_TEXT))], NOW)
    watch._keep_served(kept, [link(None)], NOW)  # a close is no merge: dropped like an open state
    assert kept.served == {}
    watch._keep_served(kept, [link(parsed(ended_at="2026-12-23T09:00:00.000Z", served_until=UNTIL_TEXT))], NOW)
    watch._keep_served(kept, [link(None)], NOW)  # a merge stays: the merged link leaves the assignment after its report
    assert kept.served == {KEY: ("merged", MERGED_AT, UNTIL)}
    watch._keep_served(kept, [], UNTIL)
    assert kept.served == {KEY: ("merged", MERGED_AT, UNTIL)}  # still the hub's time
    watch._keep_served(kept, [], UNTIL + timedelta(microseconds=1))
    assert kept.served == {}  # past the hub's `served_until`: gone, so the map never grows


@pytest.mark.parametrize(
    ("entry", "now", "expected"),
    [
        (("merged", MERGED_AT, UNTIL), NOW, ("merged", MERGED_AT)),
        (("merged", MERGED_AT, UNTIL), UNTIL, ("merged", MERGED_AT)),  # up to the hub's time itself
        (("merged", MERGED_AT, UNTIL), UNTIL + timedelta(seconds=1), None),  # past it: the round reads GitHub
        (("closed", MERGED_AT, UNTIL), NOW, None),  # never a close: a pull request may be reopened, one read as before
        (("merged", None, UNTIL), NOW, None),  # never an end without GitHub's time
        (("clean", None, UNTIL), UNTIL, ("open", None)),
        (("conflict", None, UNTIL), UNTIL + timedelta(seconds=1), None),  # outdated by the hub's time
        (None, NOW, None),  # nothing served
    ],
)
def test_the_outcome_round_takes_only_a_whole_state_before_the_hubs_time(
    entry: tuple[str, datetime | None, datetime] | None, now: datetime, expected: tuple[str, datetime | None] | None
) -> None:
    context = SimpleNamespace()
    if entry is not None:
        watch.memory(context).served[KEY] = entry
    assert watch.served_outcome(context, KEY, now) == expected
