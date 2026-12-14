"""U-HUB-urgency (ADR-1148 sections 2 and 3): the rule holds a main session on the organization's subscriptions while
the figure of its variant is strictly below the threshold of its task's urgency (`low` 10, `normal` 6, `high` 3
percent, `urgent` never), releases it once the figure is back at the threshold and the hold lasted 15 minutes, and at
once for a raised urgency, no figure, the switch off, another access or a wait of its own. Nothing else is held."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.config import HubConfig
from agent_hub.features import Switches
from agent_hub.scheduler import settings
from agent_hub.subscriptions import summary
from agent_hub.subscriptions.summary import OrgFigure
from agent_hub.urgency import rule
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further
from tests.platform.hub.urgency.support import (
    Figures,
    figure_at,
    judged,
    no_platform,
    recorded,
    started,
    subject,
)

EPSILON = 0.01


def test_the_constants_of_the_rule() -> None:
    assert rule.THRESHOLDS == {"low": 10.0, "normal": 6.0, "high": 3.0}
    assert rule.HOLD_MIN == rule.HOLD_NEXT == timedelta(minutes=15)
    assert (rule.REASON, rule.TRIGGER) == ("urgency_hold", "urgency")
    assert rule.CAUSES == ("figure", "urgency", "no_figure", "switch_off", "access", "quota_wait", "ended")
    assert rule.URGENCIES == ("low", "normal", "high", "urgent")


@pytest.mark.parametrize("urgency", ["low", "normal", "high"])
@pytest.mark.parametrize(("offset", "held"), [(-EPSILON, True), (0.0, False), (EPSILON, False)])
def test_below_at_and_above_the_threshold(keys: Keys, urgency: str, offset: float, held: bool) -> None:
    """Strictly below the threshold holds; exactly at it and above it does not."""
    found = subject(keys, urgency=urgency)
    free = rule.THRESHOLDS[urgency] + offset
    verdict = judged(keys, found, free)
    assert (verdict.hold, verdict.cause, verdict.opened) == (held, None, None)
    assert (verdict.urgency, verdict.threshold, verdict.variant) == (urgency, rule.THRESHOLDS[urgency], "general")
    assert (verdict.free_percent, verdict.measured_at) == (free, found.now)
    assert verdict.until == (found.now + rule.HOLD_NEXT if held else None)
    assert verdict.differs is held


def test_urgent_is_never_held_and_reads_no_figure(keys: Keys) -> None:
    found = subject(keys, urgency="urgent")
    figures = Figures(0.0, found.now)
    with keys.hub.pool.connection() as connection:
        verdict = rule.judge(connection, found, on=True, platform=no_platform, figure=figures)
    assert (verdict.hold, verdict.cause, verdict.threshold, verdict.free_percent) == (False, None, None, None)
    assert figures.asked == []
    assert not verdict.differs


def test_the_variant_of_a_fable_session(keys: Keys) -> None:
    """A session on a model of the Fable family is judged by the Fable variant of the figure (section 1 point 3)."""
    found = subject(keys, fable=True)
    figures = Figures(1.0, found.now)
    with keys.hub.pool.connection() as connection:
        verdict = rule.judge(connection, found, on=True, platform=no_platform, figure=figures)
    assert (verdict.hold, verdict.variant) == (True, "fable")
    assert figures.asked == [(found.org, True)]
    assert subject(keys).variant == "general"


@pytest.mark.parametrize(
    "changes",
    [
        {"depth": 1},  # a subagent
        {"hosted": True},  # the hosted orchestrator
        {"obeys": False},  # a runner that does not carry the access orders out
        {"source": "own"},  # the owner's own subscription or API key (and the relay form)
        {"source": None},  # DFX access, or no access at all
        {"waits": True},  # a wait of its own
    ],
)
def test_sessions_that_are_never_held(keys: Keys, changes: dict[str, Any]) -> None:
    found = subject(keys, **changes)
    figures = Figures(0.0, found.now)
    with keys.hub.pool.connection() as connection:
        verdict = rule.judge(connection, found, on=True, platform=no_platform, figure=figures)
    assert (verdict.hold, verdict.cause, verdict.until) == (False, None, None)
    assert figures.asked == []


def test_a_token_file_of_the_operator_is_a_subscription_of_the_organization(keys: Keys) -> None:
    assert judged(keys, subject(keys, source="file"), 0.0).hold
    assert subject(keys, source="file").pooled
    assert subject(keys).pooled
    assert not subject(keys, source="own").pooled


def test_without_a_figure_nothing_is_held(keys: Keys) -> None:
    """Fail open (section 3 point 4)."""
    verdict = judged(keys, subject(keys, urgency="low"), None)
    assert (verdict.hold, verdict.cause, verdict.free_percent, verdict.measured_at) == (False, None, None, None)


def test_switched_off_nothing_is_held_and_no_figure_is_read(keys: Keys) -> None:
    found = subject(keys)
    figures = Figures(0.0, found.now)
    with keys.hub.pool.connection() as connection:
        verdict = rule.judge(connection, found, on=False, platform=no_platform, figure=figures)
    assert (verdict.hold, verdict.cause) == (False, None)
    assert figures.asked == []


def test_the_platform_state_of_the_pass_reaches_the_figure(keys: Keys) -> None:
    asked: list[Any] = []

    def platform(connection: Any) -> None:
        asked.append(connection)

    def figure(connection: Any, org: UUID, now: Any, state: Any, fable: bool) -> OrgFigure:
        asked.append(("figure", org, now, state, fable))
        return figure_at(50.0, now)

    found = subject(keys)
    with keys.hub.pool.connection() as connection:
        rule.judge(connection, found, on=True, platform=platform, figure=figure)
        assert asked == [connection, ("figure", found.org, found.now, None, False)]


# --- an open hold ---


def _held(keys: Keys, free: float = 5.0, **changes: Any) -> rule.Subject:
    """A main session of the scene held now with the figure `free`; its subject."""
    task, session = started(keys)
    found = subject(keys, session, task, **changes)
    assert recorded(keys, found, free).hold
    return found


def _later(keys: Keys, found: rule.Subject, seconds: float, **changes: Any) -> rule.Subject:
    keys.hub.clock.advance(seconds)
    return replace(found, now=keys.hub.clock(), **changes)


def test_a_hold_stands_while_the_figure_stays_below(keys: Keys) -> None:
    found = _held(keys)
    later = _later(keys, found, 3600)
    verdict = judged(keys, later, 5.99)
    assert (verdict.hold, verdict.cause, verdict.differs) == (True, None, False)
    assert verdict.opened is not None
    assert verdict.opened.held_at == found.now
    # the time of the next look keeps while it lies ahead (`recheck`)
    waiting = later.now + timedelta(minutes=5)
    assert judged(keys, replace(later, waiting=waiting), 1.0).until == waiting
    assert judged(keys, replace(later, waiting=later.now + timedelta(hours=1)), 1.0).until == later.now + rule.HOLD_NEXT


def test_the_minimum_hold_is_kept_then_the_figure_releases(keys: Keys) -> None:
    found = _held(keys)
    early = _later(keys, found, rule.HOLD_MIN.total_seconds() - 1)
    kept = judged(keys, early, 50.0)
    assert (kept.hold, kept.cause, kept.differs) == (True, None, False)
    assert kept.until == early.now + rule.HOLD_NEXT
    due = _later(keys, early, 1)
    # exactly at the threshold, the minimum hold passed: released
    released = judged(keys, due, 6.0)
    assert (released.hold, released.cause, released.free_percent, released.differs) == (False, "figure", 6.0, True)
    assert released.until is None


def test_a_raised_urgency_releases_at_once_when_the_figure_reaches_its_threshold(keys: Keys) -> None:
    found = _held(keys)
    raised = _later(keys, found, 60, urgency="high")
    verdict = judged(keys, raised, 4.0)
    assert (verdict.hold, verdict.cause, verdict.urgency, verdict.threshold) == (False, "urgency", "high", 3.0)
    # raised, but the figure is still below the new threshold: the hold stands
    assert judged(keys, raised, 2.0).hold
    # raised to `urgent`: released at once, no figure is read
    figures = Figures(0.0, raised.now)
    to_urgent = replace(raised, urgency="urgent")
    with keys.hub.pool.connection() as connection:
        urgent = rule.judge(connection, to_urgent, on=True, platform=no_platform, figure=figures)
    assert (urgent.hold, urgent.cause, urgent.free_percent, figures.asked) == (False, "urgency", None, [])


def test_a_lowered_urgency_is_no_raise(keys: Keys) -> None:
    found = _held(keys)
    lowered = _later(keys, found, 60, urgency="low")
    assert judged(keys, lowered, 8.0).hold  # 8 < 10
    # at the lowered threshold before the minimum hold: kept; after it, released by the figure
    assert judged(keys, lowered, 10.0).hold
    assert judged(keys, _later(keys, lowered, rule.HOLD_MIN.total_seconds()), 10.0).cause == "figure"


@pytest.mark.parametrize(
    ("changes", "on", "free", "cause"),
    [
        ({}, True, None, "no_figure"),
        ({}, False, 1.0, "switch_off"),
        ({"source": "own"}, True, 1.0, "access"),
        ({"source": None}, True, 1.0, "access"),
        ({"hosted": True}, True, 1.0, "access"),
        ({"obeys": False}, True, 1.0, "access"),
        ({"waits": True}, True, 1.0, "quota_wait"),
    ],
)
def test_an_open_hold_ends_at_once(
    keys: Keys, changes: dict[str, Any], on: bool, free: float | None, cause: str
) -> None:
    found = _held(keys)
    verdict = judged(keys, _later(keys, found, 1, **changes), free, on=on)
    assert (verdict.hold, verdict.cause, verdict.differs, verdict.until) == (False, cause, True, None)


def test_the_verdict_differs_only_when_a_hold_begins_or_ends(keys: Keys) -> None:
    found = _held(keys)
    with keys.hub.pool.connection() as connection:
        opened = rule.judge(connection, found, on=True, platform=no_platform, figure=Figures(1.0, found.now)).opened
    base = rule.Verdict(False, None, None, "normal", 6.0, "general", None, None, None)
    assert not base.differs
    assert replace(base, hold=True).differs
    assert replace(base, opened=opened).differs
    assert not replace(base, hold=True, opened=opened).differs


def test_the_raise_of_an_urgency() -> None:
    for before, after in (("low", "normal"), ("normal", "urgent"), ("low", "high")):
        assert rule.raised(before, after)
    for before, after in (("high", "normal"), ("normal", "normal")):
        assert not rule.raised(before, after)


def test_the_switch_is_read_from_the_bound_configuration(keys: Keys) -> None:
    assert rule.enabled()
    config: HubConfig = keys.hub.config
    settings.bind(replace(config, features=Switches("stg")))
    assert not rule.enabled()
    settings.unbind()
    assert not rule.enabled()


def test_the_figure_is_the_one_of_the_summary(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """`org_figure` and `org_figures` read the organization's rows once and its headline of a variant where
    `agent_hub.subscriptions.summary` computes them (section 1 point 2)."""
    asked: list[Any] = []
    rows = [object()]

    def org_rows(connection: Any, org: UUID, now: Any, platform: Any) -> list[Any]:
        asked.append(("rows", org, now, platform))
        return rows

    def org_figure(found: list[Any], now: Any, *, fable: bool) -> OrgFigure | None:
        asked.append(("figure", found is rows, fable))
        return figure_at(7.0, now) if fable else None

    monkeypatch.setattr(summary, "org_rows", org_rows)
    monkeypatch.setattr(summary, "org_figure", org_figure)
    org, now = UUID(keys.org), keys.hub.clock()
    read = ("rows", org, now, None)
    with keys.hub.pool.connection() as connection:
        assert rule.org_figure(connection, org, now, None, True) == figure_at(7.0, now)
        assert rule.org_figure(connection, org, now, None, False) is None
        assert asked == [read, ("figure", True, True), read, ("figure", True, False)]
        asked.clear()
        assert rule.org_figures(connection, org, now, None) == (None, figure_at(7.0, now))
        assert asked == [read, ("figure", True, False), ("figure", True, True)]


def test_the_rule_through_the_real_figure_of_the_organization(keys: Keys) -> None:
    """Without a stand-in: a further subscription released for the organization whose five-hour window is 95 % full
    makes the organization's figure 5 %, which holds a task of urgency `normal` and not one of urgency `high`."""
    _further(keys, keys.bill.scene.writer.id, 95.0)
    found = subject(keys)
    with keys.hub.pool.connection() as connection:
        held = rule.judge(connection, found, on=True, platform=no_platform)
        kept = rule.judge(connection, replace(found, urgency="high"), on=True, platform=no_platform)
        general, fable = rule.org_figures(connection, found.org, found.now, None)
    assert (held.hold, kept.hold) == (True, False)
    assert held.free_percent == kept.free_percent == pytest.approx(5.0)
    assert general is not None
    assert fable is not None
    assert general.free_percent == fable.free_percent == pytest.approx(5.0)
    # an organization without a subscription has no figure: nothing is held
    with keys.hub.pool.connection() as connection:
        assert rule.org_figure(connection, UUID(int=7), found.now, None, False) is None
