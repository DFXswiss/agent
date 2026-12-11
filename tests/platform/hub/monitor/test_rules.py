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


def test_a_run_is_due_at_once_after_a_resume() -> None:
    started = NOW - timedelta(seconds=10)
    assert rules.due(started, 180, NOW, resumed_at=started + timedelta(seconds=1))
    assert rules.due(None, 180, NOW, resumed_at=NOW)
    # the run ordered after the resume ends it: the next one waits for the interval again
    assert not rules.due(started, 180, NOW, resumed_at=started)
    assert not rules.due(started, 180, NOW, resumed_at=started - timedelta(seconds=1))
    assert not rules.due(started, 180, NOW, resumed_at=None)


def test_new_changed_and_cleared() -> None:
    current = [_open("known"), _open("moved", fingerprint="old"), _open("gone"), _open("quiet", severity="info")]
    reported = [
        Reported("known", "f", "warn"),
        Reported("moved", "new", "warn"),
        Reported("fresh", "x", "critical"),
        Reported("fresh", "x", "critical"),  # the same digest twice counts once
        Reported("note", "y", "info"),
    ]
    found = rules.classify(current, reported, now=NOW, mutes={})
    assert [(item.item.digest, item.muted_until, item.quiet) for item in found.opened] == [
        ("fresh", None, False),
        ("note", None, True),
    ]
    assert [(item.hit.digest, item.item.fingerprint, item.quiet) for item in found.changed] == [("moved", "new", False)]
    assert [(item.hit.digest, item.quiet) for item in found.cleared] == [("gone", False), ("quiet", True)]


def test_a_severity_change_is_a_change() -> None:
    found = rules.classify([_open("a")], [Reported("a", "f", "critical")], now=NOW, mutes={})
    assert [item.quiet for item in found.changed] == [False]


def test_acknowledged_info_and_muted_hits_are_quiet() -> None:
    later = NOW + timedelta(hours=1)
    current = [
        _open("acked", acked=True),
        _open("muted", muted=later),
        _open("muted-gone", muted=later),
        _open("expired", muted=NOW - timedelta(seconds=1)),
        _open("to-info"),
    ]
    reported = [
        Reported("acked", "other", "warn"),
        Reported("muted", "other", "warn"),
        Reported("expired", "other", "warn"),
        Reported("to-info", "f", "info"),
        Reported("again", "x", "warn"),
        Reported("lapsed", "x", "warn"),
    ]
    mutes = {"again": later, "lapsed": NOW - timedelta(minutes=1)}
    found = rules.classify(current, reported, now=NOW, mutes=mutes)
    assert [(item.item.digest, item.muted_until, item.quiet) for item in found.opened] == [
        ("again", later, True),
        ("lapsed", None, False),
    ]
    assert [(item.hit.digest, item.quiet) for item in found.changed] == [
        ("acked", True),
        ("muted", True),
        ("expired", False),
        ("to-info", True),
    ]
    assert [(item.hit.digest, item.quiet) for item in found.cleared] == [("muted-gone", True)]


def test_nothing_reported_and_nothing_open() -> None:
    found = rules.classify([], [], now=NOW, mutes={})
    assert (found.opened, found.changed, found.cleared) == ([], [], [])
