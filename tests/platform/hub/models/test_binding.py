"""U-HUB-models (ADR-791, ADR-818 section 11): the hub's decision respects the binding of a session - one provider
family and one model for its whole lifetime - and sets it with the first order a runner carries out. A bound session
is offered only accesses of its family; when they are used up it waits and never crosses to the other family."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.models import access, moves
from agent_hub.models.access import MISSING, OPERATOR, SHARED, USED_UP, Order, Settings, Step
from agent_hub.scheduler import settings as scheduler_settings
from agent_hub.scheduler.core import Placement
from agent_hub.sessions import compaction, compaction_kept
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import NOTHING, Continues, create_main_session
from agent_hub.sessions.taskstate import HUB, lock_task
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    DEEPSEEK,
    FABLE,
    LATER,
    STEPS,
    T0,
    _child,
    _decide,
    _further,
    _log,
    _obeys,
    _session,
    _settings,
    _task,
)
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.orgs.support import new_id

CLAUDE, OPENROUTER = "claude", "openrouter"
PRO = "deepseek/deepseek-v4-pro"


def _bound(keys: Keys, session: str) -> tuple[Any, ...]:
    [row] = keys.rows("SELECT bound_family, bound_model_id FROM hub.session WHERE id = %s", session)
    return row


def _dfx(keys: Keys) -> None:
    """DFX access on the scene's org device: a live per-device DFX key of the organization."""
    keys.issuer_ready()
    keys.bill.add_prices()
    keys.issued()


def _walk(steps: dict[str, Step], family: str, preference: str = "auto", **settings: bool) -> tuple[Any, list[str]]:
    asked: list[str] = []

    def look(step: str) -> Step:
        asked.append(step)
        return steps[step]

    found = access.walk(preference, Settings(**settings), lambda _step: True, look, family=family)
    return found, asked


# --- the steps of a bound session (no database) ---


def test_a_bound_session_walks_only_the_steps_of_its_family() -> None:
    assert access.plan("auto", CLAUDE) == ("subscription", "api_key", OPERATOR)
    assert access.plan("auto", OPENROUTER) == ("platform",)
    assert access.plan("subscription", CLAUDE) == ("subscription", OPERATOR)
    assert access.plan("api_key", CLAUDE) == ("api_key",)
    # the preference changed to the other family after the session was bound: every step of its family, as `auto`
    assert access.plan("platform", CLAUDE) == ("subscription", "api_key", OPERATOR)
    assert access.plan("subscription", OPENROUTER) == ("platform",)
    assert access.plan("other", CLAUDE) == ()
    # the own accesses are never asked for a session bound to DFX access: they neither serve it nor put its owner
    # into the cost class `own`, so it needs no crossing rule to stay where it is
    found, asked = _walk(STEPS, OPENROUTER)
    assert (found.found, asked) == (("platform", STEPS["platform"]), ["platform"])


def test_a_bound_family_with_nothing_free_waits_and_is_offered_no_crossing() -> None:
    used = {
        **STEPS,
        "subscription": Step(USED_UP, until=LATER),
        "api_key": Step(MISSING),
        OPERATOR: Step(USED_UP, SHARED, "record", LATER + timedelta(hours=1)),
    }
    # every crossing is allowed and DFX access is free: an unbound session would take it
    unbound = access.walk("auto", Settings(own_to_dfx=True), lambda _step: True, used.__getitem__)
    assert unbound.found == ("platform", STEPS["platform"])
    found, asked = _walk(used, CLAUDE, own_to_dfx=True)
    assert found.found is None
    assert [(when, step) for when, step, _held in found.releases] == [
        (LATER, "subscription"),
        (LATER + timedelta(hours=1), OPERATOR),
    ]
    assert found.choice is False
    assert "platform" not in asked
    assert access.order_of(found, depth=0, credit_exhausted=False) == Order("subscription", "own", None, LATER, False)


# --- the decision of a bound session ---


def test_the_binding_limits_the_candidates(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    pooled = _further(keys, writer, 20)
    _dfx(keys)
    # unbound: the organization's subscription comes before DFX access
    assert _decide(keys, _session(keys), T0) == Order("subscription", SHARED, pooled)
    # bound to DFX access: no subscription serves it, whatever the preference says - and none is even read
    on_dfx = _session(keys, bound_family=OPENROUTER, bound_model_id=DEEPSEEK)
    assert _decide(keys, on_dfx, T0, applied=True) == Order("platform")
    assert _log(keys, on_dfx)[-1][8] == []
    _settings(keys, "subscription")
    assert _decide(keys, on_dfx, T0, applied=True) == Order("platform")
    # bound to the Claude family: DFX access never serves it, also with the preference `platform`
    _settings(keys, "platform")
    on_claude = _session(keys, bound_family=CLAUDE)
    assert _decide(keys, on_claude, T0, applied=True) == Order("subscription", SHARED, pooled)
    # the bound model is the session's required model, whatever the task and the owner name now
    _settings(keys, "auto", FABLE)
    _task(keys, on_dfx, model_id=FABLE)
    assert _decide(keys, on_dfx, T0, applied=True) == Order("platform")
    with keys.hub.pool.connection() as connection:
        assert access.model_of(connection, on_dfx) == {"model_id": DEEPSEEK, "required": True}
        # bound to the family's default model: no model, and none is required
        assert access.model_of(connection, on_claude) == {"model_id": None, "required": False}
    # a binding to a model no access of its family runs: no access, never another family
    wrong = _session(keys, bound_family=CLAUDE, bound_model_id=DEEPSEEK)
    assert _decide(keys, wrong, T0, applied=True) == Order(reason=access.UNAVAILABLE)


def test_a_bound_family_that_is_used_up_waits_instead_of_crossing_over(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    used = _further(keys, writer, 100)
    # a session that waits on a used-up access starts there, so its order binds it to that family as well
    first = _session(keys)
    assert _decide(keys, first, T0, applied=True) == Order("subscription", SHARED, used, LATER, False)
    assert _bound(keys, first) == (CLAUDE, None)
    _dfx(keys)
    # unbound, after used-up subscriptions of the organization: DFX access (`fallback_operator_to_platform`)
    assert _decide(keys, _session(keys), T0) == Order("platform")
    # bound to the Claude family: it waits for the release of its family, and is offered no DFX access
    session = _session(keys, bound_family=CLAUDE)
    assert _decide(keys, session, T0, applied=True) == Order("subscription", SHARED, used, LATER, False)
    # the owner's setting and the task's consent change nothing: they cross cost classes, never families
    _settings(keys, "auto", own_to_dfx=True)
    _task(keys, session, model_consent=True)
    _record(keys, writer, "claude_subscription")
    keys.execute(
        'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at, device_id)'
        " VALUES (%s, 'five_hour', 100, %s, NULL, %s, %s)",
        writer,
        LATER + timedelta(hours=1),
        T0,
        keys.device.id,
    )
    assert _decide(keys, session, T0, applied=True) == Order("subscription", SHARED, used, LATER, False)
    # a child session of the family does not wait: it fails with the quota reason, as every child
    child = _child(keys, session)
    assert _decide(keys, child, T0, applied=True, trigger=access.CHILD) == Order(
        wait_until=LATER, dfx_choice=False, reason=access.QUOTA
    )
    assert _bound(keys, child) == (None, None)


def _own_used_up(keys: Keys, owner: str) -> None:
    """The owner's own subscription, used up until `LATER`."""
    _record(keys, owner, "claude_subscription")
    keys.execute(
        'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at, device_id)'
        " VALUES (%s, 'five_hour', 100, %s, NULL, %s, %s)",
        owner,
        LATER,
        T0,
        keys.device.id,
    )


def test_a_first_order_that_waits_offers_no_dfx_access_of_the_other_family(keys: Keys) -> None:
    """The first order of a session that waits binds it to the family of the access it waits on: it is offered the
    choice of a DFX access only when one of that family would serve - the bound session never takes the other."""
    writer = keys.bill.scene.writer.id
    _own_used_up(keys, writer)
    _dfx(keys)
    wait = Order("subscription", "own", None, LATER, False)
    # only DFX platform access would serve. A runner that chooses itself is not bound by the order: the choice stands
    loose = _session(keys)
    assert _decide(keys, loose, T0, applied=False) == Order("subscription", "own", None, LATER, True)
    assert _bound(keys, loose) == (None, None)
    # a runner that obeys: the order binds the session to the Claude family, where no DFX access serves - no choice
    first = _session(keys)
    assert _decide(keys, first, T0, applied=True) == wait
    assert _bound(keys, first) == (CLAUDE, None)
    [(wait_until, dfx_choice)] = keys.rows("SELECT wait_until, dfx_choice FROM hub.session WHERE id = %s", first)
    assert (wait_until, dfx_choice) == (LATER, False)
    # the bound session decided again gets the same order: nothing is recorded a second time
    assert _decide(keys, first, T0 + timedelta(seconds=1), again=True, trigger=access.TIMER) == wait
    assert len(_log(keys, first)) == 1
    # the consent the choice would have asked for changes nothing for it: the wait stays honest
    _task(keys, first, model_consent=True)
    assert _decide(keys, first, T0 + timedelta(seconds=2), again=True, trigger=access.CONSENT) == wait
    _task(keys, first, model_consent=False)
    # a subscription of the organization would serve - the same family: the choice is offered and can be honoured
    pooled = _further(keys, writer, 20)
    second = _session(keys)
    assert _decide(keys, second, T0, applied=True) == Order("subscription", "own", None, LATER, True)
    assert _bound(keys, second) == (CLAUDE, None)
    _task(keys, second, model_consent=True)
    assert _decide(keys, second, T0 + timedelta(seconds=1), again=True, trigger=access.CONSENT) == Order(
        "subscription", SHARED, pooled
    )


def test_an_access_of_the_other_family_serves_no_bound_session(keys: Keys) -> None:
    steps = ("subscription", "api_key", OPERATOR, "platform")
    session = _session(keys, bound_family=CLAUDE)
    hub = keys.hub
    with hub.pool.connection() as connection:
        facts = access.facts_of(connection, session, T0, hub.config.platform_root_key)
        assert facts is not None
        assert (facts.family, facts.bound, facts.model, facts.required) == (CLAUDE, True, None, False)
        reader = access.Reader(connection, facts, hub.config.model_catalog, facts.org)
        assert [reader.serves(step) for step in steps] == [True, True, True, False]
        # a session served across families before the binding existed: the access it ran on cannot be used
        assert reader.former(("platform", None, None, None, True)) == moves.Former("platform", moves.UNUSABLE)
        # the upstream of a running child's gateway bars the other upstream as well, also for an unbound child
        held = access.Reader(connection, replace(facts, family=None), hub.config.model_catalog, facts.org)
        held.gateway = "anthropic"
        assert [held.serves(step) for step in steps] == [True, True, True, False]


# --- the hub sets the binding ---


def test_the_hub_sets_the_binding_with_its_first_order_a_runner_carries_out(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    session = _session(keys)
    # no access: nothing to bind to
    assert _decide(keys, session, T0, applied=True) == Order(reason=access.UNAVAILABLE)
    assert _bound(keys, session) == (None, None)
    pooled = _further(keys, writer, 20)
    # an order for a runner that chooses itself binds nothing: that runner's first transition does
    assert _decide(keys, session, T0, applied=False) == Order("subscription", SHARED, pooled)
    assert _bound(keys, session) == (None, None)
    # the first order a runner carries out binds: the family of its access, and the model the session runs there
    _settings(keys, "auto", FABLE)
    assert _decide(keys, session, T0, applied=True) == Order("subscription", SHARED, pooled)
    assert _bound(keys, session) == (CLAUDE, FABLE)
    # for its whole lifetime: DFX access becomes available and preferred, the owner's model changes - it stays
    _dfx(keys)
    _settings(keys, "platform", DEEPSEEK)
    assert _decide(keys, session, T0 + timedelta(seconds=1), applied=True) == Order("subscription", SHARED, pooled)
    assert _bound(keys, session) == (CLAUDE, FABLE)
    # a model the access kind does not run is not the bound one: the default of the kind
    on_dfx = _session(keys)
    _settings(keys, "platform", FABLE)
    assert _decide(keys, on_dfx, T0, applied=True) == Order("platform")
    assert _bound(keys, on_dfx) == (OPENROUTER, keys.hub.config.model_catalog.platform_default)
    plain = _session(keys)
    _settings(keys, "auto", DEEPSEEK)
    assert _decide(keys, plain, T0, applied=True) == Order("subscription", SHARED, pooled)
    assert _bound(keys, plain) == (CLAUDE, None)


def test_the_order_that_binds_the_main_session_says_what_its_task_shows(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-5798: the task keeps whether its main session compacts early for the model that session runs. The binding
    fixes the model, so a later default of the owner changes nothing of it, and a child's binding never does."""
    monkeypatch.setattr(compaction, "window_of", lambda _catalog, model: 200_000 if model == FABLE else 1_000_000)
    _further(keys, keys.bill.scene.writer.id, 20)
    session = _session(keys)

    def kept() -> Any:
        query = "SELECT t.compaction->>'reason' FROM hub.task t JOIN hub.session s ON s.task_id = t.id WHERE s.id = %s"
        return keys.rows(query, session)[0][0]

    assert kept() is None
    child = _child(keys, session, requested_model=FABLE)
    _decide(keys, child, T0, applied=True, trigger=access.CHILD)
    assert (_bound(keys, child), kept()) == ((CLAUDE, FABLE), None)
    _settings(keys, "auto", FABLE)
    _decide(keys, session, T0, applied=True)
    assert (_bound(keys, session), kept()) == ((CLAUDE, FABLE), "window")
    _settings(keys, "auto", DEEPSEEK)
    with keys.hub.pool.connection() as connection, connection.transaction():
        [(task,)] = connection.execute("SELECT task_id FROM hub.session WHERE id = %s", (session,)).fetchall()
        assert compaction_kept.keep(connection, [task]) == []


def _placed(keys: Keys, first: str, continues: Continues = NOTHING) -> str:
    """The next main session of the task of `first` as the hub creates it (`lifecycle.create_main_session`): its row
    with the marks of the session it continues, then the placement on the scene's device, which decides its model
    access in the same transaction."""
    hub = keys.hub
    scheduler_settings.bind(hub.config)
    session = UUID(new_id())
    [(task_id,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", first)
    with hub.pool.connection() as connection, connection.transaction():
        task = lock_task(connection, task_id)
        assert task is not None
        placement = Placement(keys.device.id, 0)
        create_main_session(connection, task, session, placement, T0, actor=HUB, effects=Effects(), continues=continues)
    return str(session)


def test_a_successor_and_a_child_take_the_binding_over(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    pooled = _further(keys, writer, 20)
    _dfx(keys)
    first = _session(keys, bound_family=OPENROUTER, bound_model_id=PRO)
    _obeys(keys, first)
    # the session that continues it after a device failure: its binding, although a subscription is free - by the
    # decision of its placement, which reads the session it continues from its row
    successor = _placed(keys, first, Continues(failover_of=UUID(first)))
    assert _log(keys, successor)[0][1:5] == ("start", "platform", None, None)
    assert _bound(keys, successor) == (OPENROUTER, PRO)
    assert _decide(keys, successor, T0, again=True) == Order("platform")
    assert len(_log(keys, successor)) == 1
    # a new main session of the task that continues nothing gets a binding of its own (ADR-791 section 2)
    fresh = _placed(keys, first)
    assert _log(keys, fresh)[0][1:5] == ("start", "subscription", SHARED, pooled)
    assert _bound(keys, fresh) == (CLAUDE, None)
    # a child nobody chose a model for takes its parent's binding (ADR-791 section 2): family and model
    child = _child(keys, first)
    assert _decide(keys, child, T0, applied=True, trigger=access.CHILD) == Order("platform")
    assert _bound(keys, child) == (OPENROUTER, PRO)
    with keys.hub.pool.connection() as connection:
        assert access.model_of(connection, child) == {"model_id": PRO, "required": True}
    # a model a person chose - the child's request, or the task's - binds the child to that model's family
    asked = _child(keys, first, requested_model=FABLE)
    assert _decide(keys, asked, T0, applied=True, trigger=access.CHILD) == Order("subscription", SHARED, pooled)
    assert _bound(keys, asked) == (CLAUDE, FABLE)
    tasked = _child(keys, first)
    _task(keys, tasked, model_id=FABLE)
    assert _decide(keys, tasked, T0, applied=True, trigger=access.CHILD) == Order("subscription", SHARED, pooled)
    assert _bound(keys, tasked) == (CLAUDE, FABLE)
    # an unbound parent leaves the child as it is
    parent = _session(keys)
    plain = _child(keys, parent)
    assert _decide(keys, plain, T0, applied=True, trigger=access.CHILD) == Order("subscription", SHARED, pooled)
    assert _bound(keys, plain) == (CLAUDE, None)


def test_a_role_model_of_the_task_leaves_the_child_its_parents_binding(keys: Keys) -> None:
    """ADR-1012 section 4 with ADR-791 section 2: a role model the hub stored on the task is a preference, not a model
    someone chose - a child that names none takes its parent's binding, so the task does not mix provider families
    (`access.CHOSEN_MODEL`); a person's model of the task still binds the child to that model's family."""
    writer = keys.bill.scene.writer.id
    pooled = _further(keys, writer, 20)
    _dfx(keys)
    first = _session(keys, bound_family=OPENROUTER, bound_model_id=PRO)
    _obeys(keys, first)
    child = _child(keys, first)
    _task(keys, child, model_id=FABLE, model_by_role=True)
    assert _decide(keys, child, T0, applied=True, trigger=access.CHILD) == Order("platform")
    assert _bound(keys, child) == (OPENROUTER, PRO)
    with keys.hub.pool.connection() as connection:
        assert access.model_of(connection, child) == {"model_id": PRO, "required": True}
    # the same model as a person's choice for the task: it binds the child to that model's family
    chosen = _child(keys, first)
    _task(keys, chosen, model_id=FABLE, model_by_role=False)
    assert _decide(keys, chosen, T0, applied=True, trigger=access.CHILD) == Order("subscription", SHARED, pooled)
    assert _bound(keys, chosen) == (CLAUDE, FABLE)
