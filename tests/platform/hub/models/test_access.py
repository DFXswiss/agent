"""U-HUB-models (KONZEPT E-73, ADR-818 sections 1 to 4 and 8): the hub decides the model access of a session - the
kind by the order and the crossing rules that moved from the runner, and among the subscriptions the one with the
highest product of its 5-hour and week share (ADR-818 amendment 2026-12-16; the sessions placed on it since its
reading, on any device, only break a tie) - keeps the order per session and logs every decision with all candidates.
Nothing is deleted."""

from __future__ import annotations

import json
import logging
import secrets
import threading
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents.programs import FAMILY_MODELS
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import b64u_decode, canonical, format_time, parse_time
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import Identity
from agent_hub.device.features import AGENT_CODEX, MODEL_ACCESS_ORDER, PROGRAM_PERSONAL, PROGRAM_RECORDS
from agent_hub.log.entries import entry_hash
from agent_hub.models import access, choice, limits, quotas
from agent_hub.models.access import FILE, FREE, MISSING, OPERATOR, SHARED, UNUSABLE, USED_UP, Order, Settings, Step
from agent_hub.notifications.rules import TASK_ATTENTION, Notification
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.scheduler import settings
from agent_hub.subscription_kinds import BY_KIND, SUBSCRIPTIONS
from agent_hub.subscriptions import opening, summary
from agent_hub.subscriptions.shared import OPENS, usable_by, walk_kinds
from tests.platform.hub.conftest import TEST_MODEL_CATALOG
from tests.platform.hub.events.support import Json
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions, _subscription
from tests.platform.hub.orgs.support import REGISTERED, Actor, OrgDraft, new_id
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.usage.support import window
from tests.platform.kind_cases import KINDS, each_kind

CATALOG = json.loads(TEST_MODEL_CATALOG.read_text(encoding="utf-8"))
DEEPSEEK = CATALOG["access"]["platform"]["allowed"][0]
FABLE, OPUS = "claude-fable-5-2", "claude-opus-4-8"
T0 = parse_time("2026-12-08T12:00:00.000Z")
LATER = T0 + timedelta(hours=3)


# --- the order between the kinds (no database) ---


def test_the_steps_of_a_preference_and_the_picker_walks_the_same() -> None:
    assert access.plan("auto") == ("subscription", "api_key", OPERATOR, "platform")
    assert access.plan("subscription") == ("subscription", OPERATOR)
    assert access.plan("api_key") == ("api_key",)
    assert access.plan("platform") == ("platform",)
    assert access.plan("other") == ()
    # bound to a family, only its steps: the second program's session walks the same ones as the first's, never DFX
    # access; a relayed family has no step at all
    for family in ("claude", "openai"):
        assert access.plan("auto", family) == ("subscription", "api_key", OPERATOR)
        assert access.plan("subscription", family) == ("subscription", OPERATOR)
        assert access.plan("api_key", family) == ("api_key",)
        assert access.plan("platform", family) == ("subscription", "api_key", OPERATOR)
        assert [access.family_of(step, family) for step in ("subscription", OPERATOR, "platform")] == [
            family,
            family,
            "openrouter",
        ]
    assert access.family_of("subscription", None) == access.family_of("subscription", "google") == "claude"
    # the own records of a family are those of the registry, whichever provider it names
    for entry in SUBSCRIPTIONS:
        assert access.record_kind("subscription", entry.family) == entry.kind
        assert access.record_kind("api_key", entry.family) == entry.api_key_kind
    assert {step: access.record_kind(step, None) for step in access.CREDENTIAL} == access.CREDENTIAL
    # the model picker walks the steps of the decision: the values it named by hand before ADR-818
    walked, kinds = dict(choice.PREFERRED), dict(choice.CATALOG_KIND)
    assert walked == {
        "auto": frozenset({"subscription", "operator", "api_key", "platform"}),
        "subscription": frozenset({"subscription", "operator"}),
        "api_key": frozenset({"api_key"}),
        "platform": frozenset({"platform"}),
    }
    assert kinds == {
        "subscription": "subscription",
        "operator": "subscription",
        "api_key": "api_key",
        "platform": "platform",
    }


def test_the_crossing_rules() -> None:
    both, platform, none = access.DFX_STEPS, frozenset({"platform"}), frozenset[str]()
    assert access.barred(Settings(), own=True, pool_used_up=False) == both
    assert access.barred(Settings(own_to_dfx=True), own=True, pool_used_up=False) == none
    assert access.barred(Settings(consent=True), own=True, pool_used_up=True) == none
    assert access.barred(Settings(), own=False, pool_used_up=True) == none
    assert access.barred(Settings(operator_to_platform=False), own=False, pool_used_up=True) == platform
    assert access.barred(Settings(operator_to_platform=False), own=False, pool_used_up=False) == none
    assert access.barred(Settings(own_to_dfx=True, operator_to_platform=False), own=True, pool_used_up=True) == platform


def _walk(steps: dict[str, Step], preference: str = "auto", **options: Any) -> access.Outcome:
    asked: list[str] = options.pop("asked", [])
    allowed: frozenset[str] = options.pop("allowed", frozenset(steps))
    duplicate: bool = options.pop("duplicate", False)

    def look(step: str) -> Step:
        asked.append(step)
        return steps[step]

    serves = allowed.__contains__
    return access.walk(preference, Settings(**options), serves, look, duplicate=duplicate)


STEPS = {
    "subscription": Step(FREE),
    "api_key": Step(FREE),
    OPERATOR: Step(FREE, SHARED, "a", offered=True),
    "platform": Step(FREE, offered=True),
}


def test_the_walk_takes_the_first_free_access_and_asks_no_further() -> None:
    asked: list[str] = []
    found = _walk(STEPS, asked=asked)
    assert found.found == ("subscription", Step(FREE))
    assert asked == ["subscription"]
    assert found.releases == []
    # an own record that is missing is skipped; without any own record the organization's subscriptions serve
    missing = {**STEPS, "subscription": Step(MISSING), "api_key": Step(MISSING)}
    assert _walk(missing).found == (OPERATOR, STEPS[OPERATOR])
    assert _walk({**missing, OPERATOR: Step(MISSING)}).found == ("platform", STEPS["platform"])
    # a duplicate own subscription is not even asked (HOT-39): the owner does not belong to `own` by it
    asked = []
    assert _walk({**STEPS, "api_key": Step(MISSING)}, asked=asked, duplicate=True).found == (OPERATOR, STEPS[OPERATOR])
    assert asked == ["api_key", OPERATOR]
    # nothing at all
    nothing = dict.fromkeys(STEPS, Step(MISSING))
    assert _walk(nothing) == access.Outcome()
    assert _walk(STEPS, "other") == access.Outcome()


def test_the_walk_keeps_inside_the_own_class_without_the_setting_or_the_consent() -> None:
    used = {**STEPS, "subscription": Step(USED_UP, until=LATER), "api_key": Step(MISSING)}
    found = _walk(used)
    assert found.found is None
    assert found.releases == [(LATER, "subscription", used["subscription"])]
    assert found.choice is True  # a DFX access would serve: the session is offered the choice
    assert _walk({**used, OPERATOR: Step(MISSING), "platform": Step(MISSING)}).choice is False
    assert _walk(used, own_to_dfx=True).found == (OPERATOR, STEPS[OPERATOR])
    assert _walk(used, consent=True).found == (OPERATOR, STEPS[OPERATOR])
    # the own API key follows the used-up own subscription
    assert _walk({**used, "api_key": Step(FREE)}).found == ("api_key", Step(FREE))
    # an own record the device cannot open: the owner belongs to `own`, nothing to start on
    closed = {**used, "subscription": Step(UNUSABLE, until=LATER)}
    assert _walk(closed).releases == [(LATER, "subscription", None)]


def test_a_refused_own_subscription_is_no_access_for_any_session() -> None:
    """ADR-818 amendment 2026-12-16: an own subscription whose current version its provider refused, or that needs a
    login, is no access for a start, a child or a session on another access alike - the incident of 2026-12-16 placed
    three review children on such a record. Like a missing record it bars nothing: the free subscriptions of the
    organization and DFX access serve without the setting or the task's consent (the owner's order of 2026-12-16,
    "nimm die abos die frei sind")."""
    for why in (access.BLOCKED, access.TOKEN):
        refused = {**STEPS, "subscription": Step(access.REFUSED, why=why), "api_key": Step(MISSING)}
        # the organization's free subscription serves, with or without the crossing setting or consent
        assert _walk(refused).found == (OPERATOR, STEPS[OPERATOR])
        assert _walk(refused, own_to_dfx=True).found == (OPERATOR, STEPS[OPERATOR])
        assert _walk(refused, consent=True).found == (OPERATOR, STEPS[OPERATOR])
        # the own API key comes first, as the order between the kinds says
        assert _walk({**refused, "api_key": Step(FREE)}).found == ("api_key", Step(FREE))
        # no subscription of the organization: the paid DFX access is not newly allowed - only offered as the choice
        # its consent needs, and taken with the setting or the task's consent
        no_pool = {**refused, OPERATOR: Step(MISSING)}
        barred = _walk(no_pool)
        assert (barred.found, barred.releases, barred.choice, barred.offers) == (None, [], True, ["platform"])
        assert access.order_of(barred, depth=0, credit_exhausted=False) == Order(reason=access.UNAVAILABLE)
        assert _walk(no_pool, own_to_dfx=True).found == ("platform", STEPS["platform"])
        assert _walk(no_pool, consent=True).found == ("platform", STEPS["platform"])
        # the pool used up: no implicit paid access either, its release is waited for
        pool = Step(USED_UP, SHARED, "record", LATER)
        exhausted = _walk({**refused, OPERATOR: pool})
        assert (exhausted.found, exhausted.releases, exhausted.choice) == (None, [(LATER, OPERATOR, pool)], True)
        assert _walk({**refused, OPERATOR: pool}, consent=True).found == ("platform", STEPS["platform"])
        # used up besides the refusal: still no start and no wait on it - the next free subscription serves
        both = {**refused, "subscription": Step(access.REFUSED, until=LATER, why=why)}
        assert _walk(both).found == (OPERATOR, STEPS[OPERATOR])
        # nothing else at all: no access and nothing to wait for
        nothing = {**refused, OPERATOR: Step(MISSING), "platform": Step(MISSING)}
        found = _walk(nothing)
        assert (found.found, found.releases, found.choice) == (None, [], False)
        assert access.order_of(found, depth=0, credit_exhausted=False) == Order(reason=access.UNAVAILABLE)
        assert access.order_of(found, depth=1, credit_exhausted=False) == Order(reason=access.UNAVAILABLE)
        # the model required needs only DFX access: only with the consent
        assert _walk(refused, allowed=frozenset({"platform"})).found is None
        assert _walk(refused, allowed=frozenset({"platform"}), own_to_dfx=True).found == ("platform", STEPS["platform"])
    # the crossing rules of the picker and the decision, one implementation
    assert access.barred(Settings(), own=False, pool_used_up=False, refused=True) == frozenset({"platform"})
    assert access.barred(Settings(consent=True), own=False, pool_used_up=False, refused=True) == frozenset()
    assert access.barred(Settings(own_to_dfx=True), own=False, pool_used_up=False, refused=True) == frozenset()


def test_platform_after_used_up_subscriptions_of_the_organization_only_with_the_setting() -> None:
    pool = Step(USED_UP, SHARED, "record", LATER)
    used = {**STEPS, "subscription": Step(MISSING), "api_key": Step(MISSING), OPERATOR: pool}
    assert _walk(used).found == ("platform", STEPS["platform"])
    barred = _walk(used, operator_to_platform=False)
    assert (barred.found, barred.releases, barred.choice) == (None, [(LATER, OPERATOR, pool)], False)


def test_a_required_model_takes_only_the_steps_whose_catalog_allows_it() -> None:
    # the owner belongs to `own` by a subscription that cannot run the model: DFX access needs the crossing rule
    asked: list[str] = []
    found = _walk(STEPS, allowed=frozenset({"platform"}), asked=asked)
    assert (found.found, found.releases, found.choice) == (None, [], True)
    assert asked == ["subscription", "api_key", "platform"]
    crossed = _walk(STEPS, allowed=frozenset({"platform"}), own_to_dfx=True)
    assert crossed.found == ("platform", STEPS["platform"])
    assert _walk(STEPS, allowed=frozenset()).found is None


def test_the_walk_of_the_hosted_orchestrator() -> None:
    assert access.pooled(lambda _step: True, STEPS.__getitem__).found == (OPERATOR, STEPS[OPERATOR])
    assert access.pooled(lambda _step: False, STEPS.__getitem__) == access.Outcome()
    waiting = Step(USED_UP, SHARED, "record", LATER)
    assert access.pooled(lambda _step: True, {OPERATOR: waiting}.__getitem__).releases == [(LATER, OPERATOR, waiting)]


def test_the_order_of_an_outcome() -> None:
    def order(out: access.Outcome, depth: int = 0, exhausted: bool = False) -> Order:
        return access.order_of(out, depth=depth, credit_exhausted=exhausted)

    pool = Step(FREE, SHARED, "record", offered=True)
    assert order(access.Outcome(found=("subscription", Step(FREE)))) == Order("subscription", "own")
    assert order(access.Outcome(found=("api_key", Step(FREE)))) == Order("api_key", "own")
    assert order(access.Outcome(found=(OPERATOR, pool))) == Order("subscription", SHARED, "record")
    assert order(access.Outcome(found=("platform", Step(FREE, offered=True)))) == Order("platform")
    assert order(access.Outcome()) == Order(reason=access.UNAVAILABLE)
    # a wait: the earliest release, on the access with it; the first of the walk on a tie
    own, used = Step(USED_UP, until=LATER), Step(USED_UP, SHARED, "b", T0)
    waits = access.Outcome(releases=[(LATER, "subscription", own), (T0, OPERATOR, used)], choice=True)
    assert order(waits) == Order("subscription", SHARED, "b", T0, True)
    assert order(waits).wait() == {"until": format_time(T0), "dfx_choice": True}
    assert order(waits, exhausted=True).dfx_choice is False  # never while the organization's credit is used up
    tie = access.Outcome(releases=[(LATER, "subscription", own), (LATER, OPERATOR, used)])
    assert order(tie) == Order("subscription", "own", None, LATER, False)
    # the time of a next try is no release: the access with a known one is named, whatever comes first in the walk,
    # and the session looks again at the next try; without a known release the earliest try decides
    tried, known = Step(USED_UP, until=T0, probe=True), Step(USED_UP, SHARED, "b", LATER)
    unknown = access.Outcome(releases=[(T0, "subscription", tried), (LATER, OPERATOR, known)])
    assert order(unknown) == Order("subscription", SHARED, "b", T0, False)
    probed = Step(USED_UP, SHARED, "b", T0, probe=True)
    behind = access.Outcome(releases=[(LATER, "subscription", own), (T0, OPERATOR, probed)])
    assert order(behind) == Order("subscription", "own", None, T0, False)
    neither = access.Outcome(releases=[(T0, "subscription", tried), (T0, OPERATOR, probed)])
    assert order(neither) == Order("subscription", "own", None, T0, False)
    # a child session does not wait, and a record that does not open is nothing to start on
    assert order(waits, depth=1) == Order(wait_until=T0, dfx_choice=True, reason=access.QUOTA)
    closed = access.Outcome(releases=[(T0, "subscription", None)])
    assert order(closed) == Order(wait_until=T0, reason=access.UNAVAILABLE)
    assert order(access.Outcome(releases=[(T0, "subscription", None), (LATER, OPERATOR, used)])) == Order(
        "subscription", SHARED, "b", T0, False
    )
    assert Order("platform").wait() is None


def test_an_order_that_waits_and_binds_offers_only_a_dfx_access_of_its_family() -> None:
    """The first order of a session binds it to the family of the access it waits on (`bind`): the choice of a DFX
    access counts only for a barred DFX step of that family - the bound session never takes one of the other."""

    def order(out: access.Outcome, binds: bool = True, depth: int = 0) -> Order:
        return access.order_of(out, depth=depth, credit_exhausted=False, binds=binds)

    used = {**STEPS, "subscription": Step(USED_UP, until=LATER), "api_key": Step(MISSING)}
    # the organization's subscriptions and DFX access would both serve: the walk names both barred steps
    both = _walk(used)
    assert (both.choice, both.offers) == (True, [OPERATOR, "platform"])
    assert order(both) == Order("subscription", "own", None, LATER, True)
    # only DFX access would serve - the other family: the session waits on the Claude family and is offered nothing
    other = _walk({**used, OPERATOR: Step(MISSING)})
    assert (other.choice, other.offers) == (True, ["platform"])
    assert order(other) == Order("subscription", "own", None, LATER, False)
    assert order(other, binds=False) == Order("subscription", "own", None, LATER, True)
    # only the organization's subscriptions would serve: the same family
    same = _walk({**used, "platform": Step(MISSING)})
    assert (same.choice, same.offers) == (True, [OPERATOR])
    assert order(same) == Order("subscription", "own", None, LATER, True)
    # nothing barred would serve, with and without the binding
    none = _walk({**used, OPERATOR: Step(MISSING), "platform": Step(MISSING)})
    assert (none.choice, none.offers) == (False, [])
    assert order(none) == order(none, binds=False) == Order("subscription", "own", None, LATER, False)
    # an order without an access binds nothing: a child session keeps the walk's answer
    assert order(other, depth=1) == Order(wait_until=LATER, dfx_choice=True, reason=access.QUOTA)


def test_the_choice_among_candidates() -> None:
    def candidate(key: str, free: float | None, placements: int = 0, reason: str | None = None) -> access.Candidate:
        return access.Candidate(key, SHARED, reason, free, None if free is None else T0, placements)

    assert access.choose([]) is None
    assert access.choose([candidate("a", 99.0, reason=USED_UP)]) is None
    # the highest selection figure wins; no placement since the reading outweighs a higher figure (2026-12-16)
    assert access.choose([candidate("a", 60.0), candidate("b", 70.0)]) == candidate("b", 70.0)
    assert access.choose([candidate("a", 60.0), candidate("b", 70.0, 2)]) == candidate("b", 70.0, 2)
    assert access.choose([candidate("a", 69.99, 0), candidate("b", 70.0, 40)]) == candidate("b", 70.0, 40)
    assert candidate("b", 70.0, 2).rank == 70.0
    assert candidate("b", None, 2).rank is None
    # only at an equal figure: the fewest placements, then the key
    assert access.choose([candidate("a", 60.0, 1), candidate("b", 60.0)]) == candidate("b", 60.0)
    assert access.choose([candidate("b", 60.0, 1), candidate("a", 60.0, 1)]) == candidate("a", 60.0, 1)
    # one without a figure after every one with a figure, however little that one has; among them the fewest live
    # placements first, then the key
    assert access.choose([candidate("u", None), candidate("a", 5.0, 3)]) == candidate("a", 5.0, 3)
    assert access.choose([candidate("u", None), candidate("a", 0.0001, 3)]) == candidate("a", 0.0001, 3)
    assert access.choose([candidate("u", None, 2), candidate("v", None, 1)]) == candidate("v", None, 1)
    assert access.choose([candidate("v", None, 1), candidate("u", None, 1)]) == candidate("u", None, 1)
    assert access.order_key(36.0, 9, "z") < access.order_key(32.0, 0, "a") < access.order_key(None, 0, "a")


def test_the_own_subscription_competes_with_the_pool_only_where_the_pool_may_serve() -> None:
    """`_higher_pool`: the own free subscription gives way to a higher figure of the organization's subscriptions only
    when the preference walks them, their catalog serves the session and the crossing rules allow them."""
    own = Step(FREE, rank=32.0)
    pool = Step(FREE, SHARED, "record", offered=True, rank=36.0)
    steps = {**STEPS, "subscription": own, OPERATOR: pool}
    assert _walk(steps, own_to_dfx=True).found == (OPERATOR, pool)
    # the pool's catalog does not serve the session: the own one stays, the pool is not even read
    asked: list[str] = []
    found = _walk(steps, own_to_dfx=True, allowed=frozenset({"subscription"}), asked=asked)
    assert (found.found, asked) == (("subscription", own), ["subscription"])
    # the crossing rule bars the pool: the own one stays
    assert _walk(steps).found == ("subscription", own)
    # the preference does not walk the pool
    assert access.plan("subscription", "openrouter") == ("platform",)
    # an equal or unmeasured pool does not beat it; a measured one beats an unmeasured own one
    assert _walk({**steps, OPERATOR: Step(FREE, SHARED, "record", rank=32.0)}, own_to_dfx=True).found == (
        "subscription",
        own,
    )
    assert _walk({**steps, OPERATOR: Step(FREE, SHARED, "record")}, own_to_dfx=True).found == ("subscription", own)
    unmeasured = {**steps, "subscription": Step(FREE)}
    assert _walk(unmeasured, own_to_dfx=True).found == (OPERATOR, pool)
    # a used-up pool does not beat it
    used = Step(USED_UP, SHARED, "record", LATER, rank=99.0)
    assert _walk({**steps, OPERATOR: used}, own_to_dfx=True).found == ("subscription", own)


def test_the_selection_figure_is_the_product_of_the_5_hour_and_the_week_share() -> None:
    """The owner's rule of 2026-12-16: the share left of the 5-hour window times the share left of the week, exact
    and unrounded - 80 % x 40 % = 32 % loses to 60 % x 60 % = 36 %."""
    later = format_time(LATER)

    def figure(*used: tuple[str, float], fable: bool = False, resets: str = later) -> float | None:
        return access.product([window(name, value, resets) for name, value in used], T0, fable=fable)

    assert figure(("five_hour", 20), ("seven_day", 60)) == pytest.approx(32.0)
    assert figure(("five_hour", 40), ("seven_day", 40)) == pytest.approx(36.0)
    assert access.outranks(figure(("five_hour", 40), ("seven_day", 40)), figure(("five_hour", 20), ("seven_day", 60)))
    # unrounded: two figures that round to the same percent still order
    close, closer = figure(("five_hour", 33.3), ("seven_day", 0)), figure(("five_hour", 33.31), ("seven_day", 0))
    assert close is not None
    assert closer is not None
    assert close > closer
    assert round(close) == round(closer)
    # a window whose reset has passed is whole again
    assert figure(("five_hour", 90), ("seven_day", 50), resets=format_time(T0 - timedelta(seconds=1))) == 100.0
    # a partial reading is measured, its missing window whole (ADR-818 amendment of 2026-12-21): the provider reports
    # a window only while one is open, so after a reset an unused subscription names only the other one - exactly as
    # "My subscriptions" counts it (`summary.window_product`)
    assert figure(("seven_day", 0)) == pytest.approx(100.0)
    assert figure(("seven_day", 10)) == pytest.approx(90.0)
    assert figure(("five_hour", 10)) == pytest.approx(90.0)
    assert access.outranks(figure(("seven_day", 0)), figure(("five_hour", 40), ("seven_day", 40)))
    rows = [summary.Window("seven_day", 10.0, summary.ms(later))]
    assert figure(("seven_day", 10)) == pytest.approx(summary.window_product(rows, summary.ms_of(T0)))
    # without a reading or without any reported window nothing is measured
    assert access.product(None, T0) is None
    assert access.product([], T0) is None
    assert access.product([{"window": "five_hour", "used_percent": None, "resets_at": later}], T0) is None
    # a week of Fable alone: measured for a Fable session, as the Fable variant of "My subscriptions" counts it
    # (`summary.for_fable` keeps it, `summary.window_product`), and nothing for any other session, whose variant
    # drops it
    fable_week = [summary.Window("weekly:Fable", 10.0, summary.ms(later))]
    assert figure(("weekly:Fable", 10), fable=True) == pytest.approx(90.0)
    assert figure(("weekly:Fable", 10), fable=True) == pytest.approx(
        summary.window_product(fable_week, summary.ms_of(T0))
    )
    assert figure(("weekly:Fable", 10)) is None
    assert summary.window_product([w for w in fable_week if not quotas.is_fable(w.window)], summary.ms_of(T0)) is None
    # a week of Fable caps the week of a Fable session also without a reported week
    assert figure(("five_hour", 10), ("weekly:Fable", 50), fable=True) == pytest.approx(45.0)
    unread_week = [window("five_hour", 0, later), {"window": "seven_day", "used_percent": None, "resets_at": later}]
    assert access.product(unread_week, T0) == pytest.approx(100.0)
    # for a Fable model the tighter of the week and the week of Fable binds
    assert figure(("five_hour", 0), ("seven_day", 20), ("weekly:Fable", 50), fable=True) == pytest.approx(50.0)
    assert figure(("five_hour", 0), ("seven_day", 20), ("weekly:Fable", 50)) == pytest.approx(80.0)
    # equal figures do not outrank each other; a measured one outranks one without a figure
    assert not access.outranks(36.0, 36.0)
    assert access.outranks(0.0, None)
    assert not access.outranks(None, 0.0)
    assert not access.outranks(None, None)


# --- the decision with the database ---


def _obeys(keys: Keys, session: str, obeys: bool = True) -> None:
    """The runner of the session's device announced (or not) that it carries the access orders out; what it opens of
    the records of every kind (`shared.OPENS`) stays as announced."""
    keys.execute(
        "UPDATE hub.device SET features = %s::text[] || ARRAY(SELECT f FROM unnest(features) f WHERE f = ANY(%s))"
        " WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
        [MODEL_ACCESS_ORDER] if obeys else [],
        list(OPENS),
        session,
    )


def _decide(keys: Keys, session: str, at: datetime, applied: bool | None = None, **options: Any) -> Order | None:
    """Decide for a session; with `applied` its device's runner obeys the orders (or does not) from here on."""
    hub = keys.hub
    if applied is not None:
        _obeys(keys, session, applied)
    options.setdefault("trigger", access.START)
    with hub.pool.connection() as connection, connection.transaction():
        return access.decide(
            connection, session, at, catalog=hub.config.model_catalog, root_key=hub.config.platform_root_key, **options
        )


def _session(keys: Keys, device: Actor | None = None, **columns: Any) -> str:
    """A session of `writer` on `device` (default: the scene's device), with other columns of its row."""
    _task, session = keys.bill.scene.start_session(device)
    if columns:
        changes = ", ".join(f"{name} = %s" for name in columns)
        keys.execute(f"UPDATE hub.session SET {changes} WHERE id = %s", *columns.values(), session)
    if keys.kind != KINDS[0]:
        _pin(keys, str(session), device or keys.device)
    return str(session)


def _pin(keys: Keys, session: str, device: Actor) -> None:
    """Pin the session's task to the program of `keys.kind` on its subscription, on a device whose runner opens the
    records of every kind. A session of the registry's first kind names no program, so it needs no pin."""
    entry = BY_KIND[keys.kind]
    keys.execute(
        "UPDATE hub.device SET features = array(SELECT f FROM unnest(features) f WHERE f <> ALL(%s::text[]))"
        " || %s::text[] WHERE id = %s",
        list(OPENS),
        list(OPENS),
        device.id,
    )
    keys.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " SELECT task_id, %s, %s, 'subscription', %s FROM hub.session WHERE id = %s ON CONFLICT (task_id) DO NOTHING",
        entry.program,
        entry.family,
        T0,
        session,
    )


def _child(keys: Keys, parent: str, device: Actor | None = None, **columns: Any) -> str:
    """A child session of `parent` (its place below the main agent as the hub's trigger would give it)."""
    return _session(keys, device, depth=1, parent_session_id=parent, agent_path="1", **columns)


def _kind(keys: Keys, device: Actor, kind: str) -> None:
    """Make a scene device a platform device or an org device again."""
    owner = keys.org if kind == "org" else None
    keys.execute("UPDATE hub.device SET kind = %s, owner_org = %s WHERE id = %s", kind, owner, device.id)


def _task(keys: Keys, session: str, **columns: Any) -> None:
    for name, value in columns.items():
        keys.execute(
            f"UPDATE hub.task SET {name} = %s WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)",
            value,
            session,
        )


def _further(
    keys: Keys,
    owner: str,
    used: float | None = None,
    *,
    windows: list[Json] | None = None,
    fetched: datetime | None = None,
    orgs: list[str] | None = None,
    pool: bool = False,
    forged: bool = False,
    kind: str | None = None,
) -> str:
    """A further subscription of `owner` of `kind` (default: `keys.kind`) released for the organization (or `orgs`, or
    the pool) with a reading whose five-hour window is `used` percent full (or with `windows`; without either:
    never read); its record ID. The record is sealed under the owner's `CK` epoch 1 and signed by the owner's
    registered identity, so it verifies by the hub's verdict (`agent_hub.subscriptions.verdict`); `forged`
    signs it with a stranger's key instead. The record is written now, at the hub's time, as the credential routes
    write it (`agent_hub.models.limits` judges a refusal by that time)."""
    record, kind = uuid7(), kind or keys.kind
    header, ct, sig = _sealed(keys, record, owner, forged=forged, kind=kind)
    keys.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, %s, %s, %s, %s, 'user', %s, false)",
        record,
        owner,
        kind,
        header,
        ct,
        sig,
        keys.hub.clock(),
        keys.hub.clock(),
    )
    seen(keys.hub)
    keys.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, %s, %s, %s)",
        record,
        owner,
        pool,
        json.dumps([keys.org] if orgs is None else orgs),
        T0,
    )
    if used is not None:
        # a complete reading: the week unused, so the selection figure is the share left of the 5 hours
        windows = [window("five_hour", used, format_time(LATER)), window("seven_day", 0, format_time(LATER))]
    if windows is not None:
        _read(keys, record, owner, windows, fetched or T0)
    return record


def _sealed(
    keys: Keys,
    record: str,
    owner: str,
    *,
    forged: bool = False,
    kind: str = "claude_subscription",
    author: Actor | None = None,
) -> tuple[str, bytes, bytes]:
    """The stored header text, ciphertext and signature of a subscription record of `owner` (`_further`), with the
    owner's `CK` epoch 1 at the hub; `author`: who wrote it for an organization (default: the owner itself); `forged`:
    signed with a key that is no writer's of the owner."""
    keys.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
        " ON CONFLICT DO NOTHING",
        owner,
        T0,
    )
    writer = owner if author is None else author.id
    signer = Identity.generate() if forged else REGISTERED[owner] if author is None else author.identity
    fields = credential_format.new_header(
        id=record, owner=owner, kind=kind, version=1, epoch=1, author=writer, ts=format_time(T0)
    )
    sealed = credential_format.seal_credential(secrets.token_bytes(32), fields, b"{}", signer.sig)
    return (
        canonical(sealed["header"]).decode("ascii"),
        b64u_decode(str(sealed["ct"])),
        b64u_decode(str(sealed["sig"])),
    )


def org_admin(keys: Keys, org: str) -> Actor:
    """An admin of `org` by its verified membership log, who may write its records (`agent_hub.subscriptions.verdict`):
    the founder of the scene's organization, else the writer. An organization a test made of rows alone
    (`_private_org`) has no log: it gets the one entry of its founding, by the writer, as its creation stores it."""
    scene = keys.bill.scene
    admin: Actor = scene.admin
    founder: Actor = scene.writer
    if org == keys.org:
        return admin
    bare = keys.rows(
        "SELECT private, default_wg::text FROM hub.org o WHERE id = %s"
        " AND NOT EXISTS (SELECT 1 FROM hub.membership_entry e WHERE e.org_id = o.id)",
        org,
    )
    for private, default_wg in bare:
        entry = OrgDraft(scene.world, founder, private=private, id=org, default_wg=default_wg).genesis()
        keys.execute(
            "INSERT INTO hub.membership_entry (org_id, seq, entry_text, entry_hash, type, by_id, subject_id,"
            " received_at) VALUES (%s, 0, %s, %s, 'genesis', %s, %s, %s)",
            org,
            canonical(entry).decode("ascii"),
            entry_hash(entry),
            founder.id,
            founder.id,
            T0,
        )
        keys.execute("UPDATE hub.org SET log_head_seq = 0, log_head_hash = %s WHERE id = %s", entry_hash(entry), org)
    return founder


def org_credential(
    keys: Keys,
    org: str,
    kind: str,
    *,
    primary: bool = False,
    author: Actor | None = None,
    forged: bool = False,
    at: datetime = T0,
) -> str:
    """A subscription `org` owns (ADR-1892), sealed under epoch 1 of its credential key and signed by `author`
    (default: an admin of it, `org_admin`; `forged`: with a stranger's key), so the hub's verdict judges it as one the
    credential routes stored; its record ID."""
    record = uuid7()
    header, ct, sig = _sealed(keys, record, org, forged=forged, kind=kind, author=author or org_admin(keys, org))
    keys.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, %s, %s, %s, %s, 'org', %s, %s)",
        record,
        org,
        kind,
        header,
        ct,
        sig,
        at,
        at,
        primary,
    )
    seen(keys.hub)
    return record


def _read(keys: Keys, record: str, owner: str, windows: list[Json], fetched: datetime) -> None:
    keys.execute(
        "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
        " VALUES (%s, %s, %s, false, %s, %s) ON CONFLICT (credential_id) DO UPDATE SET windows = EXCLUDED.windows,"
        " fetched_at = EXCLUDED.fetched_at",
        record,
        owner,
        json.dumps(windows),
        fetched,
        keys.device.id,
    )


def _files(keys: Keys, device: Actor, *entries: Json) -> None:
    """A leftover snapshot of token files of a device, as an earlier hub stored it (`hub.operator_quota`): no code reads
    it any more (ADR-538, amended 2026-12-27)."""
    keys.execute(
        "INSERT INTO hub.operator_quota (device_id, at, snapshot, received_at) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (device_id) DO UPDATE SET snapshot = EXCLUDED.snapshot",
        device.id,
        T0,
        json.dumps(list(entries)),
        T0,
    )


def _file(name: str, used: float | None = None, state: str = "usable", **fields: Any) -> Json:
    """A token file as an earlier runner reported it (`_files`)."""
    # a complete reading: the week unused, so the selection figure is the share left of the 5 hours
    windows = (
        []
        if used is None
        else [window("five_hour", used, format_time(LATER)), window("seven_day", 0, format_time(LATER))]
    )
    fetched = None if used is None else format_time(T0)
    return _subscription(name, state, windows=windows, **{"fetched_at": fetched, **fields})


def _settings(keys: Keys, access_pref: str = "auto", model: str | None = None, **fallback: bool) -> None:
    keys.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at, fallback_own_to_dfx,"
        " fallback_operator_to_platform) VALUES (%s, %s, %s, 'en', %s, %s, %s) ON CONFLICT (user_id) DO UPDATE SET"
        " model_access = EXCLUDED.model_access, model_id = EXCLUDED.model_id,"
        " fallback_own_to_dfx = EXCLUDED.fallback_own_to_dfx,"
        " fallback_operator_to_platform = EXCLUDED.fallback_operator_to_platform",
        keys.bill.scene.writer.id,
        access_pref,
        model,
        T0,
        fallback.get("own_to_dfx", False),
        fallback.get("operator_to_platform", True),
    )


def _limit(keys: Keys, key: str, kind: str, session: str, **columns: Any) -> None:
    """A limit the hub keeps for an access (`hub.access_limit`), made an hour before `T0` on the scene's device
    unless `columns` say otherwise."""
    values = {
        "at": T0 - timedelta(hours=1),
        "until": None,
        "model": None,
        "identity": None,
        "device_id": keys.device.id,
    }
    values.update(columns)
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, org_id, session_id, created_at, at, until, model,"
        " identity, device_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        uuid7(),
        key,
        kind,
        keys.org,
        session,
        values["at"],
        *values.values(),
    )


def _refused(keys: Keys, session: str, key: str, at: datetime, effect: str = "deferred") -> None:
    """A `429` the session's gateway observed on the access `key` at `at`, as the hub judged it (`effect`)."""
    keys.execute(
        "INSERT INTO hub.access_observation (id, session_id, seq, org_id, device_id, access_key, status, effect, at,"
        " received_at) VALUES (%s, %s, 1, %s, %s, %s, '429', %s, %s, %s)",
        uuid7(),
        session,
        keys.org,
        keys.device.id,
        key,
        effect,
        at,
        at,
    )


def _log(keys: Keys, session: str) -> list[tuple[Any, ...]]:
    return keys.rows(
        "SELECT seq, trigger, kind, source, chosen, wait, reason, applied, candidates FROM hub.access_decision"
        " WHERE session_id = %s ORDER BY seq",
        session,
    )


def _candidates(keys: Keys, session: str) -> dict[str, Json]:
    """The candidates of the session's newest decision, by key."""
    return {item["key"]: item for item in _log(keys, session)[-1][8]}


def _current(keys: Keys, session: str) -> tuple[Any, ...]:
    [row] = keys.rows(
        "SELECT seq, kind, source, key, wait, cause, applied, decided_at FROM hub.session_access WHERE session_id = %s",
        session,
    )
    return row


def test_the_subscription_with_the_most_free_quota_wins(keys: Keys, caplog: pytest.LogCaptureFixture) -> None:
    writer = keys.bill.scene.writer.id
    low = _further(keys, writer, 60)
    high, tie = _further(keys, writer, 10), _further(keys, writer, 10)
    never = _further(keys, writer)
    session = _session(keys)
    with caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
        order = _decide(keys, session, T0 + timedelta(minutes=1))
    best = min(high, tie)  # equal figures: by key
    assert order == Order("subscription", SHARED, best)
    # the current order of the session: not applied, since no runner obeys it yet
    assert _current(keys, session) == (
        1,
        "subscription",
        SHARED,
        best,
        None,
        {"trigger": "start", "reason": None},
        False,
        T0 + timedelta(minutes=1),
    )
    # the log holds every candidate with its figure, the time of its reading, the placements counted and its rank
    [row] = _log(keys, session)
    assert row[:8] == (1, "start", "subscription", SHARED, best, None, None, False)
    assert [item["key"] for item in row[8]] == sorted([low, high, tie, never])
    found = _candidates(keys, session)
    assert found[low] == {
        "key": low,
        "source": SHARED,
        "eligible": True,
        "reason": None,
        "free": pytest.approx(40.0),
        "measured_at": format_time(T0),
        "placements": 0,
        "rank": pytest.approx(40.0),
        "until": None,
    }
    assert (found[high]["free"], found[tie]["rank"]) == (pytest.approx(90.0), pytest.approx(90.0))
    assert (found[never]["free"], found[never]["measured_at"], found[never]["rank"]) == (None, None, None)
    # the log line of the decision, next to `scheduler.placed`
    [line] = [record.getMessage() for record in caplog.records if "access.chosen" in record.getMessage()]
    texts = {low: "40.0", high: "90.0", tie: "90.0", never: "unread"}
    assert line == (
        f"access.chosen session={session} device={keys.device.id} trigger=start seq=1 kind=subscription source=shared"
        f" key={best} wait=- reason=- applied=no candidates=" + ",".join(f"{key}={texts[key]}" for key in sorted(texts))
    )


def test_placements_since_the_reading_never_outweigh_a_higher_figure(keys: Keys) -> None:
    """The owner's rule of 2026-12-16: every start in flight takes the subscription with the highest figure; the
    sessions placed on it since its reading are counted and logged, and decide only between equal figures."""
    writer = keys.bill.scene.writer.id
    first, second = _further(keys, writer, 20), _further(keys, writer, 25)  # 80 and 75 free

    def start(n: int, device: Actor | None = None, applied: bool = True) -> tuple[str, str | None]:
        session = _session(keys, device)
        order = _decide(keys, session, T0 + timedelta(seconds=n), applied=applied)
        assert order is not None
        return session, order.key

    one, key = start(1)
    assert key == first
    assert _current(keys, one)[6] is True
    # starts in flight on any device: the higher figure wins every time, the placements only grow
    for n, device in ((2, keys.issuer), (3, None), (4, keys.issuer)):
        assert start(n, device)[1] == first
    last, key = start(5, keys.issuer)
    assert key == first
    found = _candidates(keys, last)
    assert (found[first]["placements"], found[first]["free"], found[first]["rank"]) == (4, 80.0, 80.0)
    assert (found[second]["placements"], found[second]["rank"]) == (0, 75.0)
    # a session does not count itself when the hub decides for it again
    assert _decide(keys, one, T0 + timedelta(seconds=7), applied=True) == Order("subscription", SHARED, first)
    assert _candidates(keys, one)[first]["placements"] == 4
    # a new reading changes the figure: the other subscription is higher now and takes the next start
    _read(
        keys,
        first,
        writer,
        [window("five_hour", 30, format_time(LATER)), window("seven_day", 0, format_time(LATER))],
        T0 + timedelta(minutes=10),
    )
    session, key = start(660)
    assert key == second
    assert (_candidates(keys, session)[first]["placements"], _candidates(keys, session)[first]["rank"]) == (0, 70.0)
    # at an equal figure the fewer placements decide, then the key
    _read(
        keys,
        second,
        writer,
        [window("five_hour", 30, format_time(LATER)), window("seven_day", 0, format_time(LATER))],
        T0 + timedelta(seconds=630),
    )
    assert start(661)[1] == first  # 70 each: the first has no placement since its reading, the second one
    assert start(662)[1] == min(first, second)  # one each: by key


def test_a_burst_onto_subscriptions_without_a_reading_spreads(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    first, second = sorted([_further(keys, writer), _further(keys, writer)])
    sessions: list[str] = []

    def start(n: int) -> str | None:
        sessions.append(_session(keys, keys.issuer if n % 2 else None))
        order = _decide(keys, sessions[-1], T0 + timedelta(seconds=n), applied=True)
        assert order is not None
        return order.key

    assert [start(1), start(2), start(3), start(4)] == [first, second, first, second]
    assert start(5) == first  # two live sessions each: by key
    # only live sessions count for a subscription without a reading
    keys.execute("UPDATE hub.session SET state = 'failed' WHERE id = ANY(%s::uuid[])", [sessions[1], sessions[3]])
    assert start(6) == second
    assert _candidates(keys, sessions[-1])[first]["placements"] == 3
    # a subscription with a figure ranks before every one without, however little is left of it
    measured = _further(keys, writer, 99)
    assert start(7) == measured
    assert start(8) == measured


def test_a_token_file_is_no_candidate_and_an_order_on_one_is_decided_again(keys: Keys) -> None:
    """ADR-538, amended 2026-12-27: a token file of a device is no subscription and no access. A granted organization
    is offered none, whatever a snapshot an earlier hub stored still says, and a session whose order names one leaves it
    by the walk every session takes (`_former`, reason `token`)."""
    device = keys.bill.platform(keys.device)
    _grant_operator_subscriptions(keys)
    _settings(keys, "subscription")
    _files(keys, device, _file("max-01", 0), _file("max-02", 5))
    session = _session(keys, device)
    assert _decide(keys, session, T0, applied=True) == Order(reason=access.UNAVAILABLE)
    assert _candidates(keys, session) == {}
    # the order an earlier hub made, carried out by the session's runner: no candidate and nothing to wait for
    keys.execute(
        "UPDATE hub.session_access SET kind = 'subscription', source = 'file', key = 'operator:max-01', wait = NULL,"
        " applied = true WHERE session_id = %s",
        session,
    )
    seq = _current(keys, session)[0]
    shared = _further(keys, keys.bill.scene.writer.id, 20)  # 80 free: less than the file's 100
    order = _decide(keys, session, T0 + timedelta(minutes=1), again=True)
    assert order == Order("subscription", SHARED, shared)
    assert _current(keys, session)[:5] == (seq + 1, "subscription", SHARED, shared, None)
    found = _candidates(keys, session)
    assert set(found) == {shared, "operator:max-01"}
    left = found["operator:max-01"]
    assert (left["source"], left["eligible"], left["reason"]) == (FILE, False, "token")
    assert (left["free"], left["measured_at"], left["until"]) == (None, None, None)
    # the next decision knows nothing of it any more
    assert _decide(keys, session, T0 + timedelta(minutes=2)) == Order("subscription", SHARED, shared)
    assert set(_candidates(keys, session)) == {shared}


def test_two_simultaneous_starts_on_different_devices_see_each_other(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    first, second = _further(keys, writer, 20), _further(keys, writer, 25)  # 80 and 75 free
    sessions = [_session(keys), _session(keys, keys.issuer)]
    for session in sessions:
        _obeys(keys, session)
    hub = keys.hub
    decided, go = threading.Event(), threading.Event()
    orders: dict[int, Order | None] = {}

    def start(n: int) -> None:
        with hub.pool.connection() as connection, connection.transaction():
            orders[n] = access.decide(
                connection,
                sessions[n],
                T0 + timedelta(seconds=n + 1),
                trigger=access.START,
                catalog=hub.config.model_catalog,
                root_key=hub.config.platform_root_key,
            )
            if n == 0:
                decided.set()
                assert go.wait(30)  # the placement is not committed yet

    threads = [threading.Thread(target=start, args=(n,)) for n in (0, 1)]
    threads[0].start()
    assert decided.wait(30)
    threads[1].start()
    # the advisory locks of this test's database (other tests use the same server)
    ours = "locktype = 'advisory' AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
    waiting: list[tuple[Any, ...]] = []
    for _ in range(600):
        waiting = keys.rows(f"SELECT objid FROM pg_locks WHERE {ours} AND NOT granted")
        if waiting:
            break
        threads[1].join(0.05)
    # the second start waits for the first one's commit under the advisory locks: the first holds the lock of the
    # audit chain and the lock of the choice, and the second waits for the audit chain's first - the order every
    # transaction that places a session takes them in, so two placements never wait for each other
    held = keys.rows(f"SELECT objid FROM pg_locks WHERE {ours} AND granted ORDER BY objid")
    assert held == [(AUDIT_LOCK,), (access.ACCESS_LOCK,)]
    assert waiting == [(AUDIT_LOCK,)]
    assert 1 not in orders
    go.set()
    for thread in threads:
        thread.join(30)
    # ... and then counts it - which decides nothing against a higher figure: 80 against 75 (2026-12-16)
    assert orders == {0: Order("subscription", SHARED, first), 1: Order("subscription", SHARED, first)}
    assert _candidates(keys, sessions[1])[first]["placements"] == 1
    assert _candidates(keys, sessions[1])[second]["rank"] == 75.0


def test_every_reason_a_candidate_is_excluded_for(keys: Keys) -> None:
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    _settings(keys, "subscription")
    soon = T0 + timedelta(hours=1)
    full = _further(keys, writer, 100)  # used up until LATER
    fable_full = _further(keys, writer, windows=[window("weekly:Fable", 100, format_time(soon))])
    # `throttled` refused this session with a `429` (P1 of 2026-12-22); used up for Fable until later than every other
    # release, so the waits of the Fable session below stay as they were
    refusing, refused, throttled, foreign = (
        _further(keys, writer, 5),
        _further(keys, writer, 5),
        _further(keys, writer, windows=[window("weekly:Fable", 100, format_time(LATER))]),
        _further(keys, reader, 5),
    )
    keys.execute("UPDATE hub.org_member SET consented = false WHERE principal_id = %s", reader)
    gone = uuid7()
    # what holds for every session: a login the record needs, a block, a deferral and a mark with and without an end
    login, blocked, deferred, exhausted = (_further(keys, writer, 5) for _ in range(4))
    unknown = _further(keys, writer)  # never read, used up without a known release
    keys.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
        " VALUES (%s, %s, 'token_expired', NULL, %s, %s, %s)",
        login,
        writer,
        T0,
        T0,
        keys.device.id,
    )
    session = _session(keys)
    _limit(keys, blocked, "blocked", session)
    _limit(keys, deferred, "deferred", session, until=T0 + limits.DEFER)
    _limit(keys, exhausted, "exhausted", session, until=soon + timedelta(hours=1))
    _limit(keys, unknown, "exhausted", session)
    keys.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, source, key, cause, applied, decided_at)"
        " VALUES (%s, 1, 'subscription', 'shared', %s, '{}', true, %s)",
        session,
        gone,
        T0,
    )
    # what holds for this session only: a model the subscription refused, a refusal of this device's runner
    _settings(keys, "subscription", OPUS)
    for model in (OPUS, FABLE):
        _limit(keys, refusing, "refused_model", session, model=model, until=LATER)
    _limit(keys, refused, "runner_refused", session)
    _refused(keys, session, throttled, T0 - timedelta(seconds=30))
    assert _decide(keys, session, T0) == Order("subscription", SHARED, fable_full)
    found = _candidates(keys, session)
    assert {key: item["reason"] for key, item in found.items()} == {
        full: "used_up",
        fable_full: None,
        refusing: "refuses_model",
        refused: "runner_refused",
        throttled: "rate_limited",
        foreign: "not_eligible",
        gone: "not_released",
        login: "token",
        blocked: "blocked",
        deferred: "deferred",
        exhausted: "used_up",
        unknown: "used_up",
    }
    assert {item["reason"] for item in found.values()} - {None} == set(access.REASONS)
    assert all(item["eligible"] is (item["reason"] is None) for item in found.values())
    assert (found[full]["until"], found[full]["free"]) == (format_time(LATER), 0.0)
    assert found[exhausted]["until"] == format_time(soon + timedelta(hours=1))
    # one that was never read has no figure, also while the hub keeps it used up
    assert (found[unknown]["until"], found[unknown]["free"]) == (None, None)
    assert (found[gone]["free"], found[gone]["source"]) == (None, SHARED)
    # a deferred one names the end of its deferral
    assert (found[deferred]["free"], found[deferred]["until"]) == (0.0, format_time(T0 + limits.DEFER))
    # the refusal of the runner and of the model name no release of the subscription's quota
    assert (found[refused]["until"], found[refusing]["until"]) == (None, format_time(LATER))
    # used up for the session's model: the week of Fable counts for a Fable session only
    _settings(keys, "subscription", FABLE)
    waits = _decide(keys, session, T0)
    assert _candidates(keys, session)[fable_full]["reason"] == "used_up"
    # nothing is eligible: the session waits for the earliest release - the end of the deferral of the deferred one
    assert waits == Order("subscription", SHARED, deferred, T0 + limits.DEFER, False)
    # ... or, with a deferral that ends later, on the used-up subscription with the earliest release; it looks again
    # before it, at the next try of the one used up for a time nobody knows (`Step.again`) - the time it waited for
    # already, which stands (`recheck`)
    keys.execute("UPDATE hub.access_limit SET until = %s WHERE access_key = %s", LATER, deferred)
    waits = _decide(keys, session, T0)
    assert _candidates(keys, session)[deferred]["until"] == format_time(LATER)
    again = T0 + limits.DEFER
    assert waits == Order("subscription", SHARED, fable_full, again, False)
    assert _current(keys, session)[4] == {"until": format_time(again), "dfx_choice": False}
    # no known release at all: the session waits on the used-up one until the time of the next try - never no access
    # for a subscription that is only used up (2026-12-14)
    _settings(keys, "subscription")
    used = [full, fable_full, refusing, refused, throttled, login, blocked, deferred, exhausted]
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = ANY(%s::uuid[])", used)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, unknown, again, False)
    # no subscription that serves the session at all: no access
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", unknown)
    assert _decide(keys, session, T0) == Order(reason=access.UNAVAILABLE)
    assert _current(keys, session)[1:7] == (
        None,
        None,
        None,
        None,
        {"trigger": "start", "reason": access.UNAVAILABLE},
        False,
    )


def test_a_session_whose_only_access_is_held_for_an_unknown_time_waits(keys: Keys) -> None:
    """2026-12-14: the organization's only subscription was used up with a release nobody knew, and every subagent on
    it got no access (`model_access_unavailable`) instead of a wait. A subscription that serves the session but is
    used up, blocked or refused by the runner for a time nobody knows gives a wait until the time of its next try
    (`limits.PROBE`), for a main session and a child alike; only a session nothing serves gets no access."""
    writer = keys.bill.scene.writer.id
    _settings(keys, "subscription")
    retry = T0 + limits.PROBE
    # used up by its windows, the reset unknown
    only = _further(keys, writer, windows=[window("five_hour", 100, None)])
    session = _session(keys)
    child = _child(keys, session)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, only, retry)
    found = _candidates(keys, session)[only]
    assert (found["reason"], found["until"]) == ("used_up", None)  # the time of the next try is no release
    # decided again before that time: the same time stands
    assert _decide(keys, session, T0 + timedelta(minutes=5)) == Order("subscription", SHARED, only, retry)
    assert _decide(keys, child, T0, trigger=access.CHILD) == Order(wait_until=retry, reason=access.QUOTA)
    # blocked by its provider: the child waits as well, the main session has nothing to start on
    _read(keys, only, writer, [window("five_hour", 5, format_time(LATER))], T0)
    _limit(keys, only, "blocked", session)
    assert _decide(keys, child, T0, trigger=access.CHILD) == Order(wait_until=retry, reason=access.QUOTA)
    assert _candidates(keys, child)[only]["reason"] == "blocked"
    assert _decide(keys, session, T0) == Order(wait_until=retry, reason=access.UNAVAILABLE)
    # a used-up one is preferred to a blocked one: the main session can start there and wait
    used_up = _further(keys, writer)
    _limit(keys, used_up, "exhausted", session)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, used_up, retry)
    # none is released any more: nothing serves the session
    keys.execute("DELETE FROM hub.subscription_use")
    assert _decide(keys, child, T0, trigger=access.CHILD) == Order(reason=access.UNAVAILABLE)


def test_a_running_child_waits_for_the_login_of_its_only_subscription(keys: Keys) -> None:
    """ADR-4686: the device reported the login of the shared subscription refused, and nothing else serves. Without an
    access the runner would end the running child with its queued instructions, so it waits for the login."""
    writer = keys.bill.scene.writer.id
    _settings(keys, "subscription")
    only = _further(keys, writer, 5)
    session = _session(keys)
    child = _child(keys, session, model_access="subscription")
    new = _child(keys, session, model_access=None)
    keys.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
        " VALUES (%s, %s, 'token_expired', NULL, %s, %s, %s)",
        only,
        writer,
        T0,
        T0,
        keys.device.id,
    )
    waits = Order(wait_until=T0 + limits.PROBE, reason=access.UNAVAILABLE)  # no quota is used up
    assert _decide(keys, child, T0, trigger=access.CHILD) == waits
    assert _candidates(keys, child)[only]["reason"] == "token"
    # decided again before that time, also by a restarted hub: the same time stands
    assert _decide(keys, child, T0 + timedelta(minutes=5)) == waits
    # a main session and a child that has not started get no access, as before
    assert _decide(keys, session, T0) == Order(reason=access.UNAVAILABLE)
    assert _decide(keys, new, T0, trigger=access.CHILD) == Order(reason=access.UNAVAILABLE)
    # the login works again: the child goes on where it ran
    keys.execute("DELETE FROM hub.subscription_need")
    assert _decide(keys, child, T0 + timedelta(minutes=6)) == Order("subscription", SHARED, only)


def test_a_running_child_waits_for_its_refused_own_login(keys: Keys) -> None:
    """ADR-4686: the shared subscription the child ran on is gone, and the owner's own login, the only other access,
    was refused. The order waits with the true reason instead of naming nothing."""
    writer = keys.bill.scene.writer.id
    _settings(keys, "subscription")
    _record(keys, writer, "claude_subscription")
    session = _session(keys)
    child = _child(keys, session, model_access="subscription")
    new = _child(keys, session, model_access=None)
    _limit(keys, limits.own_key(writer), "blocked", session)
    waits = Order(wait_until=T0 + limits.PROBE, reason=access.UNAVAILABLE)
    assert _decide(keys, child, T0) == waits
    assert _candidates(keys, child)["own"]["reason"] == "blocked"
    assert _decide(keys, child, T0 + timedelta(minutes=5)) == waits
    assert _decide(keys, session, T0) == Order(reason=access.UNAVAILABLE)
    assert _decide(keys, new, T0, trigger=access.CHILD) == Order(reason=access.UNAVAILABLE)
    # the login was renewed: the child goes on
    keys.execute("UPDATE hub.access_limit SET ended_at = %s", T0)
    assert _decide(keys, child, T0 + timedelta(minutes=6)) == Order("subscription", "own")


@pytest.mark.parametrize("held", ["subscription", "api_key", "shared"])
def test_a_running_child_waits_for_its_deleted_credential(keys: Keys, held: str) -> None:
    """ADR-4686: the credential the child ran on is deleted and nothing else serves. The order waits, so the runner
    keeps the child with its queued instructions, and names an access again once a credential is stored."""
    writer = keys.bill.scene.writer.id
    kind = "api_key" if held == "api_key" else "subscription"
    _settings(keys, kind)
    session = _session(keys)
    child = _child(keys, session, model_access=kind)

    def store() -> Order:
        if held == "shared":
            return Order(kind, SHARED, _further(keys, writer, 5))
        _record(keys, writer, "anthropic_api_key" if held == "api_key" else "claude_subscription")
        return Order(kind, "own")

    # nothing to wait for before the child ever had an access
    assert _decide(keys, child, T0) == Order(reason=access.UNAVAILABLE)
    given = store()
    assert _decide(keys, child, T0) == given
    keys.execute("DELETE FROM hub.subscription_use")
    keys.execute("DELETE FROM hub.credential WHERE owner_id = %s", writer)
    waits = Order(wait_until=T0 + limits.PROBE, reason=access.UNAVAILABLE)
    assert _decide(keys, child, T0) == waits
    assert _decide(keys, child, T0 + timedelta(minutes=5)) == waits
    # a main session gets no access, as before
    assert _decide(keys, session, T0) == Order(reason=access.UNAVAILABLE)
    given = store()
    assert _decide(keys, child, T0 + timedelta(minutes=6)) == given


def test_a_wait_without_an_access_keeps_its_beginning_and_is_told_once(keys: Keys) -> None:
    """ADR-4686, KONZEPT E-106: the provider refused the child's turn for a time, then its credential was deleted. The
    order is renewed every `limits.PROBE`: its end moves, the beginning of the wait does not, and the owner of the task
    is told once. An access that serves ends the wait; the next one has its own beginning and its own notice."""
    writer = keys.bill.scene.writer.id
    _settings(keys, "api_key")
    child = _child(keys, _session(keys), model_access="api_key")
    _record(keys, writer, "anthropic_api_key")
    assert _decide(keys, child, T0, applied=True) == Order("api_key", "own")
    for state, reason in (("working", None), ("idle", "model_rate_limit")):
        keys.bill.meter.desk.transition(child, state, reason)
    told: list[Notification] = []

    def renewed(at: datetime) -> tuple[Order | None, Json]:
        order = _decide(keys, child, at, trigger=access.TIMER, again=True, notices=told)
        return order, _current(keys, child)[5]

    def notices() -> list[tuple[str, datetime]]:
        return [(str(row.recipient_id), row.created_at) for row in told if row.kind == TASK_ATTENTION]

    keys.execute("DELETE FROM hub.credential WHERE owner_id = %s", writer)
    for turn in range(4):
        at = T0 + turn * limits.PROBE
        order, cause = renewed(at)
        assert order == Order(wait_until=at + limits.PROBE, reason=access.UNAVAILABLE)
        assert cause["since"] == format_time(T0)
    assert notices() == [(writer, T0)]
    # a credential is stored: the child is served, and no order of it names a beginning
    _record(keys, writer, "anthropic_api_key")
    order, cause = renewed(T0 + 4 * limits.PROBE)
    assert (order, "since" in cause) == (Order("api_key", "own"), False)
    keys.execute("DELETE FROM hub.credential WHERE owner_id = %s", writer)
    again = T0 + 5 * limits.PROBE
    assert renewed(again)[1]["since"] == format_time(again)
    assert notices() == [(writer, T0), (writer, again)]


def test_a_running_child_does_not_wait_for_a_release_a_person_ended(keys: Keys) -> None:
    """The shared record is still stored, but no longer released: a decision of its owner, not a lost credential."""
    writer = keys.bill.scene.writer.id
    _settings(keys, "subscription")
    only = _further(keys, writer, 5)
    child = _child(keys, _session(keys), model_access="subscription")
    assert _decide(keys, child, T0) == Order("subscription", SHARED, only)
    keys.execute("DELETE FROM hub.subscription_use")
    assert _decide(keys, child, T0) == Order(reason=access.UNAVAILABLE)


def test_an_own_subscription_used_up_for_an_unknown_time_is_a_wait(keys: Keys) -> None:
    """The owner's own subscription whose latest limit names no release is used up and waits until the time of its
    next try - never a wait until a time that has passed, and never no access; the continuation names no release."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, "claude_subscription")
    _settings(keys, "subscription")
    session = _session(keys)
    _obeys(keys, session)
    assert _decide(keys, session, T0) == Order("subscription", "own")
    keys.execute(
        "INSERT INTO hub.quota_limit (owner_id, at, until, readable, device_id, fetched_at)"
        " VALUES (%s, %s, NULL, true, %s, %s)",
        writer,
        T0,
        keys.device.id,
        T0,
    )
    retry = T0 + limits.PROBE
    assert _decide(keys, session, T0, again=True) == Order("subscription", "own", None, retry)
    former = _current(keys, session)[5]["former"]
    assert (former["why"], former.get("until")) == ("exhausted", None)
    child = _child(keys, session)
    assert _decide(keys, child, T0, trigger=access.CHILD) == Order(wait_until=retry, reason=access.QUOTA)


def test_a_fable_session_is_ranked_by_the_figure_for_fable(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    later = format_time(LATER)
    # 81 free in general, 9 free for Fable; and 50 free for both
    general = _further(
        keys,
        writer,
        windows=[window("five_hour", 10, later), window("seven_day", 10, later), window("weekly:Fable", 90, later)],
    )
    even = _further(keys, writer, 50)
    session = _session(keys)
    _settings(keys, "auto", OPUS)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, general)
    assert _candidates(keys, session)[general]["free"] == pytest.approx(81.0)
    _settings(keys, "auto", FABLE)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, even)
    assert _candidates(keys, session)[general]["free"] == pytest.approx(9.0)
    # a model the subscriptions do not run: the session runs their default there, the general figure counts
    _settings(keys, "auto", DEEPSEEK)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, general)


def test_a_record_the_hub_does_not_verify_is_no_candidate(keys: Keys) -> None:
    """The decision follows the hub's verdict of "My subscriptions" (owner rule 2026-12-10): a record whose stored
    signature is no writer's of its owner shows no figure there and is never placed on, however free its reading."""
    writer = keys.bill.scene.writer.id
    forged = _further(keys, writer, 5, forged=True)
    signed = _further(keys, writer, 60)
    session = _session(keys)
    _settings(keys, "subscription")
    assert _decide(keys, session, T0) == Order("subscription", SHARED, signed)
    found = _candidates(keys, session)
    assert (found[forged]["reason"], found[forged]["free"]) == ("not_eligible", None)
    assert (found[signed]["reason"], found[signed]["free"]) == (None, pytest.approx(40.0))
    # the rows another member reads of the owner's subscriptions carry the same verdict
    with keys.hub.pool.connection() as connection:
        reader = UUID(keys.bill.scene.reader.id)
        rows = summary.shared_rows(connection, usable_by(connection, reader, None), T0, None)
    verdicts = {row.key: (row.verdict, row.usage is None) for row in rows}
    assert verdicts[forged] == ("unverifiable", True)
    assert verdicts[signed] == ("verified", False)
    # alone, the forged record leaves nothing to start on
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", signed)
    decided = _decide(keys, session, T0)
    assert decided is not None
    assert decided.key is None


def org_further(
    keys: Keys,
    author: Actor,
    used: float | None,
    kind: str = "claude_subscription",
    *,
    primary: bool = False,
    windows: list[Json] | None = None,
    forged: bool = False,
    holder: Actor | None = None,
) -> str:
    """A subscription the organization owns (ADR-1892), released for its sessions, with a reading whose five-hour
    window is `used` percent full (or with `windows`; without either: never read); `kind`: of the first agent program,
    or `openai_subscription` of the second one, which may be the organization's `primary` record of the kind. Its use
    names the organization, as the client or the database writes it (`credential_org_use_insert`). Sealed under the
    organization's credential key of epoch 1, signed by `author` (`forged`: with a stranger's key in its name), and
    held by the scene's device or by `holder` (a wrap of the current epoch, `eligibility.ORG_KEY_HOLDER`); its record
    ID."""
    org = keys.org
    record = org_credential(keys, org, kind, primary=primary, author=author, forged=forged)
    keys.execute(
        "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
        " VALUES ('cred', %s, 1, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        org,
        (holder or keys.device).id,
        b"\x00" * 80,
        keys.bill.scene.admin.id,
        b"\x00" * 64,
        T0,
    )
    keys.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, false, %s, %s)"
        " ON CONFLICT (credential_id) DO NOTHING",
        record,
        org,
        json.dumps([org]),
        T0,
    )
    if used is not None:
        windows = [window("five_hour", used, format_time(LATER)), window("seven_day", 0, format_time(LATER))]
    if windows is not None:
        _read(keys, record, org, windows, T0)
    return record


def test_a_subscription_the_organization_owns_serves_its_sessions(keys: Keys) -> None:
    """The regression of 2026-12-22: a subscription an organization owns (ADR-1892) whose record its admin wrote is a
    candidate of the organization's sessions by the hub's verdict - before, every such record was `unverifiable`, so
    the decision gave it `not_eligible` and never placed a session on it. One a member that is no admin signed stays
    `not_eligible`, however free its reading."""
    scene = keys.bill.scene
    owned = org_further(keys, scene.admin, 60)
    foreign = org_further(keys, scene.reader, 5)
    session = _session(keys)
    _settings(keys, "subscription")
    assert _decide(keys, session, T0) == Order("subscription", SHARED, owned)
    found = _candidates(keys, session)
    assert (found[owned]["reason"], found[owned]["free"]) == (None, pytest.approx(40.0))
    assert (found[foreign]["reason"], found[foreign]["free"]) == ("not_eligible", None)


def test_the_order_between_the_kinds_with_the_owners_own_accesses(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    hour = T0 + timedelta(hours=1)
    # nothing at all: no access
    session = _session(keys)
    assert _decide(keys, session, T0) == Order(reason=access.UNAVAILABLE)
    assert _log(keys, session)[0][8] == []
    # a session that is not placed gets no decision
    _task_id, waiting = keys.bill.scene.start_session(placed=False)
    assert _decide(keys, waiting, T0) is None
    assert keys.rows("SELECT count(*) FROM hub.session_access WHERE session_id = %s", waiting) == [(0,)]
    # the owner's own subscription comes first
    pooled = _further(keys, writer, 20)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, pooled)
    _record(keys, writer, "claude_subscription")
    assert _decide(keys, session, T0) == Order("subscription", "own")
    # used up: the session waits on it and is offered DFX access; never silently
    keys.execute(
        'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at, device_id)'
        " VALUES (%s, 'five_hour', 100, %s, NULL, %s, %s), (%s, 'weekly:Fable', 100, %s, NULL, %s, %s)",
        writer,
        hour,
        T0,
        keys.device.id,
        writer,
        LATER,
        T0,
        keys.device.id,
    )
    assert _decide(keys, session, T0) == Order("subscription", "own", None, hour, True)
    # a child session does not wait
    child = _child(keys, session)
    assert _decide(keys, child, T0, trigger=access.CHILD) == Order(
        wait_until=hour, dfx_choice=True, reason=access.QUOTA
    )
    assert _log(keys, child)[0][:8] == (
        1,
        "child",
        None,
        None,
        None,
        {"until": format_time(hour), "dfx_choice": True},
        access.QUOTA,
        False,
    )
    # no choice while the organization's credit is used up
    keys.bill.add_prices()
    keys.execute("INSERT INTO hub.credit_account (org_id, balance_micro_usd) VALUES (%s, 0)", keys.org)
    assert _decide(keys, session, T0) == Order("subscription", "own", None, hour, False)
    keys.execute("UPDATE hub.credit_account SET balance_micro_usd = 5000000 WHERE org_id = %s", keys.org)
    # the task's consent or the owner's setting allows the organization's subscriptions
    _task(keys, session, model_consent=True)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, pooled)
    _task(keys, session, model_consent=False)
    _settings(keys, own_to_dfx=True)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, pooled)
    _settings(keys)
    # the week of a model's family counts on the own subscription for a required model only (ADR-641 section 6)
    keys.execute("UPDATE hub.quota_snapshot SET used_percent = 10 WHERE \"window\" = 'five_hour'")
    _settings(keys, "auto", FABLE)
    assert _decide(keys, session, T0) == Order("subscription", "own")
    _task(keys, session, model_id=FABLE)
    assert _decide(keys, session, T0) == Order("subscription", "own", None, LATER, True)
    # a required model no subscription runs: the owner still belongs to `own`, DFX access needs the crossing rule
    _task(keys, session, model_id=DEEPSEEK)
    assert _decide(keys, session, T0) == Order(reason=access.UNAVAILABLE)
    _task(keys, session, model_id=None)
    _settings(keys)
    keys.execute("UPDATE hub.quota_snapshot SET used_percent = 100 WHERE \"window\" = 'five_hour'")
    # the own API key follows the used-up own subscription; alone it is the only step of its preference
    _record(keys, writer, "anthropic_api_key")
    assert _decide(keys, session, T0) == Order("api_key", "own")
    _settings(keys, "api_key")
    assert _decide(keys, session, T0) == Order("api_key", "own")
    # an own record the device cannot open: tried again later, nothing to start on
    _settings(keys, "subscription")
    keys.execute("UPDATE hub.org_member SET consented = false WHERE principal_id = %s", writer)
    assert _decide(keys, session, T0) == Order(wait_until=T0 + access.RECHECK, reason=access.UNAVAILABLE)
    assert _candidates(keys, session)[pooled]["reason"] == "not_eligible"


def _account(keys: Keys, *records: str) -> None:
    """The devices that measured the records named one account for all of them (`hub.subscription_account`)."""
    keys.execute(
        "INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)"
        " SELECT id, owner_id, %s, %s, 'measured' FROM hub.credential WHERE id = ANY(%s::uuid[])",
        "ab" * 32,
        T0,
        list(records),
    )


def _own_login(keys: Keys, kind: str, *opens: str) -> tuple[str, str]:
    """The writer's own subscription of `kind` and a session pinned to its program, on a device that announced `opens`
    of the features for the second program's other logins (`shared.OPENS`): `(session, record)`. It is the only device
    of the organization that runs sessions, as the model picker asks them all. The caller unbinds the settings."""
    settings.bind(keys.hub.config)
    writer, entry = keys.bill.scene.writer.id, BY_KIND[kind]
    keys.execute(
        "UPDATE hub.device SET features = array(SELECT f FROM unnest(features) f WHERE f <> ALL(%s::text[]))"
        " || %s::text[] WHERE id = %s",
        [*OPENS, AGENT_CODEX],
        [*opens, AGENT_CODEX],
        keys.device.id,
    )
    keys.execute(
        "UPDATE hub.wg_device SET unassigned_seq = assigned_seq + 1 WHERE device_id = %s AND unassigned_seq IS NULL",
        keys.issuer.id,
    )
    _record(keys, writer, kind)
    session = _session(keys)
    keys.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " SELECT task_id, %s, %s, 'subscription', %s FROM hub.session WHERE id = %s"
        " ON CONFLICT (task_id) DO UPDATE SET agent_program = EXCLUDED.agent_program,"
        " provider_family = EXCLUDED.provider_family, access_kind = EXCLUDED.access_kind",
        entry.program,
        entry.family,
        T0,
        session,
    )
    [(own,)] = keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = %s", writer, kind)
    return session, own


def _own_offered(keys: Keys, kind: str) -> set[bool]:
    """Whether the writer's model picker offers the models of the kind's family on the own subscription: every one a
    subscription of the family runs. One its provider runs on an API key alone is `not_offered` there whatever the
    login, and one its provider retired is no model of the picker, for either program."""
    response = keys.bill.scene.writer.browser.get(f"/v1/orgs/{keys.org}/models")
    assert response.status_code == 200, response.text
    family = BY_KIND[kind].family
    found = {
        model["model_id"]: entry
        for model in response.json()["models"]
        if model["provider_family"] == family
        for entry in model["access"]
        if entry["kind"] == "subscription"
    }
    runs = {
        *CATALOG["access"]["subscription"]["allowed"],
        *(model.model_id for model in FAMILY_MODELS.get(family, ()) if "subscription" in model.kinds),
    }
    refused = {model for model, entry in found.items() if entry["reason"] == choice.NOT_OFFERED}
    assert refused == found.keys() - runs
    return {entry["available"] for model, entry in found.items() if model in runs}


@each_kind()
@pytest.mark.parametrize("opens", [(), (PROGRAM_PERSONAL,), (PROGRAM_RECORDS,)], ids=["none", "personal", "records"])
def test_a_duplicate_own_subscription_serves_from_the_organizations(
    keys: Keys, subscription_kind: str, opens: tuple[str, ...]
) -> None:
    """HOT-39: the account of the owner's own subscription already is a subscription of one of the owner's
    organizations, so the session takes that one without any crossing consent, and the model picker offers nothing on
    the own one. Every device opens a further record of an organization of the first program, one of the second only a
    device that announced `model.program_records`: without it the own login stays, or the session had no access."""
    try:
        session, own = _own_login(keys, subscription_kind, *opens)
        pooled = org_further(keys, keys.bill.scene.admin, 20, subscription_kind)
        own_stays = Order("subscription", "own"), {True}
        assert (_decide(keys, session, T0), _own_offered(keys, subscription_kind)) == own_stays
        _account(keys, own, pooled)
        serves = PROGRAM_RECORDS in opens or subscription_kind in walk_kinds()  # those every device opens
        expected = (Order("subscription", SHARED, pooled), {False}) if serves else own_stays
        assert (_decide(keys, session, T0), _own_offered(keys, subscription_kind)) == expected
    finally:
        settings.unbind()


@pytest.mark.parametrize("opens", [(), (PROGRAM_PERSONAL,)], ids=["none", "personal"])
def test_a_duplicate_of_the_organizations_primary_login_serves_from_it_on_every_device(
    keys: Keys, opens: tuple[str, ...]
) -> None:
    """The organization's primary login of the second program needs no feature of the device."""
    kind = "openai_subscription"
    try:
        session, own = _own_login(keys, kind, *opens)
        primary = org_further(keys, keys.bill.scene.admin, 20, kind, primary=True)
        _account(keys, own, primary)
        assert _decide(keys, session, T0) == Order("subscription", SHARED, primary)
    finally:
        settings.unbind()


@each_kind()
@pytest.mark.parametrize("opens", [True, False])
def test_a_duplicate_of_a_persons_released_subscription_serves_from_it(
    keys: Keys, subscription_kind: str, opens: bool
) -> None:
    """The same for a subscription a person released for the organization. Every device opens such a record of the first
    program, one of the second only a device that announced `model.program_personal`: without it the own login stays,
    since skipped for a record that serves nobody there it would leave its owner's session without any access."""
    try:
        session, own = _own_login(keys, subscription_kind, *([PROGRAM_PERSONAL] if opens else []))
        lent = _further(keys, keys.bill.scene.reader.id, 20, kind=subscription_kind)
        _account(keys, own, lent)
        found = _decide(keys, session, T0), _own_offered(keys, subscription_kind)
        serves = opens or subscription_kind in walk_kinds()  # those every device opens
        own_stays = Order("subscription", "own"), {True}
        assert found == ((Order("subscription", SHARED, lent), {False}) if serves else own_stays)
    finally:
        settings.unbind()


@each_kind()
def test_a_duplicate_stays_while_no_device_opens_the_credentials_of_the_releasing_member(
    keys: Keys, subscription_kind: str
) -> None:
    """Review 2 of #3707: the released record of the same account is verified and the device announced the feature, but
    it holds no key of the member who released it, so the walk refuses that record there. The own login stays then, in
    the decision and in the picker: skipped before, its owner's session had no access at all."""
    try:
        session, own = _own_login(keys, subscription_kind, PROGRAM_PERSONAL)
        writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
        lent = _further(keys, reader, 20, kind=subscription_kind)
        _account(keys, own, lent)
        family = None if subscription_kind in walk_kinds() else BY_KIND[subscription_kind].family
        keys.execute("UPDATE hub.org_member SET consented = false WHERE principal_id = %s", reader)
        with keys.hub.pool.connection() as connection:
            found = opening.substitutes(connection, UUID(writer), family, lambda: None)
            assert [item.owner for item in found] == [reader]
            on = opening.yields_on(
                connection, UUID(writer), family, [keys.device.id], lambda: None, org=keys.org, private=False
            )
            assert on == frozenset()
        assert _decide(keys, session, T0) == Order("subscription", "own")
        assert _own_offered(keys, subscription_kind) == {True}
    finally:
        settings.unbind()


@each_kind()
def test_the_model_picker_offers_the_operators_pool_only_with_a_platform_device(
    keys: Keys, subscription_kind: str
) -> None:
    """The decision reads the pool on a platform device alone, so the picker offers nothing on it without one, for
    either program."""
    operator, family = keys.bill.scene.reader.id, BY_KIND[subscription_kind].family
    settings.bind(keys.hub.config)
    try:
        keys.execute("UPDATE hub.device SET features = array_append(features, %s)", PROGRAM_PERSONAL)
        _further(keys, operator, 20, orgs=[], pool=True, kind=subscription_kind)
        _grant_operator_subscriptions(keys, operator)

        def offered() -> bool:
            response = keys.bill.scene.writer.browser.get(f"/v1/orgs/{keys.org}/models")
            assert response.status_code == 200, response.text
            return any(
                entry["available"]
                for model in response.json()["models"]
                if model["provider_family"] == family
                for entry in model["access"]
                if entry["kind"] in ("subscription", "operator")
            )

        assert not offered()
        keys.bill.platform(keys.issuer)
        assert offered()
    finally:
        settings.unbind()


def test_dfx_access_on_the_sessions_device(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    _settings(keys, "platform")
    session = _session(keys)
    # an org device without a per-device DFX key of the organization has none
    assert _decide(keys, session, T0) == Order(reason=access.UNAVAILABLE)
    keys.issuer_ready()
    keys.bill.add_prices()
    keys.issued()
    assert _decide(keys, session, T0) == Order("platform")
    # a platform device has the platform key
    on_platform = _session(keys, keys.issuer)
    assert _decide(keys, on_platform, T0) == Order("platform")
    # after used-up subscriptions of the organization only with the owner's setting
    used = _further(keys, writer, 100)
    _settings(keys, "auto", operator_to_platform=False)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, used, LATER, False)
    _settings(keys, "auto", operator_to_platform=True)
    assert _decide(keys, session, T0) == Order("platform")
    # a required model only DFX access runs, for an owner with an own access: with the crossing rule
    _record(keys, writer, "anthropic_api_key")
    _task(keys, session, model_id=DEEPSEEK)
    assert _decide(keys, session, T0) == Order(reason=access.UNAVAILABLE)
    _settings(keys, "auto", own_to_dfx=True)
    assert _decide(keys, session, T0) == Order("platform")


def _private_org(keys: Keys, device: Actor) -> str:
    """A private organization of `writer` in which the device acts: assigned to its default workgroup."""
    org, wg, writer = new_id(), new_id(), keys.bill.scene.writer.id
    keys.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, true, %s, %s, %s, 0, '')",
        org,
        wg,
        writer,
        T0,
    )
    keys.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", wg, org)
    keys.execute("INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", wg, device.id)
    keys.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user', 'admin', 0),"
        " (%s, %s, 'device', 'device', 0)",
        org,
        writer,
        org,
        device.id,
    )
    return org


def test_the_hosted_orchestrator_runs_on_the_subscriptions_of_an_organization_of_its_owner(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    private = _private_org(keys, device)
    _record(keys, writer, "claude_subscription")
    profile = json.dumps(BUILTIN[ORCHESTRATOR].as_json())
    session = _session(keys, device, org_id=private)
    _task(keys, session, org_id=private, agent_profile=profile)
    # no organization of the owner has subscriptions for the device: the walk of every session
    assert _decide(keys, session, T0) == Order("subscription", "own")
    # a further subscription released for an organization of the owner: never the own access
    pooled = _further(keys, writer, 20)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, pooled)
    [row] = keys.rows(
        "SELECT org_id::text FROM hub.access_decision WHERE session_id = %s AND chosen = %s", session, pooled
    )
    assert row == (private,)  # the decision belongs to the session's own organization
    # whatever kind the owner prefers: their own API key serves it no more than their own subscription
    _settings(keys, "api_key")
    assert _decide(keys, session, T0) == Order("subscription", SHARED, pooled)
    _settings(keys)
    # a required model the subscriptions do not run: no access, never another model and never DFX access
    _task(keys, session, model_id=DEEPSEEK)
    assert _decide(keys, session, T0) == Order(reason=access.UNAVAILABLE)
    _task(keys, session, model_id=None)
    # the operator's pool by the verified platform log serves it as well
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", pooled)
    operator = _further(keys, writer, 10, orgs=[], pool=True)
    assert _decide(keys, session, T0) == Order("subscription", "own")
    _grant_operator_subscriptions(keys, writer)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, operator)
    # a subscription the device may not open serves nobody
    _kind(keys, device, "org")
    foreign = _further(keys, keys.bill.scene.reader.id, 20)
    keys.execute("UPDATE hub.org_member SET consented = false WHERE principal_id = %s", keys.bill.scene.reader.id)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", operator)
    assert _decide(keys, session, T0) == Order("subscription", "own")
    assert foreign not in _candidates(keys, session)
    _kind(keys, device, "platform")
    operator = _further(keys, writer, 10, orgs=[], pool=True)
    # only the main session of the built-in profile in the private organization of its owner
    child = _child(keys, session, device, org_id=private)
    _task(keys, child, org_id=private, agent_profile=profile)
    assert _decide(keys, child, T0) == Order("subscription", "own")
    other = json.dumps({**BUILTIN[ORCHESTRATOR].as_json(), "name": "review"})
    _task(keys, session, agent_profile=other)
    assert _decide(keys, session, T0) == Order("subscription", "own")
    _task(keys, session, agent_profile=profile)
    keys.execute("UPDATE hub.org SET private = false WHERE id = %s", private)
    assert _decide(keys, session, T0) == Order("subscription", "own")
    keys.execute("UPDATE hub.org SET private = true WHERE id = %s", private)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, operator)
    # the name decides, with or without the read-only lookups of ADR-912 (the snapshot before its migration)
    assert BUILTIN[ORCHESTRATOR].operations
    _task(keys, session, agent_profile=json.dumps({**BUILTIN[ORCHESTRATOR].as_json(), "operations": []}))
    assert _decide(keys, session, T0) == Order("subscription", SHARED, operator)
    _task(keys, session, agent_profile=profile)
    # an organization that is gone from the hub is nobody's private organization
    keys.execute("UPDATE hub.session SET org_id = %s WHERE id = %s", new_id(), session)
    assert _decide(keys, session, T0) == Order("subscription", "own")


def test_the_placement_and_a_child_decide_and_nothing_is_deleted(keys: Keys, caplog: pytest.LogCaptureFixture) -> None:
    desk, writer = keys.bill.meter.desk, keys.bill.scene.writer
    pooled = _further(keys, writer.id, 20)
    desk.online(keys.device)
    # the placement of a new task's main session decides its access, in its transaction
    with caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
        _task_id, session = desk.started()
    lines = [record.getMessage() for record in caplog.records]
    placed = next(n for n, line in enumerate(lines) if line.startswith(f"scheduler.placed session={session}"))
    assert lines[placed + 1].startswith(f"access.chosen session={session} ")
    row = _current(keys, session)
    assert row[:7] == (1, "subscription", SHARED, pooled, None, {"trigger": "start", "reason": None}, False)
    assert _log(keys, session)[0][:8] == (1, "start", "subscription", SHARED, pooled, None, None, False)
    # the creation of a child session decides the child's
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (_task_id, desk.wg)
    child = keys.bill.meter.ops.decide(session, "subagent.request")[1]["child_session_id"]
    assert _log(keys, child)[0][:8] == (1, "child", "subscription", SHARED, pooled, None, None, False)
    # an order that is not applied is no placement: the child's subscription is the one of its parent's order
    assert _candidates(keys, child)[pooled]["placements"] == 0
    # every further decision adds a log row and replaces the current order; nothing is deleted
    assert _decide(keys, session, T0) == Order("subscription", SHARED, pooled)
    assert _decide(keys, session, T0 + timedelta(seconds=1)) == Order("subscription", SHARED, pooled)
    assert [row[0] for row in _log(keys, session)] == [1, 2, 3]
    assert _current(keys, session)[0] == 3
    assert keys.rows("SELECT count(*) FROM hub.session_access") == [(2,)]
    assert keys.rows("SELECT count(*) FROM hub.access_decision") == [(4,)]


def test_without_a_bound_configuration_no_decision_is_made(keys: Keys, caplog: pytest.LogCaptureFixture) -> None:
    hub = keys.hub
    pooled = _further(keys, keys.bill.scene.writer.id, 20)
    session = _session(keys)
    settings.unbind()
    assert settings.access() is None
    with hub.pool.connection() as connection, connection.transaction():
        assert access.decide_placed(connection, session, T0, trigger=access.START) is None
    assert f"access.undecided session={session} trigger=start reason=unbound" in caplog.text
    assert keys.rows("SELECT count(*) FROM hub.access_decision") == [(0,)]
    settings.bind(hub.config)
    known = settings.access()
    assert known is not None
    assert (known.root_key, known.catalog) == (hub.config.platform_root_key, hub.config.model_catalog)
    assert "root_key" not in repr(known)
    with hub.pool.connection() as connection, connection.transaction():
        assert access.decide_placed(connection, session, T0, trigger=access.START) == Order(
            "subscription", SHARED, pooled
        )
    settings.unbind()
