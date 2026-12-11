"""U-HUB-monitor: the hub's decisions about a monitor without a database (ADR-940 sections 3, 4 and 6;
`agent_hub.monitor.rules`)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from agent_hub.monitor import rules
from agent_hub.monitor.rules import Open, Reported

NOW = datetime(2026, 12, 11, 14, 0, tzinfo=UTC)


def _open(
    digest: str, *, fingerprint: str = "f", severity: str = "warn", acked: bool = False, muted: datetime | None = None
) -> Open:
    return Open(f"id-{digest}", digest, fingerprint, severity, acked, muted)


def test_bounds_of_a_run() -> None:
    assert [rules.timeout_s(value) for value in (60, 180, 240, 86_400)] == [30, 90, 120, 120]
    assert rules.lost_after(90) == timedelta(seconds=150)
    assert rules.stale_after(60) == timedelta(seconds=600)
    assert rules.stale_after(600) == timedelta(seconds=1800)


def test_a_run_is_due_after_its_interval() -> None:
    assert rules.due(None, 180, NOW)
    assert not rules.due(NOW - timedelta(seconds=179), 180, NOW)
    assert rules.due(NOW - timedelta(seconds=180), 180, NOW)


def test_a_failed_run_changes_no_hit() -> None:
    found = rules.classify([_open("a")], [], ok=False, now=NOW, mutes={})
    assert (found.opened, found.changed, found.cleared, found.wakes) == ([], [], [], False)


def test_new_changed_known_and_cleared() -> None:
    current = [_open("known"), _open("moved", fingerprint="old"), _open("gone"), _open("quiet", severity="info")]
    reported = [
        Reported("known", "f", "warn"),
        Reported("moved", "new", "warn"),
        Reported("fresh", "x", "critical"),
        Reported("fresh", "x", "critical"),  # the same digest twice counts once
        Reported("note", "y", "info"),
    ]
    found = rules.classify(current, reported, ok=True, now=NOW, mutes={})
    assert [(item.digest, muted) for item, muted in found.opened] == [("fresh", None), ("note", None)]
    assert [(hit.digest, item.fingerprint) for hit, item in found.changed] == [("moved", "new")]
    assert [hit.digest for hit in found.cleared] == ["gone", "quiet"]
    assert (found.waking_new, found.waking_changed, found.waking_cleared) == (1, 1, 1)
    assert found.wakes


def test_a_severity_change_is_a_change() -> None:
    found = rules.classify([_open("a")], [Reported("a", "f", "critical")], ok=True, now=NOW, mutes={})
    assert (len(found.changed), found.waking_changed) == (1, 1)


def test_acknowledged_info_and_muted_hits_do_not_wake() -> None:
    later = NOW + timedelta(hours=1)
    current = [
        _open("acked", acked=True),
        _open("muted", muted=later),
        _open("muted-gone", muted=later),
        _open("expired", muted=NOW - timedelta(seconds=1)),
    ]
    reported = [
        Reported("acked", "other", "warn"),
        Reported("muted", "other", "warn"),
        Reported("expired", "other", "warn"),
        Reported("again", "x", "warn"),
        Reported("lapsed", "x", "warn"),
    ]
    mutes = {"again": later, "lapsed": NOW - timedelta(minutes=1)}
    found = rules.classify(current, reported, ok=True, now=NOW, mutes=mutes)
    assert [(item.digest, muted) for item, muted in found.opened] == [("again", later), ("lapsed", None)]
    assert [hit.digest for hit, _item in found.changed] == ["acked", "muted", "expired"]
    assert [hit.digest for hit in found.cleared] == ["muted-gone"]
    assert (found.waking_new, found.waking_changed, found.waking_cleared) == (1, 1, 0)


def test_nothing_reported_and_nothing_open() -> None:
    assert not rules.classify([], [], ok=True, now=NOW, mutes={}).wakes
