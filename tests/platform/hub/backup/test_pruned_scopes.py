"""U-HUB-backup (pruned terminal events): a restore accepts exactly the gaps `event_pruned` accounts for (HOT-37,
ADR-111 section 2; migration 0048). The signatures of the kept events are checked as before (`verify_event`, the
signed-export tests of `test_restore.py`); here only the sequence rules are under test."""

from __future__ import annotations

from functools import reduce
from operator import xor
from typing import Any

import pytest

from agent_hub.backup import restore

SCOPE = "01930037-0000-7000-8000-000000000002"


@pytest.fixture(autouse=True)
def _signatures_checked_elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(restore, "verify_event", lambda row, logs: None)


def rows(*seqs: int) -> list[dict[str, Any]]:
    return [{"scope_id": SCOPE, "scope_seq": seq} for seq in seqs]


def head(seq: int) -> list[dict[str, Any]]:
    return [{"scope_id": SCOPE, "seq": seq}]


def pruned(*seqs: int, events: int | None = None) -> list[dict[str, Any]]:
    count = len(seqs) if events is None else events
    return [{"scope_id": SCOPE, "events": count, "seq_xor": reduce(xor, seqs, 0), "bytes": 100 * len(seqs)}]


def check(kept: list[dict[str, Any]], heads: list[dict[str, Any]], gone: list[dict[str, Any]]) -> str | None:
    try:
        restore.verify_events(kept, heads, {}, gone)
    except restore.RestoreFailed as failed:
        return str(failed)
    return None


@pytest.mark.parametrize("through", range(1, 9))
def test_the_xor_of_one_to_the_head(through: int) -> None:
    assert restore._xor_through(through) == reduce(xor, range(1, through + 1))


def test_accounted_gaps_pass() -> None:
    assert check(rows(1, 2, 3), head(3), []) is None
    assert check(rows(1, 4, 6), head(6), pruned(2, 3, 5)) is None
    assert check(rows(4), head(5), pruned(1, 2, 3, 5)) is None  # the newest went too
    assert check([], head(2), pruned(1, 2)) is None  # a scope of terminal output only


@pytest.mark.parametrize(
    ("kept", "heads", "gone", "step"),
    [
        (rows(1, 3), head(3), [], "scope_seq"),  # a gap nothing accounts for
        (rows(1, 2), head(3), [], "scope_head"),  # the head beyond the newest event
        (rows(1, 2, 3), head(2), [], "scope_head"),  # an event beyond the head
        (rows(1, 4), head(4), pruned(2, 3, events=1), "scope_head"),  # the count does not add up
        (rows(1, 4), head(4), pruned(2, 2), "scope_seq"),  # the count adds up, the seqs do not
        (rows(2, 1), head(2), [], "scope_seq"),  # out of order
        (rows(1, 2), [], [], "scope_head"),  # no head
    ],
)
def test_other_gaps_are_refused(
    kept: list[dict[str, Any]], heads: list[dict[str, Any]], gone: list[dict[str, Any]], step: str
) -> None:
    assert check(kept, heads, gone) is not None
    assert step in str(check(kept, heads, gone))


def test_a_head_without_events_is_refused() -> None:
    assert "scope_head" in str(check([], head(2), []))
