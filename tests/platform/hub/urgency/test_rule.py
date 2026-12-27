"""U-HUB-urgency (ADR-1148 sections 2 and 3): the rule holds a main session on the organization's subscriptions while
the figure of its variant is strictly below the threshold of its task's urgency (`low` 10, `normal` 6, `high` 3
percent, `urgent` never), releases it once the figure is back at the threshold and the hold lasted 15 minutes, and at
once in the decision made for a raise of the urgency whose threshold the figure reaches, for `urgent`, no figure, the
switch off, another access or a wait of its own. Nothing else is held."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.config import HubConfig
from agent_hub.credentials.eligibility import eligible_owners, eligible_owners_of
from agent_hub.features import Switches
from agent_hub.scheduler import settings
from agent_hub.subscriptions import summary
from agent_hub.subscriptions.summary import OrgFigure
from agent_hub.urgency import rule, store
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.urgency.support import (
    PROGRAMS,
    Figures,
    figure_at,
    figures_of,
    judged,
    now,
    recorded,
    started,
    subject,
)

EPSILON = 0.01


def test_the_constants_of_the_rule() -> None:
    assert rule.THRESHOLDS == {"low": 10.0, "normal": 6.0, "high": 3.0}
    assert rule.HOLD_MIN == rule.HOLD_NEXT == timedelta(minutes=15)
    assert (rule.REASON, rule.TRIGGER) == ("urgency_hold", "urgency")
    assert rule.CAUSES == ("figure", "urgency", "no_figure", "switch_off", "access", "quota_wait", "ended", "open_pull")
    assert rule.URGENCIES == ("low", "normal", "high", "urgent")


@pytest.mark.parametrize("variant", rule.VARIANTS)
@pytest.mark.parametrize("urgency", ["low", "normal", "high"])
@pytest.mark.parametrize(("offset", "held"), [(-EPSILON, True), (0.0, False), (EPSILON, False)])
def test_below_at_and_above_the_threshold(  # noqa: PLR0917 - the scene and the case
    keys: Keys, urgency: str, offset: float, held: bool, variant: str
) -> None:
    """Strictly below the threshold holds; exactly at it and above it does not - the same thresholds for a session of
    either agent program."""
    found = subject(keys, urgency=urgency, **PROGRAMS[variant])
    free = rule.THRESHOLDS[urgency] + offset
    verdict = judged(keys, found, free)
    assert (verdict.hold, verdict.cause, verdict.opened) == (held, None, None)
    assert (verdict.urgency, verdict.threshold, verdict.variant) == (urgency, rule.THRESHOLDS[urgency], variant)
    assert (verdict.free_percent, verdict.measured_at) == (free, found.now)
    assert verdict.until == (found.now + rule.HOLD_NEXT if held else None)
    assert verdict.differs is held


def test_urgent_is_never_held_and_reads_no_figure(keys: Keys) -> None:
    found = subject(keys, urgency="urgent")
    figures = Figures(0.0, found.now)
    with keys.hub.pool.connection() as connection:
        verdict = rule.judge(connection, found, on=True, figure=figures)
    assert (verdict.hold, verdict.cause, verdict.threshold, verdict.free_percent) == (False, None, None, None)
    assert figures.asked == []
    assert not verdict.differs


@pytest.mark.parametrize("variant", rule.VARIANTS)
def test_the_variant_of_a_session(keys: Keys, variant: str) -> None:
    """A session is judged by the figure of the quota it draws on (section 1 point 3): one on a model of the Fable
    family by that variant, one of the second agent program by that program's."""
    found = subject(keys, **PROGRAMS[variant])
    figures = Figures(1.0, found.now)
    with keys.hub.pool.connection() as connection:
        verdict = rule.judge(connection, found, on=True, figure=figures)
    assert (verdict.hold, verdict.variant) == (True, variant)
    assert figures.asked == [(found.org, variant)]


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
        verdict = rule.judge(connection, found, on=True, figure=figures)
    assert (verdict.hold, verdict.cause, verdict.until) == (False, None, None)
    assert figures.asked == []


def test_neither_program_decides_over_a_session_of_the_other(keys: Keys) -> None:
    """Section 1 point 3: with one program used up and the other free, only the sessions that draw on the used up one
    are held - a session is neither held while its own program has plenty nor runs on while its own is used up."""
    at = now(keys)
    for used, free in (("general", "openai"), ("openai", "general")):
        kept = figures_of(at, **{used: 0.0, free: 90.0})

        def figure(
            _connection: Any, _org: UUID, _now: Any, variant: str, kept: rule.OrgFigures = kept
        ) -> OrgFigure | None:
            return kept[variant]

        with keys.hub.pool.connection() as connection:
            held = rule.judge(connection, subject(keys, **PROGRAMS[used]), on=True, figure=figure)
            runs = rule.judge(connection, subject(keys, **PROGRAMS[free]), on=True, figure=figure)
        assert (held.hold, held.free_percent) == (True, 0.0)
        assert (runs.hold, runs.free_percent) == (False, 90.0)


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
        verdict = rule.judge(connection, found, on=False, figure=figures)
    assert (verdict.hold, verdict.cause) == (False, None)
    assert figures.asked == []


def test_the_figure_is_asked_for_the_organization_and_variant_of_the_session(keys: Keys) -> None:
    asked: list[Any] = []

    def figure(connection: Any, org: UUID, now: Any, variant: str) -> OrgFigure:
        asked.append((connection, org, now, variant))
        return figure_at(50.0, now)

    found = subject(keys, fable=True)
    with keys.hub.pool.connection() as connection:
        rule.judge(connection, found, on=True, figure=figure)
        assert asked == [(connection, found.org, found.now, "fable")]


def test_a_task_working_on_an_open_pull_request_is_never_held(keys: Keys) -> None:
    """ADR-1517, "Never paused" (the owner's order of 2026-12-19): the session of a task that works on an open pull
    request waiting for no person is not held; the lookup is asked only where the rule would hold."""
    asked: list[str] = []

    def open_pull() -> bool:
        asked.append("asked")
        return True

    found = subject(keys, urgency="normal")
    with keys.hub.pool.connection() as connection:
        above = rule.judge(connection, found, on=True, figure=Figures(50.0, found.now), open_pull=open_pull)
        assert asked == []
        below = rule.judge(connection, found, on=True, figure=Figures(1.0, found.now), open_pull=open_pull)
        assert asked == ["asked"]
        held = rule.judge(connection, found, on=True, figure=Figures(1.0, found.now), open_pull=lambda: False)
    assert (above.hold, below.hold, below.cause, below.differs) == (False, False, None, False)
    assert held.hold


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


@pytest.mark.parametrize("variant", rule.VARIANTS)
def test_the_minimum_hold_is_kept_then_the_figure_releases(keys: Keys, variant: str) -> None:
    found = _held(keys, **PROGRAMS[variant])
    early = _later(keys, found, rule.HOLD_MIN.total_seconds() - 1)
    kept = judged(keys, early, 50.0)
    assert (kept.hold, kept.cause, kept.differs) == (True, None, False)
    assert kept.until == early.now + rule.HOLD_NEXT
    due = _later(keys, early, 1)
    # exactly at the threshold, the minimum hold passed: released
    released = judged(keys, due, 6.0)
    assert (released.hold, released.cause, released.free_percent, released.differs) == (False, "figure", 6.0, True)
    assert released.until is None


@pytest.mark.parametrize("variant", rule.VARIANTS)
def test_the_decision_for_a_raise_releases_at_once_when_the_figure_reaches_its_threshold(
    keys: Keys, variant: str
) -> None:
    """The decision made for the change of the urgency (`raised_from`) ends the hold at once (section 3 point 3)."""
    found = _held(keys, **PROGRAMS[variant])
    raised = _later(keys, found, 60, urgency="high", raised_from="normal")
    verdict = judged(keys, raised, 4.0)
    assert (verdict.hold, verdict.cause, verdict.urgency, verdict.threshold) == (False, "urgency", "high", 3.0)
    assert (verdict.free_percent, verdict.differs, verdict.until) == (4.0, True, None)
    # exactly at the new threshold counts as reaching it
    assert judged(keys, raised, 3.0).cause == "urgency"
    # raised, but the figure is still below the new threshold: the hold stands
    below = judged(keys, raised, 2.99)
    assert (below.hold, below.cause, below.differs) == (True, None, False)


def test_a_raise_below_its_threshold_then_a_rising_figure_keeps_the_minimum_hold(keys: Keys) -> None:
    """Held at `low`, raised to `high` at 2 %: the hold stands. A minute later the figure is 3.1 %: no one changed the
    urgency then, so the hold stands until the minimum hold has passed, and the figure ends it (section 3 point 4)."""
    found = _held(keys, 2.0, urgency="low")
    raised = _later(keys, found, 60, urgency="high", raised_from="low")
    assert judged(keys, raised, 2.0).hold
    later = _later(keys, raised, 60, raised_from=None)
    kept = judged(keys, later, 3.1)
    assert (kept.hold, kept.cause, kept.threshold) == (True, None, 3.0)
    early = _later(keys, later, rule.HOLD_MIN.total_seconds() - 121)
    assert judged(keys, early, 3.1).hold
    due = _later(keys, early, 1)
    assert due.now - found.now == rule.HOLD_MIN
    released = judged(keys, due, 3.1)
    assert (released.hold, released.cause, released.free_percent) == (False, "figure", 3.1)


def test_a_higher_urgency_at_a_later_look_is_no_raise(keys: Keys) -> None:
    """The urgency the session was held at plays no part: a look that is not the decision for the change (placement,
    another trigger, the periodic review) ends the hold by the figure only after the minimum hold."""
    found = _held(keys)
    higher = _later(keys, found, 60, urgency="high")
    assert (higher.raised_from, judged(keys, higher, 50.0).hold) == (None, True)


def test_lowered_then_raised_back_releases_at_once(keys: Keys) -> None:
    """Held at `normal`, lowered to `low` at 7 % (still held, 7 < 10), raised back to `normal`: 7 % reaches 6 %, so the
    decision for that raise ends the hold at once, before the minimum hold."""
    found = _held(keys)
    lowered = _later(keys, found, 60, urgency="low")
    assert judged(keys, lowered, 7.0).hold
    back = _later(keys, lowered, 60, urgency="normal", raised_from="low")
    verdict = judged(keys, back, 7.0)
    assert (verdict.hold, verdict.cause, verdict.threshold) == (False, "urgency", 6.0)
    assert back.now - found.now < rule.HOLD_MIN


@pytest.mark.parametrize("raised_from", ["normal", None])
def test_urgent_ends_a_hold_at_once_without_a_figure(keys: Keys, raised_from: str | None) -> None:
    """Raised to `urgent` (the decision for the change), or `urgent` at any other look: the hold ends at once with the
    cause `urgency` and no figure is read - a task that is `urgent` is never held."""
    found = _held(keys)
    to_urgent = _later(keys, found, 60, urgency="urgent", raised_from=raised_from)
    figures = Figures(0.0, to_urgent.now)
    with keys.hub.pool.connection() as connection:
        urgent = rule.judge(connection, to_urgent, on=True, figure=figures)
    assert (urgent.hold, urgent.cause, urgent.free_percent, figures.asked) == (False, "urgency", None, [])
    assert (urgent.threshold, urgent.differs) == (None, True)


def test_a_lowered_urgency_is_no_raise(keys: Keys) -> None:
    found = _held(keys)
    lowered = _later(keys, found, 60, urgency="low")
    assert judged(keys, lowered, 8.0).hold  # 8 < 10
    # at the lowered threshold before the minimum hold: kept; after it, released by the figure
    assert judged(keys, lowered, 10.0).hold
    assert judged(keys, _later(keys, lowered, rule.HOLD_MIN.total_seconds()), 10.0).cause == "figure"


@pytest.mark.parametrize(("before", "after"), [("high", "normal"), ("normal", "normal"), ("high", "low")])
def test_a_decision_for_a_change_that_is_no_raise_never_releases_at_once(keys: Keys, before: str, after: str) -> None:
    """Whatever the decision is told, only a raise ends a hold before the minimum hold."""
    found = _held(keys)
    changed = _later(keys, found, 60, urgency=after, raised_from=before)
    verdict = judged(keys, changed, 50.0)
    assert (verdict.hold, verdict.cause) == (True, None)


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


@pytest.mark.parametrize("variant", rule.VARIANTS)
def test_an_open_hold_ends_once_the_task_works_on_an_open_pull_request(keys: Keys, variant: str) -> None:
    found = _held(keys, **PROGRAMS[variant])
    later = _later(keys, found, 1)
    with keys.hub.pool.connection() as connection:
        verdict = rule.judge(connection, later, on=True, figure=Figures(1.0, later.now), open_pull=lambda: True)
    assert (verdict.hold, verdict.cause, verdict.differs, verdict.until) == (False, "open_pull", True, None)


def test_the_verdict_differs_only_when_a_hold_begins_or_ends(keys: Keys) -> None:
    found = _held(keys)
    with keys.hub.pool.connection() as connection:
        opened = rule.judge(connection, found, on=True, figure=Figures(1.0, found.now)).opened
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


def test_a_pass_of_the_job_computes_each_organizations_figures_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """`Figures` (the job's computation): every variant of an organization from one computation per pass; another
    organization is computed on its own; a new pass computes again."""
    asked: list[UUID] = []
    now = FIXED_NOW
    expected = figures_of(now, general=4.0, fable=8.0, openai=2.0)

    def org_figures(_connection: Any, org: UUID, _now: Any, _platform: Any) -> rule.OrgFigures:
        asked.append(org)
        return expected

    monkeypatch.setattr(rule, "org_figures", org_figures)
    first, second = UUID(int=1), UUID(int=2)
    figures = rule.Figures()
    connection: Any = None
    assert figures.of(connection, first, now, None) == expected
    assert figures.of(connection, first, now, None) == expected
    assert asked == [first]
    assert figures.of(connection, second, now, None)["openai"] == figure_at(2.0, now)
    assert asked == [first, second]
    rule.Figures().of(connection, first, now, None)
    assert asked == [first, second, first]


def _keep(keys: Keys, org: UUID, at: Any, **free: float | None) -> None:
    """A pass of the job that kept the organization's figures by variant at `at` (`store.keep_figures`)."""
    with keys.hub.pool.connection() as connection, connection.transaction():
        store.keep_figures(connection, [(org, figures_of(at, **free))], at)


def test_a_decision_reads_the_kept_figure_once_per_organization_and_pass(keys: Keys) -> None:
    """`Kept` (ADR-1148 section 1 point 4): the row the job keeps, read once per organization and pass, each variant
    by its name; no row, a null figure and a row computed `STALE` ago or earlier are no figure (fail open)."""
    org, other = UUID(keys.org), UUID(int=9)
    now = keys.hub.clock()
    _keep(keys, org, now - rule.STALE + timedelta(seconds=1), general=4.0, openai=2.0)
    _keep(keys, other, now - rule.STALE, general=3.0, fable=3.0, openai=3.0)
    kept = rule.Kept()

    def as_kept(free: float, at: Any) -> OrgFigure:
        return OrgFigure(free, at, 0)  # the kept row names no count of subscriptions

    with keys.hub.pool.connection() as connection:
        assert kept(connection, org, now, "general") == as_kept(4.0, now - rule.STALE + timedelta(seconds=1))
        # read once per organization and pass: a newer row reaches the next pass only
        _keep(keys, org, now, general=8.0, fable=7.0, openai=1.0)
        assert kept(connection, org, now, "fable") is None  # the null figure the pass read for this variant
        assert kept(connection, org, now, "openai") == as_kept(2.0, now - rule.STALE + timedelta(seconds=1))
        assert rule.Kept()(connection, org, now, "fable") == as_kept(7.0, now)
        assert rule.Kept()(connection, org, now, "openai") == as_kept(1.0, now)
        assert kept(connection, other, now, "openai") is None  # computed `STALE` ago: no figure
        assert kept(connection, UUID(int=10), now, "general") is None  # no row
        assert rule.kept_figure(connection, org, now, "general") == as_kept(8.0, now)


def test_the_figure_is_the_one_of_the_summary(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """`org_figures` reads the organization's rows once and its headline of each variant where
    `agent_hub.subscriptions.summary` computes them (section 1 point 2)."""
    asked: list[Any] = []
    rows = [object()]

    def org_rows(connection: Any, org: UUID, now: Any, platform: Any, devices: Any = None) -> list[Any]:
        asked.append(("rows", org, now, platform, devices))
        return rows

    def org_figure(found: list[Any], now: Any, *, fable: bool, provider: str = "claude") -> OrgFigure | None:
        asked.append(("figure", found is rows, fable, provider))
        return figure_at(7.0, now) if fable else None

    monkeypatch.setattr(summary, "org_rows", org_rows)
    monkeypatch.setattr(summary, "org_figure", org_figure)
    org, now = UUID(keys.org), keys.hub.clock()
    # without a live main session of the organization no device narrows the rows (ADR-1148 amendment of 2026-12-21)
    read = ("rows", org, now, None, None)
    with keys.hub.pool.connection() as connection:
        assert rule.org_figures(connection, org, now, None) == figures_of(now, fable=7.0)
        assert asked == [
            read,
            ("figure", True, False, "claude"),
            ("figure", True, True, "claude"),
            ("figure", True, False, "openai"),
        ]


def test_the_rule_through_the_real_figure_of_the_organization(keys: Keys) -> None:
    """Without a stand-in: a further subscription released for the organization whose five-hour window is 95 % full
    makes the organization's figure 5 %, which - once the job kept it - holds a task of urgency `normal` and not one of
    urgency `high`. Before the job kept it, and once the kept figure is `STALE`, nothing is held."""
    _further(keys, keys.bill.scene.writer.id, 95.0)
    found = subject(keys)
    with keys.hub.pool.connection() as connection:
        assert not rule.judge(connection, found, on=True).hold  # nothing kept yet
        figures = rule.org_figures(connection, found.org, found.now, None)
    general, fable = figures["general"], figures["fable"]
    assert general is not None
    assert fable is not None
    assert general.free_percent == fable.free_percent == pytest.approx(5.0)
    with keys.hub.pool.connection() as connection, connection.transaction():
        store.keep_figures(connection, [(found.org, figures)], found.now)
    with keys.hub.pool.connection() as connection:
        held = rule.judge(connection, found, on=True)
        kept = rule.judge(connection, replace(found, urgency="high"), on=True)
        stale = rule.judge(connection, replace(found, now=found.now + rule.STALE), on=True)
        assert rule.org_figures(connection, UUID(int=7), found.now, None) == figures_of(found.now)
    assert (held.hold, kept.hold, stale.hold) == (True, False, False)
    assert held.free_percent == kept.free_percent == pytest.approx(5.0)
    assert stale.free_percent is None


def test_only_the_devices_of_live_main_sessions_narrow_the_figure(keys: Keys) -> None:
    """ADR-1148 amendment of 2026-12-21: with a live main session of the organization on a device that opens the
    writer's records and not the reader's, only the writer's further subscription makes the figure. An ended main
    session and a live subagent on another device that opens the reader's records do not widen it; a live main session
    there does. Without a live main session every further subscription counts as before."""
    scene = keys.bill.scene
    writer, reader = scene.writer.id, scene.reader.id
    near, far = scene.device.id, scene.other_device.id
    _further(keys, writer, 20.0)  # 80 free
    _further(keys, reader, 60.0)  # 40 free
    # the reader's workgroup access moves to a workgroup only the far device is assigned to
    wg = new_id()
    keys.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", wg, keys.org)
    keys.execute("INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", wg, far)
    keys.execute("UPDATE hub.wg_access SET revoked_seq = 0 WHERE user_id = %s", reader)
    keys.execute(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 0)", wg, reader
    )
    org, at = UUID(keys.org), now(keys)
    with keys.hub.pool.connection() as connection:
        assert eligible_owners(connection, near, [writer, reader]) == {UUID(writer)}
        assert UUID(reader) in eligible_owners(connection, far, [writer, reader])
        # the one statement over several devices is the union of `eligible_owners` of each
        assert eligible_owners_of(connection, [near], [writer, reader]) == {UUID(writer)}
        assert eligible_owners_of(connection, [near, far], [writer, reader]) == {UUID(writer), UUID(reader)}
        assert eligible_owners_of(connection, [], [writer, reader]) == set()

    def free() -> float | None:
        with keys.hub.pool.connection() as connection:
            general = rule.org_figures(connection, org, at, None)["general"]
        return None if general is None else general.free_percent

    def devices() -> set[UUID]:
        with keys.hub.pool.connection() as connection:
            return {UUID(str(row[0])) for row in connection.execute(rule.DEVICES, {"org": org}).fetchall()}

    # no live main session: no device narrows, both count
    assert devices() == set()
    assert free() == pytest.approx((80 + 40) / 2)
    _task, main = started(keys, device_id=near)
    started(keys, device_id=far, state="stopped", ended_at=at)
    keys.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, %s, id, 1, 'working', created_at FROM hub.session"
        " WHERE id = %s",
        new_id(),
        far,
        main,
    )
    assert devices() == {UUID(near)}
    assert free() == pytest.approx(80.0)
    # a live main session on the far device: the reader's subscription counts again
    started(keys, device_id=far)
    assert devices() == {UUID(near), UUID(far)}
    assert free() == pytest.approx((80 + 40) / 2)
