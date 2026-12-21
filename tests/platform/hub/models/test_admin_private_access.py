"""U-HUB-models (ADR-1907, amends ADR-788 section 1): a session of an admin's private organization - private, its owner
the only active user member - is placed on every subscription the one rule releases for an organization its owner is
an active admin of, with the same selection and the same limits as a session of that organization; a member who is no
admin, another person's private organization, an organization that is not private and an admin who lost the role get
nothing new, and with the switch `admin_private_accesses` off nothing changes. The decision stays the private
organization's (`access_decision.org_id`)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import defaults
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, FEATURES, Switches
from agent_hub.health import subscriptions as health
from agent_hub.log.platform import PlatformState
from agent_hub.models import access, choice, explain, occasions
from agent_hub.models import quotas as models_quotas
from agent_hub.models.access import FILE, SHARED, Order
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import settings
from agent_hub.subscriptions import summary
from agent_hub.urgency import store as urgency_store
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    LATER,
    T0,
    _candidates,
    _child,
    _decide,
    _file,
    _files,
    _further,
    _limit,
    _private_org,
    _session,
    _task,
)
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions

WITHOUT = Switches("local", frozenset(FEATURES) - {ADMIN_PRIVATE_ACCESSES})
"""The test hub's switches with `admin_private_accesses` off."""


@pytest.fixture
def bound(keys: Keys) -> Iterator[None]:
    """The decision reads the hub configuration it is bound to (`agent_hub.scheduler.settings`)."""
    settings.bind(keys.hub.config)
    yield
    settings.bind(keys.hub.config)


def _role(keys: Keys, org: str, user: str, role: str) -> None:
    keys.execute("UPDATE hub.org_member SET role = %s WHERE org_id = %s AND principal_id = %s", role, org, user)


def _scene(keys: Keys) -> tuple[str, str, str]:
    """The writer is an active admin of the scene's organization and has a private organization the scene's device
    acts in; a further subscription of the reader - a member, no admin - is released for the scene's organization.
    `(private organization, the reader's record, a session of the private organization)`."""
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    _role(keys, keys.org, writer, "admin")
    private = _private_org(keys, keys.device)
    record = _further(keys, reader, 20)
    session = _session(keys, keys.device, org_id=private)
    _task(keys, session, org_id=private)
    return private, record, session


def _served(order: Order | None, record: str) -> bool:
    return order is not None and order.source == SHARED and order.key == record


def test_a_session_of_the_admins_private_organization_runs_on_the_organizations_subscription(
    keys: Keys, bound: None
) -> None:
    private, record, session = _scene(keys)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    # the decision belongs to the session's own organization, as for the hosted orchestrator
    [row] = keys.rows("SELECT org_id::text FROM hub.access_decision WHERE session_id = %s", session)
    assert row == (private,)
    # the same selection: the subscription with the higher figure of either organization wins
    better = _further(keys, keys.bill.scene.reader.id, 5)
    assert _decide(keys, session, T0 + timedelta(seconds=1)) == Order("subscription", SHARED, better)
    assert {record, better} <= set(_candidates(keys, session))
    # a subagent of the task as well - the rule is not the hosted orchestrator's main session only
    child = _child(keys, session, keys.device, org_id=private)
    _task(keys, child, org_id=private)
    assert _decide(keys, child, T0) == Order("subscription", SHARED, better)


def test_the_same_limits_hold(keys: Keys, bound: None) -> None:
    """A limit the hub keeps for the record (here: used up, reported by a session of the organization) holds for the
    private organization's session as well: the same counter, `hub.access_limit` by the record's access key."""
    _private, record, session = _scene(keys)
    other = _session(keys)
    _limit(keys, record, "exhausted", other, until=LATER)
    order = _decide(keys, session, T0)
    # it waits for the release on that record, as a session of the organization would (the wait spread per session)
    assert order is not None
    assert order.key == record
    assert order.wait_until is not None
    assert order.wait_until >= LATER
    assert _candidates(keys, session)[record]["reason"] == access.USED_UP


def test_the_admin_role_is_read_at_every_decision(keys: Keys, bound: None) -> None:
    _private, record, session = _scene(keys)
    writer = keys.bill.scene.writer.id
    assert _served(_decide(keys, session, T0), record)
    # demoted to a member: the next decision no longer takes the organization's subscriptions
    _role(keys, keys.org, writer, "member")
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=1)), record)
    _role(keys, keys.org, writer, "admin")
    assert _served(_decide(keys, session, T0 + timedelta(seconds=2)), record)
    # removed from the organization: nothing either
    keys.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
        keys.org,
        writer,
    )
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=3)), record)


def test_nobody_else_gains_anything(keys: Keys, bound: None) -> None:
    private, record, session = _scene(keys)
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    assert _served(_decide(keys, session, T0), record)
    # an organization that is not private
    keys.execute("UPDATE hub.org SET private = false WHERE id = %s", private)
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=1)), record)
    keys.execute("UPDATE hub.org SET private = true WHERE id = %s", private)
    # a private organization with a second active user member is nobody's private organization
    keys.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " VALUES (%s, %s, 'user', 'member', 0)",
        private,
        reader,
    )
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=2)), record)
    keys.execute("UPDATE hub.org_member SET removed_seq = 1 WHERE org_id = %s AND principal_id = %s", private, reader)
    assert _served(_decide(keys, session, T0 + timedelta(seconds=3)), record)
    # a session of the same organization whose owner is not its only user member (another person's task there)
    other = _session(keys, keys.device, org_id=private, owner_id=reader)
    _task(keys, other, org_id=private)
    assert not _served(_decide(keys, other, T0), record)
    # the private organization of a member who is no admin
    _role(keys, keys.org, writer, "member")
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=4)), record)
    # a device that does not act in the admin's organization: the runner could not admit it there
    _role(keys, keys.org, writer, "admin")
    keys.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
        keys.org,
        keys.device.id,
    )
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=5)), record)


def test_with_the_switch_off_nothing_changes(keys: Keys, bound: None) -> None:
    _private, record, session = _scene(keys)
    settings.bind(replace(keys.hub.config, features=WITHOUT))
    assert not _served(_decide(keys, session, T0), record)
    settings.bind(keys.hub.config)
    assert _served(_decide(keys, session, T0 + timedelta(seconds=1)), record)


def test_the_model_picker_offers_what_the_decision_places(keys: Keys, bound: None) -> None:
    """`GET /v1/orgs/{org}/models` of the private organization counts the organization's subscription in its pool
    while the switch is on, as the decision places its sessions (ADR-788: one rule for both)."""
    private, _record, _session_id = _scene(keys)
    writer = keys.bill.scene.writer.id
    hub = keys.hub

    def pooled(on: bool) -> bool:
        with hub.pool.connection() as connection:
            found = choice.org_models(
                connection,
                UUID(private),
                UUID(writer),
                now=T0,
                window=hub.config.device_online_seconds,
                platform=None,
                catalog=hub.config.model_catalog,
                admin_on=on,
            )
        return any(
            entry["kind"] == "operator" and entry["available"] for model in found["models"] for entry in model["access"]
        )

    assert pooled(True)
    assert not pooled(False)


# --- the operator's pool through the admin's organization (`access._files`, `choice.org_models`) ---


def _platform(keys: Keys) -> PlatformState | None:
    with keys.hub.pool.connection() as connection:
        return platform_state(connection, keys.hub.config.platform_root_key)


def _pool_scene(keys: Keys) -> tuple[str, str, Any]:
    """The scene's organization (the writer an active admin of it) is granted the operator's subscriptions in the
    verified platform log, the private organization is not; the scene's device is a platform device of both and reports
    the token file `max-01`. `(private organization, a session of it, the verified platform state)`."""
    writer = keys.bill.scene.writer.id
    _role(keys, keys.org, writer, "admin")
    device = keys.bill.platform(keys.device)
    private = _private_org(keys, device)
    _grant_operator_subscriptions(keys)
    _files(keys, device, _file("max-01", 10))
    session = _session(keys, device, org_id=private)
    _task(keys, session, org_id=private)
    return private, session, _platform(keys)


def test_the_operators_pool_of_the_admins_organization_serves_the_private_organization(keys: Keys, bound: None) -> None:
    private, session, platform = _pool_scene(keys)
    assert platform is not None
    assert platform.operator_subscribed(keys.org)
    assert not platform.operator_subscribed(private)
    assert _decide(keys, session, T0) == Order("subscription", FILE, "operator:max-01")
    writer, hub = keys.bill.scene.writer.id, keys.hub

    def operator(on: bool, user: str = writer) -> bool:
        with hub.pool.connection() as connection:
            found = choice.org_models(
                connection,
                UUID(private),
                UUID(user),
                now=T0,
                window=hub.config.device_online_seconds,
                platform=platform,
                catalog=hub.config.model_catalog,
                admin_on=on,
            )
        return any(
            entry["kind"] == "operator" and entry["available"] for model in found["models"] for entry in model["access"]
        )

    assert operator(True)
    assert not operator(False)
    # not for a member who is no admin, and not with the switch off
    _role(keys, keys.org, writer, "member")
    assert _decide(keys, session, T0 + timedelta(seconds=1)) != Order("subscription", FILE, "operator:max-01")
    assert not operator(True)
    _role(keys, keys.org, writer, "admin")
    settings.bind(replace(keys.hub.config, features=WITHOUT))
    assert _decide(keys, session, T0 + timedelta(seconds=2)) != Order("subscription", FILE, "operator:max-01")


# --- the occasions, the default access kind and the explanation ---


def test_a_release_of_the_admins_organization_wakes_a_waiting_session_of_the_private_organization(
    keys: Keys, bound: None
) -> None:
    """`occasions.unserved` and `_waiting_for` (through `_asked` and `_with_private`): a reading or a new release of a
    record of the admin's organization looks at the session of the private organization that has no access; not for
    a member who is no admin, and not with the switch off."""
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    _role(keys, keys.org, writer, "admin")
    private = _private_org(keys, keys.device)
    session = _session(keys, keys.device, org_id=private)
    _task(keys, session, org_id=private)
    record = _further(keys, reader, 20)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", record)
    assert _decide(keys, session, T0) == Order(reason=access.UNAVAILABLE)  # nothing released yet: no access
    keys.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, false, %s, %s)",
        record,
        reader,
        json.dumps([keys.org]),
        T0,
    )
    config = keys.hub.config

    def woken(found_config: Any = config) -> tuple[bool, bool]:
        with keys.hub.pool.connection() as connection:
            readings = occasions.unserved(connection, [record], found_config)
            released = occasions._waiting_for(connection, UUID(record), found_config)
        return UUID(session) in readings, UUID(session) in released

    assert woken() == (True, True)
    assert woken(replace(config, features=WITHOUT)) == (False, False)
    _role(keys, keys.org, writer, "member")
    assert woken() == (False, False)


def test_the_default_access_kind_and_the_explanation_follow_the_rule(keys: Keys, bound: None) -> None:
    """`agents.defaults._pooled` of the private organization (its owner's tasks start on the organization's
    subscriptions when an admin's organization releases one) and `explain.shown` (the labels of the token files of an
    admin's organization whose pool served the decision)."""
    private, _session_id, platform = _pool_scene(keys)
    writer, root = UUID(keys.bill.scene.writer.id), keys.hub.config.platform_root_key
    with keys.hub.pool.connection() as connection:
        assert defaults._pooled(connection, UUID(private), writer, root)
        assert explain.shown(connection, writer, UUID(private), platform, []).files
    _role(keys, keys.org, str(writer), "member")
    with keys.hub.pool.connection() as connection:
        assert not defaults._pooled(connection, UUID(private), writer, root)
        assert not explain.shown(connection, writer, UUID(private), platform, []).files


# --- the hold by urgency (`access.figure_org`, `urgency.store.live_figures`) ---


def test_the_hold_by_urgency_judges_by_the_figure_of_the_admins_organization(keys: Keys, bound: None) -> None:
    private, record, session = _scene(keys)
    order = _decide(keys, session, T0)
    assert order is not None
    assert _served(order, record)
    facts = SimpleNamespace(platform=None)
    reader = SimpleNamespace(org=UUID(private), admin=(UUID(keys.org),))
    with keys.hub.pool.connection() as connection:
        # the subscription of the admin's organization: that organization's figure
        assert access.figure_org(connection, facts, reader, order) == UUID(keys.org)  # type: ignore[arg-type]
        # no admin organizations (every other session, the switch off): the session's own, nothing read
        alone = SimpleNamespace(org=UUID(private), admin=())
        assert access.figure_org(connection, facts, alone, order) == UUID(private)  # type: ignore[arg-type]
        # an order without a subscription of the organization's pool: the session's own
        own = Order("subscription", access.OWN, None)
        assert access.figure_org(connection, facts, reader, own) == UUID(private)  # type: ignore[arg-type]
        # a record released for the private organization itself as well stays the session's own
        mine = _further(keys, keys.bill.scene.writer.id, 20, orgs=[private, keys.org])
        both = Order("subscription", SHARED, mine)
        assert access.figure_org(connection, facts, reader, both) == UUID(private)  # type: ignore[arg-type]
        # the job keeps the figures of the admin's organization for the private organization's live session
        kept = {org for org, _general, _fable in urgency_store.live_figures(connection, T0, None, admin=True)}
        assert {UUID(private), UUID(keys.org)} <= kept
        apart = {org for org, _general, _fable in urgency_store.live_figures(connection, T0, None, admin=False)}
        assert UUID(private) in apart
        assert UUID(keys.org) not in apart  # no session of the scene's organization lives on its subscriptions


def test_a_token_file_judges_by_the_first_granted_organization(keys: Keys, bound: None) -> None:
    private, session, platform = _pool_scene(keys)
    order = _decide(keys, session, T0)
    assert order == Order("subscription", FILE, "operator:max-01")
    reader = SimpleNamespace(org=UUID(private), admin=(UUID(keys.org),))
    with keys.hub.pool.connection() as connection:
        found = access.figure_org(connection, SimpleNamespace(platform=platform), reader, order)  # type: ignore[arg-type]
        assert found == UUID(keys.org)
        assert access.figure_org(connection, SimpleNamespace(platform=None), reader, order) == UUID(private)  # type: ignore[arg-type]


# --- the private organization's own views (D2) ---


def test_the_private_organizations_own_views_follow_its_sessions(keys: Keys, bound: None) -> None:
    """`GET /v1/orgs/{org}/quotas` for its owner, its figure (`summary.org_rows`) and the health state of a configured
    organization (`health.subscriptions.scope_waiting`): what its sessions may use, only while the switch is on and
    only for its owner; never another person's answer."""
    private, session, platform = _pool_scene(keys)
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    record = _further(keys, writer, 20)
    keys.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
        " VALUES (%s, %s, 'token_expired', 'human_check', %s, %s, %s)",
        record,
        writer,
        T0,
        LATER,
        keys.device.id,
    )
    window = keys.hub.config.device_online_seconds

    def views(on: bool, user: str = writer) -> tuple[bool, int, int]:
        with keys.hub.pool.connection() as connection:
            granted = models_quotas.org_quotas(
                connection, UUID(private), UUID(user), now=T0, window=window, platform=platform, admin=on
            )["operator"]["granted"]
            rows = summary.org_rows(connection, UUID(private), T0, platform, admin=on)
            waiting = health.scope_waiting(connection, UUID(private), T0, platform, admin=on)
        return bool(granted), len(rows), len(waiting)

    granted, rows, waiting = views(True)
    assert granted
    assert rows >= 2  # the token file and the record of the admin's organization
    assert waiting >= 1
    assert views(False) == (False, 0, 0)
    assert views(True, reader)[0] is False  # another person's quotas of the organization: nothing through the rule
    del session
