"""U-RUN-github (ADR-2032, the hub's switch `rounds_from_hub`): what the conflict watch keeps of the hub's state for the
outcome round (`agent_runner.github.watch`, step 11: `_hub_pull`, `_keep_served`, `served_outcome`).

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


def test_the_hubs_end_is_parsed_only_where_the_hub_names_it() -> None:
    older = watch._hub_pull(pull(), REPO, NUMBER)
    assert older is not None
    assert (older.ends, older.ended_at) == (False, None)  # an older hub or the switch off
    named = watch._hub_pull(pull(ended_at="2026-12-23T09:00:00.000Z"), REPO, NUMBER)
    assert named is not None
    assert (named.ends, named.ended_at) == (True, datetime(2026, 12, 23, 9, 0, tzinfo=UTC))
    timeless = watch._hub_pull(pull(ended_at=None), REPO, NUMBER)
    assert timeless is not None
    assert (timeless.ends, timeless.ended_at) == (True, None)
    # an open state never carries an end, whatever the field says
    opened = watch._hub_pull(pull("clean", ended_at="2026-12-23T09:00:00.000Z"), REPO, NUMBER)
    assert opened is not None
    assert (opened.ends, opened.ended_at) == (True, None)
    # nor a close: only a merge is final
    closed = watch._hub_pull(pull("closed", ended_at="2026-12-23T09:00:00.000Z"), REPO, NUMBER)
    assert closed is not None
    assert (closed.ends, closed.ended_at) == (True, None)


def test_only_a_named_end_is_kept_and_an_open_state_only_while_served() -> None:
    context = SimpleNamespace()
    kept = watch.memory(context)
    watch._keep_served(kept, [link(watch._hub_pull(pull(), REPO, NUMBER))], NOW)
    assert kept.served == {}  # the hub named no `ended_at`: nothing for the outcome round
    watch._keep_served(kept, [link(watch._hub_pull(pull("clean", ended_at=None), REPO, NUMBER))], NOW)
    assert kept.served == {KEY: ("clean", None, NOW)}
    watch._keep_served(kept, [link(None)], NOW)  # the hub serves no state now (its reader's row is not current)
    assert kept.served == {}
    watch._keep_served(kept, [link(watch._hub_pull(pull("closed", ended_at=None), REPO, NUMBER))], NOW)
    watch._keep_served(kept, [link(None)], NOW)  # a close is no merge: dropped like an open state
    assert kept.served == {}
    at = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
    watch._keep_served(kept, [link(watch._hub_pull(pull(ended_at="2026-12-23T09:00:00.000Z"), REPO, NUMBER))], NOW)
    watch._keep_served(kept, [link(None)], NOW)  # a merge stays: the merged link leaves the assignment after its report
    assert kept.served == {KEY: ("merged", at, NOW)}
    later = NOW + timedelta(seconds=watch.SERVED_KEEP_S + 1)
    watch._keep_served(kept, [], later)
    assert kept.served == {}  # bounded: no round took it for `SERVED_KEEP_S`


@pytest.mark.parametrize(
    ("entry", "age_s", "expected"),
    [
        (("merged", NOW, NOW), 0.0, ("merged", NOW)),
        (("merged", NOW, NOW), watch.SERVED_FRESH_S * 10, ("merged", NOW)),  # a merge does not age within the keep
        (("closed", NOW, NOW), 0.0, None),  # never a close: a pull request may be reopened, one read as before
        (("merged", None, NOW), 0.0, None),  # never an end without GitHub's time
        (("clean", None, NOW), watch.SERVED_FRESH_S, ("open", None)),
        (("conflict", None, NOW), watch.SERVED_FRESH_S + 1, None),  # outdated: the round reads it itself
        (None, 0.0, None),  # nothing served
    ],
)
def test_the_outcome_round_takes_only_a_current_and_whole_state(
    entry: tuple[str, datetime | None, datetime] | None, age_s: float, expected: tuple[str, datetime | None] | None
) -> None:
    context = SimpleNamespace()
    if entry is not None:
        watch.memory(context).served[KEY] = entry
    assert watch.served_outcome(context, KEY, NOW + timedelta(seconds=age_s)) == expected
