"""U-HUB-models (ADR-1907, amends ADR-788 section 1): a session of an admin's private organization - private, its owner
the only active user member - is placed on every subscription the one rule releases for an organization its owner is
an active admin of, with the same selection, the same limits and the same hold by urgency as a session of that
organization; a member who is no admin, another person's private organization, an organization that is not private
and an admin who lost the role get nothing new, and with the switch `admin_private_accesses` off nothing changes. The
decision and the hold stay the private organization's (`access_decision.org_id`, `urgency_hold.org_id`). Only a device
whose runner announced `model.admin_private` gets such an order, and the private organization's views (its model
picker, its quotas, its default access kind, its figure) count an organization only while a device of the private
organization can serve it; its health state counts only its own records (#2282). Every switch is read from
the configuration of the request, the job or the decision's binding - also right after a start, before the first
binding."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import threading
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.agents import combinations, defaults, review2_fallback, review_child
from agent_hub.config import HubConfig, load_config
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.device.features import ADMIN_PRIVATE, AGENT_CODEX, MODEL_ACCESS_ORDER, PROGRAM_RECORDS
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, FEATURES, Switches
from agent_hub.health import jobs as health_jobs
from agent_hub.health import subscriptions as health
from agent_hub.health.subscriptions import StateStore
from agent_hub.models import access, candidate_rows, choice, explain, occasions
from agent_hub.models.access import SHARED, Order
from agent_hub.scheduler import settings
from agent_hub.sessions.effects import Effects
from agent_hub.subscriptions import shared, summary
from agent_hub.subscriptions import verdict as verdict_rule
from agent_hub.urgency import jobs as urgency_jobs
from agent_hub.urgency import rule
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.models import programs
from tests.platform.hub.models.candidate_support import PROGRAM as SECOND
from tests.platform.hub.models.candidate_support import pin as _pin
from tests.platform.hub.models.support import Keys, stored_models
from tests.platform.hub.models.test_access import (
    LATER,
    T0,
    _account,
    _candidates,
    _child,
    _current,
    _decide,
    _further,
    _limit,
    _private_org,
    _session,
    _settings,
    _task,
    org_credential,
    org_further,
)
from tests.platform.hub.models.test_access_urgency import (
    NEXT,
    OPENAI,
    PROGRAMS,
    _again,
    _holds,
    _later,
    _low,
    _now,
    _placed,
    _used,
)
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions
from tests.platform.hub.models.test_review_child import ASTRA, _accepted
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.urgency.support import kept_as_computed
from tests.platform.kind_cases import each_kind

OPENAI_KIND = "openai_subscription"
WITHOUT = Switches("local", frozenset(FEATURES) - {ADMIN_PRIVATE_ACCESSES})
"""The test hub's switches with `admin_private_accesses` off."""
without_the_switch = pytest.mark.parametrize("switches", [WITHOUT], ids=["admin-private-off"])
"""A test hub whose configuration has the switch off (the fixture `switches` of `tests/platform/hub/conftest.py`)."""


@pytest.fixture
def hub_config(scene_db: HubDatabase, start_credit: str, switches: Switches | None) -> HubConfig:
    """The models suites' hub configuration with the feature switches of the test (`without_the_switch`), as
    `tests/platform/hub/urgency/test_jobs.py` builds it."""
    config = load_config(
        hub_environ(
            scene_db,
            AGENT_HUB_BILLING_START_CREDIT_USD=start_credit,
            AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY="",
        )
    )
    return config if switches is None else dataclasses.replace(config, features=switches)


@pytest.fixture
def states(monkeypatch: pytest.MonkeyPatch) -> StateStore:
    """The states the health job keeps, fresh for the test."""
    store = StateStore()
    monkeypatch.setattr(health, "STATES", store)
    return store


@pytest.fixture
def bound(keys: Keys) -> Iterator[None]:
    """The decision reads the hub configuration it is bound to (`agent_hub.scheduler.settings`)."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _role(keys: Keys, org: str, user: str, role: str) -> None:
    keys.execute("UPDATE hub.org_member SET role = %s WHERE org_id = %s AND principal_id = %s", role, org, user)


def _admits(keys: Keys, device: Actor, admits: bool = True) -> None:
    """The runner of `device` announced (or, an older runner, did not announce) that it admits such an order
    (`model.admin_private`); its other features stay."""
    keys.execute("UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s", ADMIN_PRIVATE, device.id)
    if admits:
        keys.execute(
            "UPDATE hub.device SET features = features || %s::text[] WHERE id = %s", [ADMIN_PRIVATE], device.id
        )


def _leaves(keys: Keys, org: str, principal: str, gone: bool = True) -> None:
    """`principal` leaves the organization (or joins it again)."""
    keys.execute(
        "UPDATE hub.org_member SET removed_seq = CASE WHEN %s THEN joined_seq + 1 END WHERE org_id = %s"
        " AND principal_id = %s",
        gone,
        org,
        principal,
    )


def _joins(keys: Keys, org: str, device: Actor) -> None:
    """`device` is an active device member of `org` (joined now, or its earlier membership active again)."""
    keys.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) SELECT %s, %s, 'device', 'device', 0"
        " WHERE NOT EXISTS (SELECT 1 FROM hub.org_member WHERE org_id = %s AND principal_id = %s)",
        org,
        device.id,
        org,
        device.id,
    )
    _leaves(keys, org, device.id, gone=False)


def _scene(keys: Keys) -> tuple[str, str, str]:
    """The writer is an active admin of the scene's organization and has a private organization the scene's device
    acts in, whose runner admits such orders; a further subscription of the reader - a member, no admin - is released
    for the scene's organization. `(private organization, the reader's record, a session of the private
    organization)`."""
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    _role(keys, keys.org, writer, "admin")
    private = _private_org(keys, keys.device)
    _admits(keys, keys.device)
    record = _further(keys, reader, 20)
    session = _session(keys, keys.device, org_id=private)
    _task(keys, session, org_id=private)
    return private, record, session


@each_kind()
def test_an_own_login_gives_way_to_an_admins_organizations_record_only_where_the_device_admits_it(
    keys: Keys, bound: None, subscription_kind: str
) -> None:
    """The border between organizations: the scene's organization holds a record of the account of the writer's own
    login. A session of the writer's private organization runs on it while its device admits such an order
    (`model.admin_private`) and the writer is an admin there; else that record serves no session here and
    the own login stays."""
    _private, _record_of_the_reader, session = _scene(keys)
    writer, second = keys.bill.scene.writer.id, subscription_kind == OPENAI_KIND
    if second:
        _pin(keys, session)
    _record(keys, writer, subscription_kind)
    [(own,)] = keys.rows(
        "SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = %s", writer, subscription_kind
    )
    held = org_further(keys, keys.bill.scene.admin, 20, subscription_kind, primary=second)
    _account(keys, own, held)
    owns = Order("subscription", "own")
    given = _decide(keys, session, T0)
    assert given is not None
    assert given.source == SHARED
    _admits(keys, keys.device, admits=False)
    assert _decide(keys, session, T0 + timedelta(seconds=1)) == owns
    _admits(keys, keys.device)
    _role(keys, keys.org, writer, "member")
    assert _decide(keys, session, T0 + timedelta(seconds=2)) == owns


def _served(order: Order | None, record: str) -> bool:
    return order is not None and order.source == SHARED and order.key == record


def _offered(keys: Keys, org: str) -> bool:
    """`GET /v1/orgs/{org}/models` of the writer offers the organization's pool for some model."""
    response = stored_models(keys.hub, keys.bill.scene.writer, org)
    assert response.status_code == 200, response.text
    return any(
        entry["kind"] == "operator" and entry["available"]
        for model in response.json()["models"]
        for entry in model["access"]
    )


def _granted(keys: Keys, org: str, actor: Actor | None = None) -> bool:
    """`GET /v1/orgs/{org}/quotas`: the operator's subscriptions are granted for the caller."""
    response = (actor or keys.bill.scene.writer).browser.get(f"/v1/orgs/{org}/quotas")
    assert response.status_code == 200, response.text
    return bool(response.json()["operator"]["granted"])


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
    _leaves(keys, keys.org, writer)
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
    _leaves(keys, keys.org, keys.device.id)
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=5)), record)


def test_an_older_runner_gets_no_such_order_and_the_organizations_sessions_keep_the_record(
    keys: Keys, bound: None
) -> None:
    """A runner that did not announce `model.admin_private` would refuse the order (`not_released`, `sealed_use`),
    and the hub would keep that refusal as a limit of the record on the device for every session (`runner_refused`):
    the hub orders such an access only to a device that announced it. On the old runner's device the private
    organization's session gets another access, the organization's own session keeps the record, and no refusal is
    kept; once the runner announces it, the private organization's session is placed on the record."""
    _private, record, session = _scene(keys)
    _admits(keys, keys.device, admits=False)
    ours = _session(keys)
    assert not _served(_decide(keys, session, T0), record)
    assert _served(_decide(keys, ours, T0), record)
    assert keys.rows("SELECT count(*) FROM hub.access_limit WHERE kind = 'runner_refused'") == [(0,)]
    _admits(keys, keys.device)
    assert _served(_decide(keys, session, T0 + timedelta(seconds=1)), record)
    assert _served(_decide(keys, ours, T0 + timedelta(seconds=1)), record)


UNASSIGN = (
    "UPDATE hub.wg_device SET unassigned_seq = {seq} WHERE device_id = %s"
    " AND wg_id IN (SELECT id FROM hub.wg WHERE org_id = %s)"
)
"""Unassign the device from every workgroup of an organization (`seq` `assigned_seq + 1`), or assign it again
(`NULL`); its membership stays."""


def _elsewhere(keys: Keys, member: str) -> str:
    """A further organization in which the scene's device is assigned to a workgroup where `member` has explicit write
    access: the device stays eligible for `member`'s `CK` through it, whatever its workgroups elsewhere."""
    org, wg, device = new_id(), new_id(), keys.device.id
    keys.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, %s, 0, 'h')",
        org,
        wg,
        member,
        T0,
    )
    keys.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", wg, org)
    joined = "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, %s, %s, 0)"
    keys.execute(joined, org, device, "device", "device")
    keys.execute(joined, org, member, "user", "member")
    keys.execute("INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", wg, device)
    keys.execute(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 0)", wg, member
    )
    return org


def test_a_device_enrolled_in_the_admins_organization_without_a_workgroup_there_gets_no_such_order(
    keys: Keys, bound: None
) -> None:
    """The device state lists a device's shared rows only for the organizations it is assigned to a workgroup of, and
    the runner admits a shared order only when its row names the organization: a device that is a member of the
    admin's organization without a workgroup there would refuse the order (`not_released`). The device stays eligible
    for the record's owner through a workgroup of another organization, so only that condition (`shared.ASSIGNED`)
    keeps the order away: it gets none, and the private organization's views promise none through it; assigned again,
    it serves."""
    private, record, session = _scene(keys)
    writer = keys.bill.scene.writer.id
    _elsewhere(keys, keys.bill.scene.reader.id)
    assert _served(_decide(keys, session, T0), record)
    keys.execute(UNASSIGN.format(seq="assigned_seq + 1"), keys.device.id, keys.org)
    still = "SELECT count(*) FROM hub.org_member WHERE org_id = %s AND principal_id = %s AND removed_seq IS NULL"
    assert keys.rows(still, keys.org, keys.device.id) == [(1,)]  # still a member of the organization
    with keys.hub.pool.connection() as connection:
        # the record's owner is still one whose `CK` the device may hold: eligibility alone would keep the order
        assert connection.execute(
            "SELECT 1 FROM hub.wg_device d JOIN hub.wg_access a ON a.wg_id = d.wg_id AND NOT a.inherited"
            " WHERE d.device_id = %s AND d.unassigned_seq IS NULL AND a.user_id = %s",
            (keys.device.id, keys.bill.scene.reader.id),
        ).fetchone()
        assert shared.admin_orgs(connection, private, writer, on=True, device=keys.device.id) == []
        assert shared.admin_orgs(connection, private, writer, on=True) == []
        assert shared.admin_orgs_of(connection, [private], on=True) == []
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=1)), record)
    assert not _offered(keys, private)
    keys.execute(UNASSIGN.format(seq="NULL"), keys.device.id, keys.org)
    assert _served(_decide(keys, session, T0 + timedelta(seconds=2)), record)
    assert _offered(keys, private)


def test_a_device_that_is_only_a_member_of_the_private_organization_promises_nothing(keys: Keys, bound: None) -> None:
    """The views of the private organization count the admin's organization only through a device assigned to a
    workgroup of the private organization (`shared.IN_PRIVATE`): a device that is only a member there runs no session
    of it, so its picker, default, quotas, figure and occasions promise nothing through it."""
    private, _record, _session_id = _scene(keys)
    writer = keys.bill.scene.writer.id
    assert _offered(keys, private)
    keys.execute(UNASSIGN.format(seq="assigned_seq + 1"), keys.device.id, private)
    with keys.hub.pool.connection() as connection:
        assert shared.admin_orgs(connection, private, writer, on=True) == []
        assert shared.admin_orgs_of(connection, [private], on=True) == []
        assert shared.admin_private_of(connection, [keys.org], on=True) == []
    assert not _offered(keys, private)
    keys.execute(UNASSIGN.format(seq="NULL"), keys.device.id, private)
    assert _offered(keys, private)


def test_an_older_central_executor_of_the_relay_gets_no_such_order_either(keys: Keys, bound: None) -> None:
    """The sessions of a platform device whose runner announced `model.relay` reach their model through a central
    executor of the relay, any of them (ADR-538 section 1). An executor whose runner did not announce
    `model.admin_private` checks the sealed use against the session's own organization only (`sealed_use`), and the
    hub would keep its refusal as a limit of the record (`runner_refused`): while any executor of the relay is older,
    the private organization's session on such a device gets no access of the admin's organization, the view promises
    none, and the organization's own session keeps the record; once the executor announces it and is an active device
    member of both organizations - the relay admits such an order only through its own verified logs - the session is
    placed on the record. A device outside the relay needs nothing of the executors."""
    private, record, session = _scene(keys)
    ours = _session(keys)
    executor = keys.issuer
    keys.execute(
        "UPDATE hub.device SET kind = 'platform', owner_org = NULL, state = 'active', certified_seq = 0, features = %s"
        " WHERE id = %s",
        [shared.RELAY_EXECUTOR, MODEL_ACCESS_ORDER],
        executor.id,
    )
    keys.execute(
        "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, 0, %s, %s)",
        executor.id,
        bytes(64),
        T0,
    )
    # the executor is older, but the session's device is no device of the relay: nothing of the executor counts
    assert _served(_decide(keys, session, T0), record)
    keys.bill.platform(keys.device)
    keys.execute(
        "UPDATE hub.device SET features = features || %s::text[] WHERE id = %s", [shared.RELAY_RUNNER], keys.device.id
    )
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=1)), record)
    assert not _offered(keys, private)
    assert _served(_decide(keys, ours, T0 + timedelta(seconds=1)), record)
    assert keys.rows("SELECT count(*) FROM hub.access_limit WHERE kind = 'runner_refused'") == [(0,)]
    # the executor of the relay is updated: its runner admits such orders - but only through its own verified logs, as
    # an active device member of both the private organization and the admin's organization (`book.private_refusal`,
    # `hosted.admin_orgs`); a newly certified executor that has not joined them yet would answer `sealed_use`
    _admits(keys, executor)
    _joins(keys, keys.org, executor)
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=2)), record)
    assert not _offered(keys, private)
    _joins(keys, private, executor)
    assert _served(_decide(keys, session, T0 + timedelta(seconds=2)), record)
    assert _offered(keys, private)
    _leaves(keys, keys.org, executor.id)
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=2)), record)
    assert not _offered(keys, private)
    _leaves(keys, keys.org, executor.id, gone=False)
    assert _served(_decide(keys, session, T0 + timedelta(seconds=2)), record)
    # only an executor that can still serve the relay counts: one below the minimum runner version, a decertified or
    # removed one and one certified after its newest central certificate take nothing of it
    # (`central.store.serving`, `executors`)
    _admits(keys, executor, admits=False)
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=3)), record)
    moment = iter(range(4, 20))
    for change, undo in (
        ("runner_version = NULL", "kind = kind"),
        ("state = 'decertified'", "state = 'active'"),
        ("state = 'removed'", "state = 'active'"),
        ("certified_seq = 1", "certified_seq = 0"),
    ):
        [(version,)] = keys.rows("SELECT runner_version FROM hub.device WHERE id = %s", executor.id)
        keys.execute(f"UPDATE hub.device SET {change} WHERE id = %s", executor.id)
        assert _served(_decide(keys, session, T0 + timedelta(seconds=next(moment))), record), change
        keys.execute(f"UPDATE hub.device SET {undo}, runner_version = %s WHERE id = %s", version, executor.id)
        assert not _served(_decide(keys, session, T0 + timedelta(seconds=next(moment))), record), undo


def test_with_the_switch_off_nothing_changes(keys: Keys, bound: None) -> None:
    _private, record, session = _scene(keys)
    settings.bind(replace(keys.hub.config, features=WITHOUT))
    assert not _served(_decide(keys, session, T0), record)
    settings.bind(keys.hub.config)
    assert _served(_decide(keys, session, T0 + timedelta(seconds=1)), record)


# --- what the views of the private organization promise (`GET /v1/orgs/{org}/models`, the default access kind) ---


def test_the_views_promise_an_organization_only_while_a_device_of_the_private_organization_serves_it(
    keys: Keys, bound: None
) -> None:
    """ADR-1907 section 2: the model picker and the default access kind of the private organization count the
    admin's organization only while one of its devices acts in that organization and its runner admits such an order
    - exactly when a decision of a session of it can place it there."""
    private, record, session = _scene(keys)
    writer, root = UUID(keys.bill.scene.writer.id), keys.hub.config.platform_root_key
    [(wg,)] = keys.rows("SELECT default_wg FROM hub.org WHERE id = %s", private)
    # a live DFX key of the private organization: without the organization's subscriptions its default is DFX access
    keys.execute(
        "INSERT INTO hub.dfx_key (request_id, org_id, device_id, requested_at) VALUES (%s, %s, %s, %s)",
        str(UUID(int=7)),
        private,
        keys.device.id,
        T0,
    )

    def default_kind() -> str:
        with keys.hub.pool.connection() as connection:
            return defaults.within(connection, wg, writer, root, None, admin_on=True)[0].kind

    assert _offered(keys, private)
    assert default_kind() == combinations.SUBSCRIPTION
    assert _served(_decide(keys, session, T0), record)
    # the only device of the private organization does not act in the admin's organization: nothing is promised
    _leaves(keys, keys.org, keys.device.id)
    assert not _offered(keys, private)
    assert default_kind() == combinations.PLATFORM
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=1)), record)
    # it acts there again, but its runner is older: nothing either
    _leaves(keys, keys.org, keys.device.id, gone=False)
    _admits(keys, keys.device, admits=False)
    assert not _offered(keys, private)
    assert default_kind() == combinations.PLATFORM
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=2)), record)
    _admits(keys, keys.device)
    assert _offered(keys, private)
    assert default_kind() == combinations.SUBSCRIPTION
    # the scene's own organization is unchanged by all of it
    assert _offered(keys, keys.org)


@without_the_switch
def test_with_the_switch_off_the_routes_and_the_device_state_answer_as_before(keys: Keys) -> None:
    """The routes read the switch from the request's configuration: off, the private organization's model picker
    and quotas count nothing of the admin's organization, `GET /v1/device/state` names no `subscriptions.admin_private`
    (the section is the former one), and `GET /v1/sessions/{session}` explains a decision made while the switch was on
    without the labels of the admin organization's token files."""
    # the device state of the scene's device, read before the private organization below exists (its rows are no
    # verified log, which the device state reads)
    subscriptions = keys.bill.meter.state(keys.device)["subscriptions"]
    assert subscriptions.pop("family_elected") is True  # whatever the switch
    assert "admin_private" not in subscriptions
    named = {"api", "shared", "duplicates", "usage_unknown", "usage_parts", "primary_renewal", "outcomes", "addresses"}
    assert set(subscriptions) == {*named, "run_usage_records", "renewal_claims", "read_copies", "login_ends_lead_s"}
    private, _record, _session_id = _scene(keys)
    _grant_operator_subscriptions(keys)
    assert not _offered(keys, private)
    assert not _granted(keys, private)
    assert _granted(keys, keys.org)
    assert _quotas_state(keys, private) is None  # no `admin_private` in the answer: the former one


@without_the_switch
def test_with_the_switch_off_the_session_route_explains_without_the_admins_organization(keys: Keys) -> None:
    """`GET /v1/sessions/{session}` reads the switch of the request's configuration (`sessions.routes`): a decision
    while the token files were subscriptions (before 2026-12-27) on one of the admin's organization is explained
    without its label while the route's switch is off."""
    private, session, _platform, _record = _pool_scene(keys)
    _on_file(keys, session, private)
    response = keys.bill.scene.writer.browser.get(f"/v1/sessions/{session}")
    assert response.status_code == 200, response.text
    chosen = response.json()["subscriptions"]["decision"]["chosen"]
    assert chosen.get("label") != "max-01", chosen


def test_right_after_a_start_the_routes_read_the_switch_of_their_configuration(keys: Keys) -> None:
    """Before anything bound the decision's settings (`agent_hub.scheduler.settings`, as after a restart) the routes
    answer by their own configuration: the model picker, the quotas and the explanation of a decision of
    `GET /v1/sessions/{session}`; the decision itself is made only once bound, and then with the same switch."""
    private, session, _platform, record = _pool_scene(keys)
    settings.bind(keys.hub.config)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    settings.unbind()
    assert settings.access() is None
    assert _offered(keys, private)
    assert _granted(keys, private)
    response = keys.bill.scene.writer.browser.get(f"/v1/sessions/{session}")
    assert response.status_code == 200, response.text
    assert response.json()["subscriptions"]["decision"]["source"] == SHARED
    # a former decision on a token file of the admin's organization: its label, by the request's switch
    former = _session(keys, keys.device, org_id=private)
    _task(keys, former, org_id=private)
    _on_file(keys, former, private)
    response = keys.bill.scene.writer.browser.get(f"/v1/sessions/{former}")
    assert response.status_code == 200, response.text
    assert response.json()["subscriptions"]["decision"]["chosen"]["label"] == "max-01"
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert access.decide_placed(connection, session, T0, trigger=access.START) is None  # unbound: no decision


# --- the operator's pool through the admin's organization (the decision, the routes) ---


def _pool_scene(keys: Keys) -> tuple[str, str, Any, str]:
    """The scene's organization (the writer an active admin of it) is granted the operator's subscriptions in the
    verified platform log, the private organization is not; the scene's device is a platform device of both and admits
    such orders; the reader, an operator, puts a further subscription into the pool. `(private organization, a session
    of it, the verified platform state, the subscription)`."""
    from agent_hub.orgs.logs import platform_state  # noqa: PLC0415

    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    _role(keys, keys.org, writer, "admin")
    device = keys.bill.platform(keys.device)
    private = _private_org(keys, device)
    _admits(keys, device)
    _grant_operator_subscriptions(keys, reader)
    record = _further(keys, reader, 10, orgs=[], pool=True)
    session = _session(keys, device, org_id=private)
    _task(keys, session, org_id=private)
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
    return private, session, platform, record


def _on_file(keys: Keys, session: str, org: str) -> None:
    """The decision of a session of `org` as the hub logged it before 2026-12-27, on the token file `max-01`."""
    keys.execute(
        "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, wait,"
        " reason, candidates, applied, decided_at) VALUES (%s, %s, 1, %s, %s, 'start', 'subscription', 'file',"
        " 'operator:max-01', NULL, NULL, '[]'::jsonb, true, %s)",
        new_id(),
        session,
        org,
        keys.device.id,
        T0,
    )


def test_the_operators_pool_of_the_admins_organization_serves_the_private_organization(keys: Keys, bound: None) -> None:
    private, session, platform, record = _pool_scene(keys)
    assert platform is not None
    assert platform.operator_subscribed(keys.org)
    assert not platform.operator_subscribed(private)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    writer = keys.bill.scene.writer.id
    assert _offered(keys, private)
    assert _granted(keys, private)
    # never another person's answer: the reader's quotas of the scene's organization are its own as before
    assert _granted(keys, keys.org, keys.bill.scene.reader)
    # not for a member who is no admin
    _role(keys, keys.org, writer, "member")
    assert _decide(keys, session, T0 + timedelta(seconds=1)) != Order("subscription", SHARED, record)
    assert not _offered(keys, private)
    assert not _granted(keys, private)
    _role(keys, keys.org, writer, "admin")
    settings.bind(replace(keys.hub.config, features=WITHOUT))
    assert _decide(keys, session, T0 + timedelta(seconds=2)) != Order("subscription", SHARED, record)


# --- the occasions, the default access kind and the explanation ---


def test_a_release_of_the_admins_organization_wakes_a_waiting_session_of_the_private_organization(
    keys: Keys, bound: None
) -> None:
    """`occasions.unserved` and `_waiting_for` (through `_asked` and `_with_private`): a reading or a new release of a
    record of the admin's organization looks at the session of the private organization that has no access; not for
    a member who is no admin, not on a device whose runner is older, and not with the switch off."""
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    _role(keys, keys.org, writer, "admin")
    private = _private_org(keys, keys.device)
    _admits(keys, keys.device)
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
    _admits(keys, keys.device, admits=False)
    assert woken() == (False, False)
    _admits(keys, keys.device)
    _role(keys, keys.org, writer, "member")
    assert woken() == (False, False)


def test_a_reading_of_the_operators_pool_wakes_a_waiting_session_of_the_private_organization(
    keys: Keys, bound: None
) -> None:
    """`occasions.unserved` for a record of the operator's pool: its reading looks at a session of the private
    organization that has no access while the verified platform log grants the operator's subscriptions to an
    organization its owner is an active admin of (`_asked`), though not to the private organization itself; not for a
    member who is no admin, and not with the switch off. The key of a former token file wakes nobody."""
    writer = keys.bill.scene.writer.id
    _role(keys, keys.org, writer, "admin")
    device = keys.bill.platform(keys.device)
    private = _private_org(keys, device)
    _admits(keys, device)
    # the writer takes subscriptions only, no fall back on the platform's access: without a grant the session waits
    _settings(keys, "subscription", operator_to_platform=False)
    session = _session(keys, device, org_id=private)
    _task(keys, session, org_id=private)
    waiting = _decide(keys, session, T0)
    assert waiting is not None
    assert waiting.kind is None  # nothing granted yet: no access
    reader = keys.bill.scene.reader.id
    _grant_operator_subscriptions(keys, reader)
    record = _further(keys, reader, 10, orgs=[], pool=True)
    config = keys.hub.config

    def woken(found_config: Any = config, key: str = record) -> bool:
        with keys.hub.pool.connection() as connection:
            return UUID(session) in occasions.unserved(connection, [key], found_config)

    from agent_hub.orgs.logs import platform_state  # noqa: PLC0415

    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, config.platform_root_key)
    assert platform is not None
    assert platform.operator_subscribed(keys.org)
    assert not platform.operator_subscribed(private)
    assert woken()
    assert not woken(key="operator:max-01")
    assert not woken(replace(config, features=WITHOUT))
    _role(keys, keys.org, writer, "member")
    assert not woken()


def test_the_default_access_kind_and_the_explanation_follow_the_rule(keys: Keys, bound: None) -> None:
    """`agents.defaults._pooled` of the private organization (its owner's tasks start on the organization's
    subscriptions when an admin's organization releases one) and `explain.shown` (the labels of the former token
    files of an admin's organization whose pool served the decision), each by the switch its caller passes."""
    private, _session_id, platform, _record = _pool_scene(keys)
    writer, root = UUID(keys.bill.scene.writer.id), keys.hub.config.platform_root_key
    with keys.hub.pool.connection() as connection:
        assert defaults._pooled(connection, UUID(private), writer, root, admin_on=True)
        assert explain.shown(connection, writer, UUID(private), platform, [], admin_on=True).files
        assert not defaults._pooled(connection, UUID(private), writer, root, admin_on=False)
        assert not explain.shown(connection, writer, UUID(private), platform, [], admin_on=False).files
    _role(keys, keys.org, str(writer), "member")
    with keys.hub.pool.connection() as connection:
        assert not defaults._pooled(connection, UUID(private), writer, root, admin_on=True)
        assert not explain.shown(connection, writer, UUID(private), platform, [], admin_on=True).files


# --- the hold by urgency (`access.figure_org`, `urgency.store.live_figures`) ---


def _private_wg(keys: Keys, private: str) -> str:
    """The default workgroup of the private organization (`_private_org` creates it), which its owner writes in."""
    [(wg,)] = keys.rows("SELECT default_wg::text FROM hub.org WHERE id = %s", private)
    keys.execute(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 0)",
        wg,
        keys.bill.scene.writer.id,
    )
    return str(wg)


def _obeying_on(keys: Keys, **columns: Any) -> str:
    """A main session of a new task on the scene's device, whose runner carries out the access orders and admits the
    orders of an admin's private organization."""
    session = _session(keys, keys.device, **columns)
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER, ADMIN_PRIVATE], keys.device.id
    )
    return session


@pytest.mark.parametrize("program", PROGRAMS)
def test_a_session_of_the_private_organization_is_held_and_released_by_the_figure_of_the_admins_organization(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch, program: str
) -> None:
    """Through the decision (`decide` -> `_subject` -> `urgency.store.record`): a session of the private organization
    on a subscription of the admin's organization is held and released by that organization's figure exactly as a
    session of that organization on the same subscription - the private organization has no figure of its own here,
    so it would never be held by it -, and its hold row carries the private organization: it counts there in
    `GET /v1/me/subscriptions/summary` (and goes with that organization's backup export, `ORG_ROWS`)."""
    kept_as_computed(keys, monkeypatch)
    writer = keys.bill.scene.writer.id
    _role(keys, keys.org, writer, "admin")
    private = _private_org(keys, keys.device)
    wg = _private_wg(keys, private)
    # the admin organization's only subscription: its figure is 5 %, below `normal` (6 %)
    record = _low(keys, program=program)
    ours = _obeying_on(keys)
    theirs = _obeying_on(keys, org_id=private, wg_id=wg)
    _task(keys, theirs, org_id=private, wg_id=wg)
    if program == OPENAI:
        _pin(keys, ours)
        _pin(keys, theirs)
    now = _now(keys)
    held = Order("subscription", SHARED, record, now + NEXT, False, rule.REASON)
    assert _placed(keys, ours) == held
    assert _placed(keys, theirs) == held
    rows = keys.rows(
        "SELECT session_id::text, org_id::text, variant FROM hub.urgency_hold WHERE released_at IS NULL"
        " ORDER BY session_id"
    )
    assert rows == sorted([(ours, keys.org, program), (theirs, private, program)])
    summary = keys.bill.scene.writer.browser.get("/v1/me/subscriptions/summary")
    assert summary.status_code == 200, summary.text
    counted = {item["org_id"]: item["held"] for item in summary.json()["urgency_holds"]["orgs"]}
    assert counted[private] == 1
    asked = {"part": "urgency_holds", "limit": "1"}
    page = keys.bill.scene.writer.browser.get("/v1/me/subscriptions/summary", params=asked).json()
    assert (page["entries"], page["total"]) == (summary.json()["urgency_holds"]["orgs"][:1], len(counted))
    # the summary with at most one of them names the same first one, their number and the cursor of the next page
    first = keys.bill.scene.writer.browser.get("/v1/me/subscriptions/summary", params={"holds": "1"}).json()
    listed = first["urgency_holds"]
    assert listed == {
        **summary.json()["urgency_holds"],
        "orgs": page["entries"],
        "orgs_total": page["total"],
        "next_before": page["next_before"],
    }
    behind = {"part": "urgency_holds", "before": listed["next_before"]}
    rest = keys.bill.scene.writer.browser.get("/v1/me/subscriptions/summary", params=behind).json()
    assert listed["orgs"] + rest["entries"] == summary.json()["urgency_holds"]["orgs"]
    # the figure of the admin's organization recovers: both holds end alike once the minimum hold has passed
    _used(keys, record, 10.0)
    released_at = _later(keys, rule.HOLD_MIN.total_seconds() / 60)
    _again(keys, ours)
    _again(keys, theirs)
    assert _holds(keys, ours) == _holds(keys, theirs) == [("normal", released_at, rule.FIGURE)]


def test_the_operators_pool_of_the_admins_organization_holds_by_that_organizations_figure(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A subscription of the operator's pool, granted to the admin's organization and nearly used up: its figure holds
    the private organization's session on it (the private organization is granted nothing, so it has no figure); the
    hold row carries the private organization."""
    kept_as_computed(keys, monkeypatch)
    private, session, _platform, record = _pool_scene(keys)
    _used(keys, record, 97)
    keys.execute(
        "UPDATE hub.device SET features = features || %s::text[] WHERE id = %s", [MODEL_ACCESS_ORDER], keys.device.id
    )
    order = _placed(keys, session)
    assert order is not None
    assert (order.source, order.key, order.reason) == (SHARED, record, rule.REASON)
    assert keys.rows("SELECT org_id::text FROM hub.urgency_hold WHERE session_id = %s", session) == [(private,)]


def _admin_org(keys: Keys, *, first: bool = False) -> str:
    """Another organization the writer is an active admin of, with write access to its default workgroup, in which the
    scene's device acts (a member, assigned to that workgroup). `first`: an ID that sorts before every ID `new_id`
    makes, so `Release.orgs()` (sorted) names it before the private organization."""
    org, wg, device, writer = new_id(), new_id(), keys.device.id, keys.bill.scene.writer.id
    if first:
        org = "00000000-0000-7000-8000-" + org[-12:]
    keys.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, %s, 0, 'h')",
        org,
        wg,
        writer,
        T0,
    )
    keys.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", wg, org)
    member = "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, %s, %s, 0)"
    keys.execute(member, org, device, "device", "device")
    keys.execute(member, org, writer, "user", "admin")
    keys.execute("INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", wg, device)
    keys.execute(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 0)", wg, writer
    )
    return org


def _released(keys: Keys, orgs: list[str], used: float) -> str:
    """A further subscription of the writer released for `orgs`, `used` percent of its five hours used (its figure
    `100 - used`)."""
    record = _further(keys, keys.bill.scene.writer.id, orgs=orgs)
    _used(keys, record, used)
    return record


def _figure(keys: Keys, org: str, variant: str = "general") -> float | None:
    """The figure of `org` in one variant as the job `urgency.sweep` computes it now (`kept_as_computed`)."""
    with keys.hub.pool.connection() as connection:
        found = rule.org_figures(connection, UUID(org), _now(keys), None)[variant]
    return None if found is None else found.free_percent


def _private_session(keys: Keys) -> tuple[str, str]:
    """The writer's private organization (the scene's device acts in it) and a main session of a new task in its
    workgroup on that device, whose runner admits the orders of an admin's private organization."""
    private = _private_org(keys, keys.device)
    wg = _private_wg(keys, private)
    session = _obeying_on(keys, org_id=private, wg_id=wg)
    _task(keys, session, org_id=private, wg_id=wg)
    return private, session


def test_a_record_released_for_the_private_organization_itself_holds_by_its_own_figure(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`figure_org`: a record whose use names the private organization itself as well as the admin's organization
    stays the private organization's, so the private organization's figure judges the session. Here the two figures
    lie on either side of the threshold of `normal` (6 %): the admin's organization has only the ordered record, 10 %
    free, while the private organization has two more records released for it alone, 1 % free each (4 % in all) - the
    session is held, which only the private organization's figure does. The admin's organization sorts first among the
    record's organizations, so taking the first of them would judge the session by 10 % and hold nothing."""
    kept_as_computed(keys, monkeypatch)
    admin_org = _admin_org(keys, first=True)
    private, session = _private_session(keys)
    record = _released(keys, [admin_org, private], 90.0)
    for _ in range(2):
        _released(keys, [private], 99.0)
    assert _figure(keys, admin_org) == pytest.approx(10.0)
    assert _figure(keys, private) == pytest.approx(4.0)
    with keys.hub.pool.connection() as connection:
        releases = shared.released_in(connection, [private, admin_org], None, kinds=shared.FIRST_PROGRAM)
    released = {release.id: release.orgs() for release in releases}
    assert released[UUID(record)] == [admin_org, private]  # both name it, the admin's organization first
    assert _placed(keys, session) == Order("subscription", SHARED, record, _now(keys) + NEXT, False, rule.REASON)
    assert keys.rows("SELECT org_id::text FROM hub.urgency_hold WHERE session_id = %s", session) == [(private,)]


def test_the_figure_of_the_ordered_record_is_found_among_several_releases(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`figure_org` walks the releases of the organizations the session is served for, newest change first, and
    passes those that are not the ordered record. The ordered record (10 % free) is released for one admin's
    organization, whose figure is low (two more records of 1 % free: 4 %); a newer record with less free quota (8 %)
    is released for another admin's organization only, whose figure is 8 %. The newer record is read first, so
    judging by the first release would take 8 % and hold nothing, and so would judging by the first of the admin's
    organizations, which is the other one; the session is held by 4 %, the figure of the organization that releases the
    ordered record."""
    kept_as_computed(keys, monkeypatch)
    # the other organization sorts first among the admin's organizations (`shared.admin_orgs`, by ID): judging by the
    # first of them instead of the one that releases the ordered record would take 8 % as well
    other = _admin_org(keys, first=True)
    ordering = _admin_org(keys)
    private, session = _private_session(keys)
    ordered = _released(keys, [ordering], 90.0)
    for _ in range(2):
        _released(keys, [ordering], 99.0)
    # a second later: the newer record's change is the newest (two IDs of one millisecond are in no fixed order)
    _later(keys, 1 / 60)
    newer = _released(keys, [other], 92.0)
    assert _figure(keys, ordering) == pytest.approx(4.0)
    assert _figure(keys, other) == pytest.approx(8.0)
    with keys.hub.pool.connection() as connection:
        first = shared.released_in(connection, [private, ordering, other], None, kinds=shared.FIRST_PROGRAM)[0]
    assert (str(first.id), first.orgs()) == (newer, [other])  # the newer record is read before the ordered one
    with keys.hub.pool.connection() as connection:
        assert shared.admin_orgs(connection, private, keys.bill.scene.writer.id, on=True)[0] == other
    assert _placed(keys, session) == Order("subscription", SHARED, ordered, _now(keys) + NEXT, False, rule.REASON)
    assert keys.rows("SELECT org_id::text FROM hub.urgency_hold WHERE session_id = %s", session) == [(private,)]


def test_a_release_withdrawn_between_the_walk_and_the_figure_leaves_the_sessions_own(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`figure_org` reads the releases after the walk in a statement of its own (read committed): when the owner
    withdraws the release and commits in between, no organization releases the ordered record any more, and the
    session is judged by its own organization's figure - here none, so it is not held. The admin's organization keeps
    a low figure without the withdrawn record (three more records released only for it, 1 % free each), so judging the
    session by that organization instead would hold it, as its figure with the ordered record (10 % free, 3.25 % in
    all) would without the withdrawal."""
    kept_as_computed(keys, monkeypatch)
    writer = keys.bill.scene.writer.id
    _role(keys, keys.org, writer, "admin")
    private = _private_org(keys, keys.device)
    wg = _private_wg(keys, private)
    record = _released(keys, [keys.org], 90.0)
    for _ in range(3):
        _released(keys, [keys.org], 99.0)
    assert _figure(keys, keys.org) == pytest.approx(3.25)  # with the ordered record it would hold the session as well
    assert _figure(keys, private) is None
    raced = _obeying_on(keys, org_id=private, wg_id=wg)
    _task(keys, raced, org_id=private, wg_id=wg)
    walked = access._walked

    def withdrawn_after_the_walk(*args: Any, **kwargs: Any) -> Any:
        found = walked(*args, **kwargs)
        # the owner's client withdraws the release for the admin's organization now (it names another one), in a
        # transaction of its own that commits at once
        keys.execute(
            "UPDATE hub.subscription_use SET orgs = %s WHERE credential_id = %s", json.dumps([new_id()]), record
        )
        return found

    monkeypatch.setattr(access, "_walked", withdrawn_after_the_walk)
    assert _placed(keys, raced) == Order("subscription", SHARED, record)
    assert keys.rows("SELECT count(*) FROM hub.urgency_hold WHERE session_id = %s", raced) == [(0,)]
    assert _figure(keys, keys.org) == pytest.approx(1.0)  # the admin's organization would still hold it


def test_a_record_of_the_second_program_withdrawn_after_the_walk_leaves_the_sessions_own(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same for a subscription of the second program, which only the organization that holds it orders: when none
    the session is served for holds the ordered record any more, the session is judged by its own organization's
    figure - here none -, although the admin's organization keeps a low one of that program."""
    kept_as_computed(keys, monkeypatch)
    _role(keys, keys.org, keys.bill.scene.writer.id, "admin")
    _private, session = _private_session(keys)
    _pin(keys, session)
    record = _low(keys, 90.0, OPENAI)
    org_further(keys, keys.bill.scene.admin, 99.0, SECOND)
    keys.execute("UPDATE hub.device SET features = array_append(features, %s)", PROGRAM_RECORDS)
    assert _figure(keys, keys.org, OPENAI) == pytest.approx(5.5)
    walked = access._walked

    def withdrawn_after_the_walk(*args: Any, **kwargs: Any) -> Any:
        found = walked(*args, **kwargs)
        keys.execute("UPDATE hub.credential SET owner_id = %s WHERE id = %s", new_id(), record)
        return found

    monkeypatch.setattr(access, "_walked", withdrawn_after_the_walk)
    assert _placed(keys, session) == Order("subscription", SHARED, record)
    assert keys.rows("SELECT count(*) FROM hub.urgency_hold WHERE session_id = %s", session) == [(0,)]
    assert _figure(keys, keys.org, OPENAI) == pytest.approx(1.0)  # the admin's organization would still hold it


# --- the jobs read the switch of their configuration ---


def _job(keys: Keys, features: Switches | None = None, **settings_: Any) -> Any:
    """The context of a job with the test hub's real configuration (`features` replaced, and further settings)."""
    config = keys.hub.config if features is None else replace(keys.hub.config, features=features)
    config = dataclasses.replace(config, **settings_)
    return SimpleNamespace(config=config, pool=keys.hub.pool, clock=keys.hub.clock)


@pytest.mark.parametrize("program", PROGRAMS)
def test_the_urgency_job_keeps_the_figures_of_the_admins_organization_only_while_the_switch_is_on(
    keys: Keys, bound: None, program: str
) -> None:
    """`urgency.jobs.figures` from the job's configuration: on, a live session of the private organization on a
    subscription of the admin's organization makes the pass keep that organization's figure as well, and the private
    organization's own figure counts that subscription; off, neither."""
    writer = keys.bill.scene.writer.id
    _role(keys, keys.org, writer, "admin")
    private = _private_org(keys, keys.device)
    record = _low(keys, program=program)
    session = _obeying_on(keys, org_id=private)
    _task(keys, session, org_id=private)
    if program == OPENAI:
        _pin(keys, session)
    assert _placed(keys, session) is not None  # on the admin organization's subscription (no figure is kept yet)
    assert keys.rows("SELECT source, key FROM hub.session_access WHERE session_id = %s", session) == [(SHARED, record)]

    def kept() -> dict[str, Any]:
        rows = keys.rows("SELECT org_id::text, free_percent FROM hub.urgency_figure WHERE variant = %s", program)
        return {str(org): free for org, free in rows}

    assert urgency_jobs.figures(_job(keys, WITHOUT)) == 1
    assert kept() == {private: None}
    keys.hub.clock.advance(60)
    assert urgency_jobs.figures(_job(keys)) == 2
    found = kept()
    assert set(found) == {private, keys.org}
    assert found[private] is not None  # the private organization's figure counts the admin organization's record
    assert float(found[private]) == pytest.approx(float(found[keys.org]))


def test_the_volume_bound_keeps_the_second_programs_subscriptions_of_the_admins_organization_out(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`summary.org_rows` with `admin` (ADR-1907 section 7a): the private organization's figure counts the second
    program's subscriptions of the organizations it is served for beside its own; above the bound its own alone."""
    _role(keys, keys.org, keys.bill.scene.writer.id, "admin")
    private = _private_org(keys, keys.device)
    _admits(keys, keys.device)
    theirs = _low(keys, program=OPENAI)
    own = _program_record(keys, private)

    def counted() -> set[str]:
        with keys.hub.pool.connection() as connection:
            return {row.key for row in summary.org_rows(connection, UUID(private), _now(keys), None, admin=True)}

    assert counted() == {theirs, own}
    # the read itself holds the bound (`released_in` with `private`), also when the count before it passed
    monkeypatch.setattr(shared, "withheld", lambda *_args, **_names: set())
    monkeypatch.setattr(shared, "ADMIN_PRIVATE_LIMIT", 1)
    assert counted() == {own}


def test_the_health_state_of_a_private_organization_counts_nothing_of_an_admin_organization(
    keys: Keys, states: StateStore
) -> None:
    """`health.jobs.refresh_subscription_state` for a configured private organization counts only the records the
    private organization owns itself (#2282): a member's record released to the admin's organization that waits for its
    owner leaves it ok, with the switch `admin_private_accesses` on as off - the health state is no view of ADR-1907."""
    private, _record, _session_id = _scene(keys)
    writer = keys.bill.scene.writer.id
    waiting = _further(keys, writer, 20)
    keys.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
        " VALUES (%s, %s, 'token_expired', 'human_check', %s, %s, %s)",
        waiting,
        writer,
        T0,
        LATER,
        keys.device.id,
    )
    now = keys.hub.clock()
    assert health_jobs.refresh_subscription_state(_job(keys, health_subscription_org=private)) is True
    assert states.served(private, now).state.status == "ok"
    assert health_jobs.refresh_subscription_state(_job(keys, WITHOUT, health_subscription_org=private)) is True
    assert states.served(private, now).state.status == "ok"


# --- a new task of the private organization (`POST /v1/tasks`: `tasks.service` -> `pinning.Creator.admin_on`) ---


def _scene_as_private(keys: Keys) -> str:
    """The scene's organization becomes the writer's private organization P (private, the writer its only active user
    member), with a live DFX key; a further organization X, which the writer is an active admin of, releases a
    subscription of the reader (a member of X), and the scene's device acts in X with an assigned workgroup and admits
    such orders. The writer holds no own record, so a new task of P starts on DFX access unless P's subscriptions serve
    it. X."""
    writer, reader, device = keys.bill.scene.writer.id, keys.bill.scene.reader.id, keys.device.id
    keys.execute("UPDATE hub.org SET private = true WHERE id = %s", keys.org)
    keys.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND kind = 'user'"
        " AND principal_id <> %s AND removed_seq IS NULL",
        keys.org,
        writer,
    )
    org, wg = new_id(), new_id()
    keys.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, %s, 0, 'h')",
        org,
        wg,
        writer,
        T0,
    )
    keys.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", wg, org)
    joined = "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, %s, %s, 0)"
    keys.execute(joined, org, device, "device", "device")
    keys.execute(joined, org, writer, "user", "admin")
    keys.execute(joined, org, reader, "user", "member")
    keys.execute("INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", wg, device)
    access = "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 0)"
    keys.execute(access, wg, writer)
    keys.execute(access, wg, reader)
    _admits(keys, keys.device)
    _further(keys, reader, 20, orgs=[org])
    keys.execute(
        "INSERT INTO hub.dfx_key (request_id, org_id, device_id, requested_at) VALUES (%s, %s, %s, %s)",
        str(UUID(int=9)),
        keys.org,
        device,
        T0,
    )
    return org


def _new_task_kind(keys: Keys) -> tuple[str, str]:
    """`(provider_family, access_kind)` of a new task the writer creates in the private organization's workgroup
    without naming a combination: its creator's current access (`agents.defaults.within`)."""
    response = keys.bill.meter.desk.create(keys.bill.scene.writer)
    assert response.status_code == 200, response.text
    combination = response.json()["task"]["combination"]
    return combination["provider_family"], combination["access_kind"]


def test_a_new_task_of_the_private_organization_starts_on_the_admins_subscriptions(keys: Keys) -> None:
    """The switch reaches the default of a new task from the request's configuration (`tasks.service` ->
    `pinning.Creator.admin_on` -> `defaults.within`): with the admin organization's subscription serving P, the task
    starts on `subscription`, not on P's DFX key."""
    _scene_as_private(keys)
    assert _new_task_kind(keys) == (combinations.CLAUDE, combinations.SUBSCRIPTION)


@without_the_switch
def test_with_the_switch_off_a_new_task_of_the_private_organization_starts_as_before(keys: Keys) -> None:
    """The same scene with the switch off: the former default, DFX access over P's key."""
    _scene_as_private(keys)
    assert _new_task_kind(keys) == (combinations.OPENROUTER, combinations.PLATFORM)


def test_a_subagent_of_the_private_organization_is_registered_on_the_admins_subscription(
    keys: Keys, bound: None
) -> None:
    """`POST /v1/device/operations` with a `subagent.request` of a session of the private organization is accepted, and
    its child is placed on the subscription the admin's organization releases. The registration runs in pipeline mode,
    where PostgreSQL refuses a statement of two commands: every statement of the volume bound is one (`PINNED`)."""
    _scene_as_private(keys)
    ops = keys.bill.meter.ops
    _task_id, parent = ops.session(keys.device)
    body = ops.request(parent, "subagent.request")
    response = ops.register(body)
    assert response.status_code == 200, response.text
    assert ops.state(str(body["operation_id"])) == "accepted"
    decided = "SELECT source FROM hub.access_decision WHERE org_id = %s AND trigger = %s"
    assert keys.rows(decided, keys.org, access.CHILD) == [(SHARED,)]


def test_the_settings_of_the_count_hold_in_a_pipeline_and_end_with_it(keys: Keys) -> None:
    """`shared.pinned` runs its statement without JIT and sequential scans inside a pipeline as outside of one; after
    it the caller's transaction may scan again, JIT stays off until the transaction ends."""
    settings_now = "SELECT current_setting('jit'), current_setting('enable_seqscan')"
    with keys.hub.pool.connection() as connection:
        for piped in (False, True):
            with connection.transaction(), connection.pipeline() if piped else contextlib.nullcontext():
                assert shared.pinned(connection, settings_now, {}) == [("off", "off")]
                assert connection.execute(settings_now).fetchone() == ("off", "on")


# --- the organization's subscription of the second program (ADR-1882 as amended on 2026-12-21, ADR-1907) ---

PROGRAM_KIND = "openai_subscription"
"""The second program's subscription kind, which an organization holds one primary record of."""


def _program_record(keys: Keys, org: str, owner_kind: str = "org") -> str:
    """The organization's (or, with `owner_kind` `user`, a person's) primary record of the second program's
    subscription (the migration `20261221215857_org_program_subscription` admits the organization's); an organization's
    is signed by an admin of it, as the decision asks its verdict."""
    if owner_kind == "org":
        return org_credential(keys, org, PROGRAM_KIND, primary=True)
    record = new_id()
    keys.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " owner_kind, created_at, is_primary) VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, %s, true)",
        record, org, PROGRAM_KIND, b"ct", bytes(64), T0, owner_kind, T0,
    )  # fmt: skip
    seen(keys.hub)
    return record


def _holds_key(keys: Keys, org: str, device: Actor, held: bool = True) -> None:
    """`device` holds (or no longer holds) the current epoch of the organization's credential key
    (`eligibility.ORG_KEY_HOLDER`: a wrap of it, the device assigned to a workgroup of the organization)."""
    if not held:
        keys.execute("DELETE FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s", org)
        return
    keys.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
        " ON CONFLICT DO NOTHING",
        org,
        T0,
    )
    keys.execute(
        "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
        " VALUES ('cred', %s, 1, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        org, device.id, b"\x00" * 80, keys.bill.scene.admin.id, b"\x00" * 64, T0,
    )  # fmt: skip


def _program_scene(keys: Keys) -> tuple[str, str, str]:
    """`_scene` with the private organization's session pinned to the second program's subscription; the scene's
    organization X - which the writer is an active admin of - holds the program's subscription, and the executor of the
    session's device holds X's credential key (the one rule of the release, `access.released_owners`). `(private
    organization, X's record, the private organization's session)`."""
    private, _claude, session = _scene(keys)
    _pin(keys, session)
    record = _program_record(keys, keys.org)
    _holds_key(keys, keys.org, keys.device)
    return private, record, session


def _obeying(keys: Keys) -> None:
    """The runner of the scene's device carries the hub's access orders out (`MODEL_ACCESS_ORDER`), besides its other
    features (`model.admin_private`)."""
    keys.execute(
        "UPDATE hub.device SET features = features || %s::text[] WHERE id = %s", [MODEL_ACCESS_ORDER], keys.device.id
    )


def _pinned_session(keys: Keys, **columns: Any) -> str:
    """A further session of the scene's device pinned to the second program's subscription."""
    session = _session(keys, keys.device, **columns)
    if "org_id" in columns:
        _task(keys, session, org_id=columns["org_id"])
    _pin(keys, session)
    return session


def test_a_session_of_the_private_organization_runs_on_the_admins_organizations_subscription_of_the_second_program(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every subscription of X serves the admin's private organization (ADR-1907, "The organization's own subscription
    of the second program"): a session of the admin's private organization pinned to the second program's
    subscription is ordered X's record (`shared` with its ID), as a session of X is; the decision stays the private
    organization's. The private organization's own record of the family stands in one ranking with X's: the higher
    selection figure serves, whoever holds the record. The hold by urgency judges such a session by the figure of the
    organization that holds the record, so `figure_org` reads no release of the first program for it."""
    private, record, session = _program_scene(keys)
    asked: list[object] = []
    released = shared.released_in  # the function `access` imported from the one rule

    def counted(*args: Any, **named: Any) -> Any:
        asked.append(args[1])
        return released(*args, **named)

    monkeypatch.setattr(access, "released_in", counted)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    assert asked == []
    [row] = keys.rows("SELECT org_id::text FROM hub.access_decision WHERE session_id = %s", session)
    assert row == (private,)
    # the same record serves a session of X
    theirs = _pinned_session(keys)
    assert _decide(keys, theirs, T0) == Order("subscription", SHARED, record)
    # the private organization's own record has more left; the record of X serves once that one is used up
    own = _program_record(keys, private)
    _holds_key(keys, private, keys.device)
    for found, used in ((own, 10), (record, 50)):
        programs.SECOND.read(keys, found, programs.windows(used, 0, T0))
    assert _decide(keys, session, T0 + timedelta(seconds=1)) == Order("subscription", SHARED, own)
    _limit(keys, own, "exhausted", session, until=LATER)
    assert _decide(keys, session, T0 + timedelta(seconds=2)) == Order("subscription", SHARED, record)


def test_the_admins_organizations_subscription_of_the_second_program_keeps_its_limits(keys: Keys, bound: None) -> None:
    """The same limits as for a session of X, under the record's ID: used up by a limit a session of X reported, the
    private organization's session waits for its release on that record; while the session's device holds no key of X
    (KONZEPT E-95) the record is not usable for it, as for a session of X."""
    _private, record, session = _program_scene(keys)
    _limit(keys, record, "exhausted", _pinned_session(keys), until=LATER)
    order = _decide(keys, session, T0)
    assert order is not None
    assert order.key == record
    assert order.wait_until is not None
    assert order.wait_until >= LATER
    keys.execute("UPDATE hub.access_limit SET ended_at = %s, ended_by = 'reading' WHERE access_key = %s", T0, record)
    assert _decide(keys, session, T0 + timedelta(seconds=1)) == Order("subscription", SHARED, record)
    _holds_key(keys, keys.org, keys.device, held=False)
    theirs = _pinned_session(keys)
    for decided in (session, theirs):
        # not eligible on this device, and no time to wait for: no access, as for a pinned session of the first program
        assert _decide(keys, decided, T0 + timedelta(seconds=2)) == programs.SECOND.nothing()


def test_nobody_else_gains_the_admins_organizations_subscription_of_the_second_program(keys: Keys, bound: None) -> None:
    """A member who is no admin, another person's private organization, a lost admin role, a device whose runner does
    not admit such an order and the switch off: the record of X serves none of them."""
    private, record, session = _program_scene(keys)
    reader = keys.bill.scene.reader.id
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    _role(keys, keys.org, keys.bill.scene.writer.id, "member")
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=1)), record)
    _role(keys, keys.org, keys.bill.scene.writer.id, "admin")
    other = _pinned_session(keys, org_id=private, owner_id=reader)
    assert not _served(_decide(keys, other, T0 + timedelta(seconds=2)), record)
    _admits(keys, keys.device, admits=False)
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=3)), record)
    _admits(keys, keys.device)
    settings.bind(replace(keys.hub.config, features=WITHOUT))
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=4)), record)
    settings.bind(keys.hub.config)
    assert _served(_decide(keys, session, T0 + timedelta(seconds=5)), record)
    _leaves(keys, keys.org, keys.bill.scene.writer.id)
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=6)), record)


def test_with_the_switch_off_the_second_programs_decision_reads_nothing_more(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switched-off path reads no record of another organization: none is served (`admin_served` makes no
    statement), so `access._program_reads` asks for the records of none, which makes no statement either."""
    _private, record, session = _program_scene(keys)
    asked: list[tuple[UUID, ...]] = []
    records = shared.admin_records

    def spy(connection: Any, private: Any, admin: Any, kind: str) -> Any:
        asked.append(tuple(admin))
        return records(connection, private, admin, kind)

    monkeypatch.setattr(shared, "admin_records", spy)
    monkeypatch.setattr(shared, "ADMIN_RECORDS", "SELECT 1 / 0")  # no record of an organization served for is read
    settings.bind(replace(keys.hub.config, features=WITHOUT))
    assert not _served(_decide(keys, session, T0), record)
    assert asked == [()]


def test_a_session_on_the_admins_organizations_record_leaves_it_while_its_provider_refuses_it(
    keys: Keys, bound: None
) -> None:
    """X's record as a subscription of the organization of either program: refused by its provider it serves no session,
    so a session of the private organization on it looks again at the time of the next try and does not fail."""
    _private, record, session = _program_scene(keys)
    _obeying(keys)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    _limit(keys, record, "blocked", session)
    _decide(keys, session, T0 + timedelta(seconds=1), trigger=access.REFUSAL, again=True)
    assert _current(keys, session)[1:4] == (None, None, None)
    assert _current(keys, session)[4] is not None
    # with a free own record of the family it moves there, as a session of X would
    _program_record(keys, keys.bill.scene.writer.id, owner_kind="user")
    _decide(keys, session, T0 + timedelta(seconds=2), trigger=access.REFUSAL, again=True)
    assert _current(keys, session)[1:3] == ("subscription", "own")


def _read_logs(keys: Keys, session: str) -> None:
    """The session's task has read production logs: an answered log query (`hub.log_query`, `access.LOGS_READ`)."""
    keys.execute(
        "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id,"
        " logql, range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)"
        " SELECT %s, 1, s.org_id, s.wg_id, s.task_id, s.id, s.owner_id, s.device_id, '{app=\"api\"}', %s, %s, 10,"
        " 'backward', 'ok', 0, %s, %s FROM hub.session s WHERE s.id = %s",
        new_id(), T0, LATER, T0, T0, session,
    )  # fmt: skip


def test_after_a_read_of_production_logs_the_admins_organizations_record_still_serves_the_second_program(
    keys: Keys, bound: None
) -> None:
    """Production logs bar no step of the second program's family (ADR-775 section 3, `access._logs_bar`), so a session
    of the private organization whose task has read them is ordered X's record exactly as a session of X whose task has
    read them. With the switch off X's
    free record does not serve a session of the private organization whose task has read them; the same session gets
    it once the switch is on again."""
    private, record, session = _program_scene(keys)
    theirs = _pinned_session(keys)
    _read_logs(keys, session)
    _read_logs(keys, theirs)
    _obeying(keys)
    assert _decide(keys, theirs, T0) == Order("subscription", SHARED, record)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    # the switch off, X's record still free: a fresh session of the private organization after a read does not get it
    other = _pinned_session(keys, org_id=private)
    _read_logs(keys, other)
    settings.bind(replace(keys.hub.config, features=WITHOUT))
    assert not _served(_decide(keys, other, T0 + timedelta(seconds=1)), record)
    # the positive control: the same session gets X's free record once the switch is on again
    settings.bind(keys.hub.config)
    assert _decide(keys, other, T0 + timedelta(seconds=2)) == Order("subscription", SHARED, record)


def test_leaving_the_admins_organizations_record_names_its_release(keys: Keys, bound: None) -> None:
    """`Reader.former` judges the record the order names among every record the decision read: leaving X's
    used-up record for the owner's own record names `exhausted` with its release, not `removed` - also while the
    private organization's own record, used up as well, is the first step the decision read."""
    private, record, session = _program_scene(keys)
    own = _program_record(keys, private)
    _holds_key(keys, private, keys.device)
    _limit(keys, own, "exhausted", session, until=LATER + timedelta(hours=1))
    _obeying(keys)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    _program_record(keys, keys.bill.scene.writer.id, owner_kind="user")
    until = LATER.replace(microsecond=0)
    _limit(keys, record, "exhausted", session, until=until)
    assert _decide(keys, session, T0 + timedelta(seconds=1), trigger=access.REFUSAL, again=True) == Order(
        "subscription", "own"
    )
    [(cause,)] = keys.rows("SELECT cause FROM hub.session_access WHERE session_id = %s", session)
    assert cause["former"] == {"access": "operator", "why": "exhausted", "until": format_time(until)}


def _program_offered(keys: Keys, org: str) -> bool:
    """`GET /v1/orgs/{org}/models` of the writer offers the second program's models on a subscription."""
    response = stored_models(keys.hub, keys.bill.scene.writer, org)
    assert response.status_code == 200, response.text
    return any(
        entry["kind"] in ("subscription", "operator") and entry["available"]
        for model in response.json()["models"]
        if model.get("provider_family") == "openai"
        for entry in model["access"]
    )


def test_the_model_picker_of_the_private_organization_offers_the_admins_organizations_subscription(
    keys: Keys, bound: None
) -> None:
    """`choice._family_pool`: the private organization's picker offers the second program's subscription while an
    organization it is served for - by the reading of the views, with their device condition - holds its record; not
    for a member who is no admin, not once no device of the private organization serves X."""
    private, _claude, _session_id = _scene(keys)
    assert not _program_offered(keys, private)
    _program_record(keys, keys.org)
    assert _program_offered(keys, private)
    _role(keys, keys.org, keys.bill.scene.writer.id, "member")
    assert not _program_offered(keys, private)
    _role(keys, keys.org, keys.bill.scene.writer.id, "admin")
    keys.execute(UNASSIGN.format(seq="assigned_seq + 1"), keys.device.id, private)
    assert not _program_offered(keys, private)


@without_the_switch
def test_with_the_switch_off_the_model_picker_offers_nothing_of_the_admins_organization(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch off: the picker reads exactly the former statements - no record of an organization served for."""
    private, _claude, _session_id = _scene(keys)
    _program_record(keys, keys.org)
    monkeypatch.setattr(shared, "ADMIN_RECORDS", "SELECT 1 / 0")
    assert not _program_offered(keys, private)


def test_the_review_2_reviewer_of_the_private_organization_takes_the_admins_organizations_subscription(
    keys: Keys,
) -> None:
    """`review_child._access`: the reviewer of a task of the private organization runs on the second program's
    subscription while an organization it is served for holds its record (the reading of the views); with the switch
    off, or for a member who is no admin, it gets none (no own record either: `credential`)."""
    private, _claude, _session_id = _scene(keys)
    _runs_the_program(keys)
    writer = UUID(keys.bill.scene.writer.id)
    _program_record(keys, keys.org)
    held = combinations.find(combinations.CODEX, combinations.OPENAI, combinations.SUBSCRIPTION)

    def reviewer(admin_on: bool) -> Any:
        with keys.hub.pool.connection() as connection:
            return review_child._access(
                connection,
                combinations.CODEX,
                task=UUID(int=1),
                owner=writer,
                org=UUID(private),
                model="m",
                now=T0,
                admin_on=admin_on,
            )

    assert reviewer(admin_on=True) == (held, None)
    assert reviewer(admin_on=False) == (None, review2_fallback.CREDENTIAL)
    _role(keys, keys.org, str(writer), "member")
    assert reviewer(admin_on=True) == (None, review2_fallback.CREDENTIAL)


def _runs_the_program(keys: Keys, device: Actor | None = None) -> None:
    """The device (without one the scene's) announced the second program's runtime: a reviewer needs a device of the
    organization that runs it, whatever subscription is free (`opening.of_org`)."""
    keys.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s AND NOT (%s = ANY(features))",
        AGENT_CODEX,
        (device or keys.device).id,
        AGENT_CODEX,
    )


def _reviewer_decision(keys: Keys, private: str, session: str, switches: Switches) -> Any:
    """`review_child.decide` of a Review 2 `subagent.request` for the preferred model (`ASTRA`) of the private
    organization's task of `session`, whose device runs the program, with the switches `switches`, at `T0`: the
    reviewer's combination, or the fallback to the base model with its reason."""
    _runs_the_program(keys)
    [(task,)] = keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)
    with keys.hub.pool.connection() as connection:
        return review_child.decide(
            connection,
            task_id=UUID(task),
            owner=UUID(keys.bill.scene.writer.id),
            held=None,
            profile=review_child.PROFILE,
            model=ASTRA,
            features=switches,
            org=UUID(private),
            now=T0,
        )


ON = Switches("local", frozenset(FEATURES))
"""The test hub's switches with `admin_private_accesses` on."""


def test_the_reviewer_takes_an_admins_organizations_record_after_the_private_organizations_used_up_one(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reviewer's walk follows the access walk (`access.walk`): with the private organization's own
    record of the second program used up, the record of an organization it is served for serves the reviewer, an
    earlier used-up one skipped, and the preferred model is kept; no personal
    record or API key is involved. Only when every record is used up does it fall back to the base model (`quota`)."""
    _accepted(monkeypatch, accepted=True)
    private, _claude, session = _scene(keys)
    own = _program_record(keys, private)
    record = _program_record(keys, keys.org)
    _early, early_record = _second_admin_org(keys, first=True)  # sorts before the scene's organization
    held = combinations.find(combinations.CODEX, combinations.OPENAI, combinations.SUBSCRIPTION)
    assert _reviewer_decision(keys, private, session, ON) == held  # the private organization's own record is free
    _limit(keys, own, "exhausted", session, until=LATER)
    _limit(keys, early_record, "exhausted", session, until=LATER)
    assert _reviewer_decision(keys, private, session, ON) == held  # the scene's organization's record serves
    _limit(keys, record, "exhausted", session, until=LATER)
    found = _reviewer_decision(keys, private, session, ON)
    assert isinstance(found, review2_fallback.Fallback), found
    assert (found.reason, found.preferred) == (review2_fallback.QUOTA, ASTRA)


def test_the_reviewer_goes_only_to_a_device_that_admits_the_admins_organization(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two devices act in both organizations, run the program and hold the key of the scene's organization, whose record
    alone serves the private organization's reviewer. One of them did not announce `model.admin_private`: its access
    decision would refuse the record, so the reviewer goes to the other one only."""
    _accepted(monkeypatch, accepted=True)
    private, _claude, session = _scene(keys)
    _program_record(keys, keys.org)
    other = keys.issuer
    for org in (private, keys.org):
        _joins(keys, org, other)
        keys.execute(
            "INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) SELECT w.id, %s, 0 FROM hub.wg w"
            " WHERE w.org_id = %s AND w.is_default ON CONFLICT DO NOTHING",
            other.id,
            org,
        )
    for device in (keys.device, other):
        _holds_key(keys, keys.org, device)
    _runs_the_program(keys, other)
    _admits(keys, other, admits=False)
    assert _reviewer_decision(keys, private, session, ON).devices == {keys.device.id}
    _admits(keys, other)
    assert _reviewer_decision(keys, private, session, ON).devices == {keys.device.id, other.id}


def test_with_the_switch_off_the_reviewer_falls_back_as_before(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The switch off: with the private organization's own record used up, the reviewer reads no record of an
    organization it is served for (`shared.ADMIN_RECORDS` would fail) and falls back to the base model (`quota`), as
    develop's reviewer does - although the scene's organization's record is free."""
    _accepted(monkeypatch, accepted=True)
    private, _claude, session = _scene(keys)
    own = _program_record(keys, private)
    _program_record(keys, keys.org)
    _limit(keys, own, "exhausted", session, until=LATER)
    monkeypatch.setattr(shared, "ADMIN_RECORDS", "SELECT 1 / 0")
    found = _reviewer_decision(keys, private, session, WITHOUT)
    assert isinstance(found, review2_fallback.Fallback), found
    assert found.reason == review2_fallback.QUOTA


def _reviewer_admin_orgs(keys: Keys, private: str) -> list[str]:
    """The organizations the reviewer's access reads for the private organization (`shared.admin_orgs` without a
    device, the reading of the views)."""
    with keys.hub.pool.connection() as connection:
        return shared.admin_orgs(connection, private, keys.bill.scene.writer.id, on=True)


def test_the_reviewer_passes_over_an_admins_organization_without_a_record(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An organization the private organization is served for may hold no record of the second program: the reviewer
    passes over it (`if served in held`) to the next one in the walk's order. Here the earlier one - by ID - holds none
    and the scene's organization a free record: the preferred model is kept, on that record."""
    _accepted(monkeypatch, accepted=True)
    private, _claude, session = _scene(keys)
    empty = _admin_org(keys, first=True)  # eligible, sorts first, holds no record of the family
    _program_record(keys, keys.org)
    assert _reviewer_admin_orgs(keys, private) == sorted([empty, keys.org])
    held = combinations.find(combinations.CODEX, combinations.OPENAI, combinations.SUBSCRIPTION)
    assert _reviewer_decision(keys, private, session, ON) == held


def test_without_an_admins_organization_holding_a_record_the_reviewer_falls_back_as_before(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Organizations the private organization is served for, none of them holding a record of the second program, and
    no record of the private organization or the owner: the reviewer falls back to the base model with `credential`,
    exactly as develop's reviewer does without any record."""
    _accepted(monkeypatch, accepted=True)
    private, _claude, session = _scene(keys)
    empty = _admin_org(keys, first=True)
    assert _reviewer_admin_orgs(keys, private) == sorted([empty, keys.org])
    found = _reviewer_decision(keys, private, session, ON)
    assert isinstance(found, review2_fallback.Fallback), found
    assert (found.reason, found.preferred) == (review2_fallback.CREDENTIAL, ASTRA)


# --- the second program's reads in a pass of `decide_again`, and the lazy steps (ADR-1191 section 4) ---


class _Counting:
    """A connection that counts the SQL statements run through it (`execute`) into `sink`, everything else passed on."""

    def __init__(self, connection: Any, sink: list[int]) -> None:
        self._connection = connection
        self._sink = sink

    def execute(self, *args: Any, **names: Any) -> Any:
        self._sink[-1] += 1
        return self._connection.execute(*args, **names)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


class _Reads:
    """What the decisions of a test read of the second program's admin records: `records` the SQL statements of each
    call of `shared.admin_records` (three - the settings of `shared.PINNED`, `ADMIN_RECORDS` with the volume bound, the
    scans allowed again); `holders` the organizations each `released_owners` call asked for (the one rule of the
    release) and `release_statements` the SQL statements each call ran (`eligibility.eligible_owners`: two,
    `_ELIGIBLE_OWNERS` and `_ORG_OWNERS`, none without an owner)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.records: list[int] = []
        self.holders: list[list[str]] = []
        self.release_statements: list[int] = []
        records, holders = shared.admin_records, access.released_owners

        def counted_records(connection: Any, private: Any, admin: Any, kind: str) -> Any:
            self.records.append(0)
            return records(cast(Any, _Counting(connection, self.records)), private, admin, kind)

        def counted_holders(connection: Any, device: Any, owners: Any) -> Any:
            self.holders.append(sorted(str(owner) for owner in owners))
            self.release_statements.append(0)
            return holders(cast(Any, _Counting(connection, self.release_statements)), device, owners)

        monkeypatch.setattr(shared, "admin_records", counted_records)
        monkeypatch.setattr(access, "released_owners", counted_holders)


def _pass(keys: Keys, sessions: list[str], at: Any = T0) -> None:
    """One pass of `access.decide_again` over `sessions` (its kept reads, `Pass.shared`)."""
    with keys.hub.pool.connection() as connection, connection.transaction():
        access.decide_again(
            connection, [UUID(found) for found in sessions], at, trigger=access.TIMER, effects=Effects()
        )


def _second_admin_org(keys: Keys, *, first: bool = False) -> tuple[str, str]:
    """A further organization the writer is an active admin of (`_admin_org`), holding the second program's record
    whose key the session's device holds. `(organization, record)`."""
    org = _admin_org(keys, first=first)
    record = _program_record(keys, org)
    _holds_key(keys, org, keys.device)
    return org, record


def test_a_pass_reads_the_admin_records_and_their_release_once_for_every_private_session(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two sessions of the private organization on the same device in one pass of `decide_again`: the records of the
    organizations they are served for and their release are read once for the pass (`Pass.shared`), and each session is
    ordered the first record of the one ranking - no reading and no placement among them: the lower ID."""
    private, record, first = _program_scene(keys)
    other, other_record = _second_admin_org(keys)
    second = _pinned_session(keys, org_id=private)
    reads = _Reads(monkeypatch)
    _pass(keys, [first, second])
    for session in (first, second):
        assert _current(keys, session)[1:4] == ("subscription", SHARED, min(record, other_record))
    assert reads.records == [3]  # `shared.admin_records`: `PINNED`, `ADMIN_RECORDS`, the scans again
    assert reads.holders == [sorted([keys.org, other])]  # one `released_owners` call for both organizations
    assert reads.release_statements == [2]  # that call: two SQL statements (`_ELIGIBLE_OWNERS`, `_ORG_OWNERS`)


def test_a_pass_reads_the_records_of_each_set_of_organizations_once(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session of X and two of the private organization in one pass: X's session reads X's records, the private
    organization's those of every organization they are served for, each set once."""
    theirs = _pinned_session(keys)  # an earlier ID: decided first (`decide_again` decides in the order of the IDs)
    private, record, mine = _program_scene(keys)
    other, other_record = _second_admin_org(keys)
    second = _pinned_session(keys, org_id=private)
    assert theirs < mine < second
    reads = _Reads(monkeypatch)
    _pass(keys, [theirs, mine, second])
    assert _current(keys, theirs)[1:4] == ("subscription", SHARED, record)
    for session in (mine, second):
        assert _current(keys, session)[1:4] == ("subscription", SHARED, min(record, other_record))
    assert reads.records == [0, 3]  # X's session is served for no other organization: no statement
    assert reads.holders == [[keys.org], sorted([keys.org, other])]
    assert reads.release_statements == [2, 2]  # each call two SQL statements


def test_a_pass_without_admin_records_reads_their_statement_once_and_no_release(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No organization the private organization is served for holds the second program's record: one statement for
    the pass finds none (kept also when empty), no release is read, and no session gets an access of them."""
    private, _claude, first = _scene(keys)
    _pin(keys, first)
    second = _pinned_session(keys, org_id=private)
    reads = _Reads(monkeypatch)
    _pass(keys, [first, second])
    assert reads.records == [3]
    assert (reads.holders, reads.release_statements) == ([[]], [0])
    for session in (first, second):
        assert _current(keys, session)[2] is None


def test_the_records_of_every_organization_stand_in_one_ranking(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The private organization's own record and those of the organizations it is served for are ranked together by the
    selection figure, whatever organization holds them (`access.order_key`); the used-up ones are passed over, and the
    number of reads does not depend on which one is free."""
    private, record, session = _program_scene(keys)
    _early, early_record = _second_admin_org(keys, first=True)  # sorts before the scene's organization
    own = _program_record(keys, private)
    _holds_key(keys, private, keys.device)
    for found, used in ((own, 90), (early_record, 50), (record, 10)):
        programs.SECOND.read(keys, found, programs.windows(used, 0, T0))
    reads = _Reads(monkeypatch)
    for number, found in enumerate((record, early_record, own)):
        at = T0 + timedelta(seconds=number)
        assert _decide(keys, session, at) == Order("subscription", SHARED, found)
        assert (reads.records[-1], reads.release_statements[-1]) == (3, 2)
        assert set(_candidates(keys, session)) == {own, early_record, record}
        _limit(keys, found, "exhausted", session, until=LATER)
    order = _decide(keys, session, T0 + timedelta(seconds=3))
    assert order is not None
    assert order.wait_until is not None
    assert (reads.records, reads.release_statements) == ([3] * 4, [2] * 4)


def test_leaving_a_used_up_record_for_another_organizations_names_its_state(keys: Keys, bound: None) -> None:
    """The session runs on one organization's record; another's becomes free and the session's used up: it moves there,
    and the former access names the record it left as `exhausted` with its release."""
    _private, record, session = _program_scene(keys)
    _early, early_record = _second_admin_org(keys, first=True)
    _limit(keys, early_record, "exhausted", session, until=LATER)
    _obeying(keys)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    keys.execute(
        "UPDATE hub.access_limit SET ended_at = %s, ended_by = 'reading' WHERE access_key = %s", T0, early_record
    )
    until = (LATER + timedelta(hours=1)).replace(microsecond=0)
    _limit(keys, record, "exhausted", session, until=until)
    assert _decide(keys, session, T0 + timedelta(seconds=1), trigger=access.REFUSAL, again=True) == Order(
        "subscription", SHARED, early_record
    )
    [(cause,)] = keys.rows("SELECT cause FROM hub.session_access WHERE session_id = %s", session)
    assert cause["former"] == {"access": "operator", "why": "exhausted", "until": format_time(until)}


# --- only a device that can run a session of the private organization counts for its views ---


def test_a_central_executor_or_an_inactive_device_promises_nothing_to_the_views(keys: Keys, bound: None) -> None:
    """`shared.ON_ORG_DEVICE` counts the admin's organization only through a device the placement could put a session of
    the private organization on: an active device no central certificate names (`RUNS_SESSIONS`), as
    `agent_hub.scheduler.load` places sessions. Where the only common device is inactive or a central executor, the
    views promise nothing."""
    private, _record, _session_id = _scene(keys)
    writer = keys.bill.scene.writer.id

    def views() -> list[str]:
        with keys.hub.pool.connection() as connection:
            found = shared.admin_orgs(connection, private, writer, on=True)
            assert shared.admin_orgs_of(connection, [private], on=True) == found
            assert shared.admin_private_of(connection, [keys.org], on=True) == ([private] if found else [])
            return found

    assert views() == [keys.org]
    assert _offered(keys, private)
    keys.execute("UPDATE hub.device SET state = 'decertified' WHERE id = %s", keys.device.id)
    assert views() == []
    keys.execute("UPDATE hub.device SET state = 'active' WHERE id = %s", keys.device.id)
    assert views() == [keys.org]
    keys.execute(
        "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, 0, %s, %s)",
        keys.device.id,
        bytes(64),
        T0,
    )
    assert views() == []
    assert not _offered(keys, private)


# --- the volume bound (ADR-1907 section 7, `shared.ADMIN_PRIVATE_LIMIT`) ---

LIMIT = shared.ADMIN_PRIVATE_LIMIT


def _fillers(keys: Keys, count: int, org: str | None = None) -> list[str]:
    """`count` further subscriptions of the reader released for `org` (the scene's organization by default): copies of
    one sealed record under new IDs. A record's signature names its own ID, so none of them verifies and no decision
    takes one (as a forged record, `agent_hub.subscriptions.verdict`); the count of the volume bound finds every one,
    as it finds every release. Their IDs."""
    model = _further(keys, keys.bill.scene.reader.id, orgs=[org or keys.org])
    found = [new_id() for _ in range(count)]
    keys.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) SELECT x, c.owner_id, c.kind, c.version, c.epoch, c.header_text, c.ct, c.sig,"
        " c.updated_at, c.owner_kind, c.created_at, c.is_primary FROM hub.credential c, unnest(%s::uuid[]) x"
        " WHERE c.id = %s",
        found,
        model,
    )
    seen(keys.hub)
    keys.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) SELECT x, u.owner_id, u.pool,"
        " u.orgs, u.set_at FROM hub.subscription_use u, unnest(%s::uuid[]) x WHERE u.credential_id = %s",
        found,
        model,
    )
    keys.execute("DELETE FROM hub.credential WHERE id = %s", model)
    return found


def _served_by_rule(connection: Any, private: str, owner: str) -> dict[str, list[str]]:
    """The organizations of the rule alone for the private organization (`admin_orgs` without `devices`), as
    `shared.candidates_of` takes them: in these scenes every reading retains the same ones."""
    return {private: shared.admin_orgs(connection, private, owner, on=True, devices=False)}


def _counted(keys: Keys, private: str) -> int:
    """The candidates the volume bound counts for the private organization (`shared.candidates_of`) over the
    organizations of the rule."""
    with keys.hub.pool.connection() as connection:
        served = _served_by_rule(connection, private, keys.bill.scene.writer.id)
        return shared.candidates_of(connection, served)[private]


def _quotas_state(keys: Keys, org: str) -> str | None:
    """`admin_private.state` of the writer's `GET /v1/orgs/{org}/quotas`, None when the answer names none."""
    response = keys.bill.scene.writer.browser.get(f"/v1/orgs/{org}/quotas")
    assert response.status_code == 200, response.text
    found = response.json().get("admin_private")
    if found is None:
        return None
    assert found["bound"] == LIMIT
    return str(found["state"])


def _logged(caplog: pytest.LogCaptureFixture, name: str) -> int:
    return sum(1 for entry in caplog.records if entry.getMessage().startswith(name))


def test_at_the_volume_bound_the_admins_organizations_serve_and_one_candidate_more_withholds_them(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """At 180 candidates (`ADMIN_PRIVATE_LIMIT`) the private organization is served as before; at 181 the bound
    withholds it: its session gets none of the admin organization's subscriptions, only its own accesses, its quotas
    say `withheld`, and the change is logged once - not once per decision. One candidate fewer serves it again, logged
    once as well. The count stops one past the bound."""
    monkeypatch.setattr(shared, "_NOTED", {})
    caplog.set_level("INFO", logger="agent_hub.subscriptions")
    private, record, session = _scene(keys)
    fillers = _fillers(keys, LIMIT - 1)
    assert _counted(keys, private) == LIMIT
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    assert _quotas_state(keys, private) == "served"
    assert _logged(caplog, "admin_private_") == 0
    extra = _fillers(keys, 1)
    assert _counted(keys, private) == LIMIT + 1
    for step in range(2):
        order = _decide(keys, session, T0 + timedelta(seconds=1 + step))
        assert not (order is not None and order.source == SHARED), order
    assert _quotas_state(keys, private) == "withheld"
    assert _logged(caplog, "admin_private_withheld") == 1
    _fillers(keys, 5)
    assert _counted(keys, private) == LIMIT + 1  # counted up to one past the bound, no further
    keys.execute("DELETE FROM hub.credential WHERE id = ANY(%s::uuid[])", [*extra, *fillers[:5]])
    assert _counted(keys, private) == LIMIT
    for step in range(2):
        assert _decide(keys, session, T0 + timedelta(seconds=5 + step)) == Order("subscription", SHARED, record)
    assert _quotas_state(keys, private) == "served"
    assert _logged(caplog, "admin_private_withheld") == 1
    assert _logged(caplog, "admin_private_served_again") == 1
    # the organization's own sessions keep the record, whatever its admins' private organization counts
    assert _decide(keys, _session(keys), T0 + timedelta(seconds=9)) == Order("subscription", SHARED, record)


def test_the_second_programs_records_count_toward_the_volume_bound(keys: Keys, bound: None) -> None:
    """The organizations' own records of the second program are candidates of their own (the counting statement of
    ADR-1907): the scene's organization's record makes the 180th, so the private organization's pinned session is
    ordered it; one more candidate withholds it, and without that record the count is one lower."""
    private, record, session = _program_scene(keys)  # the reader's release and the record of the second program
    _fillers(keys, LIMIT - 2)
    assert _counted(keys, private) == LIMIT
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    extra = _fillers(keys, 1)
    assert _counted(keys, private) == LIMIT + 1
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=1)), record)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", record)
    assert _counted(keys, private) == LIMIT
    keys.execute("DELETE FROM hub.credential WHERE id = ANY(%s::uuid[])", extra)
    assert _counted(keys, private) == LIMIT - 1


def test_above_the_volume_bound_every_reader_withholds_the_admins_organizations(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One verdict for every reader (`shared.withheld`): the decision's reading with the device, the views' reading
    (the picker, the quotas, the default access kind and the explanation through `serving`, the reviewer), the
    readings of several organizations at once (the figure and the job `urgency.sweep`, `admin_orgs_of`; the occasions,
    `admin_orgs_of` and `admin_private_of`) - all name the admin organization at 180 candidates and none at 181. The
    accounting of a use already ordered keeps the rule alone."""
    _accepted(monkeypatch, accepted=True)
    private, _record, session = _program_scene(keys)
    writer = keys.bill.scene.writer.id
    config = keys.hub.config

    def readings() -> dict[str, Any]:
        with keys.hub.pool.connection() as connection:
            return {
                "decision": shared.admin_orgs(connection, private, writer, on=True, device=keys.device.id),
                "views": shared.admin_orgs(connection, private, writer, on=True),
                "serving": shared.serving(connection, private, writer, on=True),
                "figure": shared.admin_orgs_of(connection, [private], on=True),
                "occasions": occasions._asked(connection, [private], config),
                "private_of": shared.admin_private_of(connection, [keys.org], on=True),
                "woken": occasions._with_private(connection, [keys.org], config),
                "accounting": shared.admin_orgs(connection, private, writer, on=True, devices=False),
            }

    _fillers(keys, LIMIT - 2)
    assert readings() == {
        "decision": [keys.org],
        "views": [keys.org],
        "serving": [private, keys.org],
        "figure": [keys.org],
        "occasions": sorted([private, keys.org]),
        "private_of": [private],
        "woken": sorted([private, keys.org]),
        "accounting": [keys.org],
    }
    assert _reviewer_admin_orgs(keys, private) == [keys.org]
    assert _program_offered(keys, private)
    held = combinations.find(combinations.CODEX, combinations.OPENAI, combinations.SUBSCRIPTION)
    assert _reviewer_decision(keys, private, session, ON) == held
    _fillers(keys, 1)
    assert readings() == {
        "decision": [],
        "views": [],
        "serving": [private],
        "figure": [],
        "occasions": [private],
        "private_of": [],
        "woken": [keys.org],
        "accounting": [keys.org],
    }
    assert _reviewer_admin_orgs(keys, private) == []
    assert not _program_offered(keys, private)
    found = _reviewer_decision(keys, private, session, ON)
    assert isinstance(found, review2_fallback.Fallback), found


def test_a_record_found_by_two_branches_counts_once_at_the_volume_bound(keys: Keys, bound: None) -> None:
    """A record whose use names the scene's organization and puts it into the operator's pool is found by two branches
    of the count (`shared.CANDIDATES`) and counted once: at 180 candidates with such records the private organization is
    served, and one more candidate withholds it."""
    private, record, session = _scene(keys)
    fillers = _fillers(keys, LIMIT - 1)
    keys.execute("UPDATE hub.subscription_use SET pool = true WHERE credential_id = ANY(%s::uuid[])", fillers[:5])
    keys.execute("UPDATE hub.subscription_use SET pool = true WHERE credential_id = %s", record)
    assert _counted(keys, private) == LIMIT
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    _fillers(keys, 1)
    assert _counted(keys, private) == LIMIT + 1
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=1)), record)


def _explained(connection: Any, names: dict[str, Any]) -> Any:
    """The plan of the count with `names`, run as the count runs (`shared.pinned`), from `EXPLAIN (ANALYZE, FORMAT
    JSON)`."""
    [row] = shared.pinned(connection, "EXPLAIN (ANALYZE, FORMAT JSON) " + shared.CANDIDATES, names)
    found = next(iter(row.values())) if isinstance(row, dict) else row[0]
    return json.loads(found) if isinstance(found, str) else found


def _plan_nodes(node: dict[str, Any], found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every node of a plan of `EXPLAIN (ANALYZE, FORMAT JSON)`."""
    found.append(node)
    for child in node.get("Plans", []):
        _plan_nodes(child, found)
    return found


def _plan_rows(node: dict[str, Any], found: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """Every node of a plan of `EXPLAIN (ANALYZE, FORMAT JSON)` with the rows it returned over all its loops."""
    found.append((str(node["Node Type"]), int(node["Actual Rows"]) * int(node.get("Actual Loops", 1))))
    for child in node.get("Plans", []):
        _plan_rows(child, found)
    return found


def test_the_count_reads_a_bounded_number_of_rows_above_the_volume_bound(keys: Keys, bound: None) -> None:
    """At 600 candidates - 300 releases named for the scene's organization and 300 other records in the operator's pool
    only, more than three times the bound - the count stops early: each branch returns at most `LIMIT` + 1 rows, so no
    node of its plan returns more than three times that, apart from the index's bitmap of matching entries (`Bitmap
    Index Scan`), which holds entries and no rows; the two branches find different records, and the result is the
    cap."""
    private, _record, _session_id = _scene(keys)
    _fillers(keys, 300)
    pooled = _fillers(keys, 300)
    keys.execute(
        "UPDATE hub.subscription_use SET pool = true, orgs = '[]'::jsonb WHERE credential_id = ANY(%s::uuid[])", pooled
    )
    with keys.hub.pool.connection() as connection:
        served = _served_by_rule(connection, private, keys.bill.scene.writer.id)
        names: dict[str, Any] = {"served": json.dumps({private: [private, *served[private]]})}
        names.update(over=LIMIT + 1)
        plan = _explained(connection, names)
        assert shared.candidates_of(connection, served) == {private: LIMIT + 1}
    rows = _plan_rows(plan[0]["Plan"], [])
    assert [(kind, count) for kind, count in rows if kind == "Limit" and count > LIMIT + 1] == []
    assert [(kind, count) for kind, count in rows if kind != "Bitmap Index Scan" and count > 3 * (LIMIT + 1)] == []


def test_the_volume_bound_reads_nothing_while_the_switch_is_off_or_for_any_other_organization(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The count is made only while the switch is on and the rule names an organization: with the switch off, and for
    a session of any organization that is no admin's private organization, its statement would fail and is never run."""
    private, record, session = _scene(keys)
    monkeypatch.setattr(shared, "CANDIDATES", "SELECT 1 / 0")
    assert _decide(keys, _session(keys), T0) == Order("subscription", SHARED, record)
    with keys.hub.pool.connection() as connection:
        assert shared.admin_orgs_of(connection, [keys.org], on=True) == []
        assert shared.admin_private_of(connection, [private], on=True) == []
        assert shared.admin_orgs(connection, private, keys.bill.scene.writer.id, on=False) == []
    settings.bind(replace(keys.hub.config, features=WITHOUT))
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=1)), record)


def test_a_pass_counts_the_volume_of_a_private_organization_once(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two sessions of the private organization in one pass of `decide_again`: its candidates over the same retained
    organizations are counted once for the pass (`Pass.shared`, kept by the private organization and the exact
    organization set), the second decision reads the kept count."""
    private, record, first = _program_scene(keys)
    second = _pinned_session(keys, org_id=private)
    asked: list[bool] = []
    counted = shared.candidates_of

    def spy(connection: Any, served: Any, kept: Any = None) -> Any:
        asked.append(
            kept is not None
            and all(("admin_candidates", org, shared._served_key(org, orgs)) in kept for org, orgs in served.items())
        )
        return counted(connection, served, kept)

    monkeypatch.setattr(shared, "candidates_of", spy)
    _pass(keys, [first, second])
    assert asked == [False, True]
    for session in (first, second):
        assert _current(keys, session)[1:4] == ("subscription", SHARED, record)


def test_the_count_reads_the_pool_and_the_named_releases_through_their_indexes(keys: Keys, bound: None) -> None:
    """The count's plan is held to the indexes (`shared.pinned`, REVIEW.md E-87): among 2,000 uses of an organization
    none of the served ones is - three of them in the operator's pool - the pool's records are read through the partial
    index `subscription_use_pool` (its three entries and no other use), the named releases through the GIN index
    `subscription_use_orgs`, and no branch scans `hub.subscription_use`; the count is exact: the reader's record, its
    20 releases and the three records in the pool."""
    private, _record, _session_id = _scene(keys)
    unrelated = _fillers(keys, 2000, new_id())
    keys.execute("UPDATE hub.subscription_use SET pool = true WHERE credential_id = ANY(%s::uuid[])", unrelated[:3])
    _fillers(keys, 20)
    keys.execute("ANALYZE hub.subscription_use, hub.credential")
    with keys.hub.pool.connection() as connection:
        served = _served_by_rule(connection, private, keys.bill.scene.writer.id)
        names: dict[str, Any] = {"served": json.dumps({private: [private, *served[private]]})}
        names.update(over=LIMIT + 1)
        plan = _explained(connection, names)
        assert shared.candidates_of(connection, served) == {private: 1 + 20 + 3}
    nodes = _plan_nodes(plan[0]["Plan"], [])
    use = [node for node in nodes if node.get("Relation Name") == "subscription_use"]
    assert [node["Node Type"] for node in use if node["Node Type"] == "Seq Scan"] == []
    pool = [node for node in nodes if node.get("Index Name") == "subscription_use_pool"]
    assert [(node["Actual Rows"], node.get("Rows Removed by Filter", 0)) for node in pool] == [(3, 0)]
    assert any(node.get("Index Name") == "subscription_use_orgs" for node in nodes)


def test_the_bound_counts_exactly_the_organizations_the_reading_retained(keys: Keys, bound: None) -> None:
    """The writer is also an admin of a further organization with 50 releases, but no device of the private
    organization is assigned to a workgroup there, so no reading that serves retains it. The bound counts exactly the
    organizations a reading retained - the scene's, 180 candidates -, so the decision and the views serve the record;
    the rule alone (the accounting's reading) names both organizations, 230 candidates, which no reading serves."""
    private, record, session = _scene(keys)
    _fillers(keys, LIMIT - 1)
    further = _admin_org(keys)
    keys.execute(
        "DELETE FROM hub.wg_device WHERE device_id = %s AND wg_id IN (SELECT id FROM hub.wg WHERE org_id = %s)",
        keys.device.id,
        further,
    )
    keys.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " VALUES (%s, %s, 'user', 'member', 0)",
        further,
        keys.bill.scene.reader.id,
    )
    _fillers(keys, 50, further)
    writer = keys.bill.scene.writer.id
    with keys.hub.pool.connection() as connection:
        assert shared.admin_orgs(connection, private, writer, on=True, device=keys.device.id) == [keys.org]
        assert shared.admin_orgs(connection, private, writer, on=True) == [keys.org]
        assert sorted(shared.admin_orgs(connection, private, writer, on=True, devices=False)) == sorted(
            [keys.org, further]
        )
        assert shared.candidates_of(connection, {private: [keys.org]}) == {private: LIMIT}
    assert _counted(keys, private) == LIMIT + 1
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    assert _quotas_state(keys, private) == "served"


def _guard_then(monkeypatch: pytest.MonkeyPatch, change: Any) -> list[tuple[str, ...]]:
    """`change` runs once, on its own committed connection, right after the first reading of the rule that judged the
    volume bound (`shared.admin_reading`) - between the guard and the read of the records it serves. The organizations
    that reading retained."""
    retained: list[tuple[str, ...]] = []
    reading = shared.admin_reading

    def guarded(*args: Any, **kwargs: Any) -> shared.AdminReading:
        found = reading(*args, **kwargs)
        if found.orgs and not retained:
            retained.append(found.orgs)
            change()
        return found

    monkeypatch.setattr(shared, "admin_reading", guarded)
    return retained


def _record_reads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], list[shared.Release]]]:
    """Every read of the records the decision serves (`access.released_in`, and `candidate_rows.admin_read`, which
    serves an admin's private organization's candidates from the prepared lists of it and of the organizations it is
    served for, ADR-1963 section 1a): the organizations asked and the releases served."""
    reads: list[tuple[list[str], list[shared.Release]]] = []
    read = cast(Any, shared).released_in
    prepared = candidate_rows.admin_read

    def spy(connection: Any, orgs: Any, platform: Any, **kwargs: Any) -> list[shared.Release]:
        found: list[shared.Release] = read(connection, orgs, platform, **kwargs)
        reads.append((sorted(orgs), found))
        return found

    def served(connection: Any, org: Any, platform: Any, now: Any, key: Any, *, admin: Any, **kwargs: Any) -> Any:
        found = prepared(connection, org, platform, now, key, admin=admin, **kwargs)
        reads.append((sorted({str(org), *(str(other) for other in admin)}), list(found.releases)))
        return found

    monkeypatch.setattr(access, "released_in", spy)
    monkeypatch.setattr(candidate_rows, "admin_read", served)
    return reads


def test_a_release_committed_after_the_guard_never_lets_the_walk_serve_above_the_bound(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The guard counts 180 candidates and serves; before the decision reads the records it serves, another connection
    commits one more release to the admin organization. The set served holds the bound itself and fails closed (the
    prepared lists counted after they are read, `candidate_rows.admin_read`, ADR-1963 section 1a): the walk gets only
    the private organization's own records - none of the 181 -, logged as `admin_private_closed`. Without the change
    the same decision serves the record."""
    caplog.set_level("INFO", logger="agent_hub.subscriptions")
    private, record, session = _scene(keys)
    _fillers(keys, LIMIT - 1)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    retained = _guard_then(monkeypatch, lambda: _fillers(keys, 1))
    reads = _record_reads(monkeypatch)
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=1)), record)
    assert retained == [(keys.org,)]
    assert reads, "the decision read the records it serves"
    for orgs, found in reads:
        assert orgs == sorted([private, keys.org])
        assert len(found) <= LIMIT
        assert all(release.orgs() == [private] for release in found)
    assert _logged(caplog, "admin_private_closed") >= 1
    assert _counted(keys, private) == LIMIT + 1


def test_the_private_organizations_candidates_come_from_the_prepared_lists(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1963 section 1a: the first decision of the private organization builds the prepared lists of it and of the
    admin organization; the next one takes them - no verdict judged, no release statement - and serves the same record.
    The union of the lists is the release set the current path judges over both organizations, with the same verdicts,
    and without the hub's key the current path serves."""
    private, record, session = _scene(keys)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    lists = keys.rows("SELECT org_id::text FROM hub.access_candidate_list ORDER BY 1")
    assert {private, keys.org} <= {row[0] for row in lists}
    calls: list[str] = []
    # `candidate_rows` imports the rule's own function; the patch replaces the name it calls
    real_judged, real_released = verdict_rule.judged, shared.released_in

    def judged(*args: Any, **kwargs: Any) -> Any:
        calls.append("verdict")
        return real_judged(*args, **kwargs)

    def released(*args: Any, **kwargs: Any) -> Any:
        calls.append("released_in")
        return real_released(*args, **kwargs)

    monkeypatch.setattr(verdict_rule, "judged", judged)
    monkeypatch.setattr(candidate_rows, "released_in", released)
    assert _decide(keys, session, T0 + timedelta(seconds=1)) == Order("subscription", SHARED, record)
    assert calls == []
    monkeypatch.setattr(verdict_rule, "judged", real_judged)
    monkeypatch.setattr(candidate_rows, "released_in", real_released)
    bound_settings = settings.access()
    assert bound_settings is not None
    key, admin = bound_settings.verdict_key, (UUID(keys.org),)
    with transaction(keys.hub.pool) as connection:
        prepared = candidate_rows.admin_read(connection, UUID(private), None, T0, key, admin=admin)
        judged_now = candidate_rows.current(connection, UUID(private), None, admin=admin)
        unkeyed = candidate_rows.admin_read(connection, UUID(private), None, T0, None, admin=admin)

    def facts(found: candidate_rows.Prepared) -> dict[UUID, tuple[Any, ...]]:
        return {
            release.id: (release.owner, release.named, release.pooled, verdict)
            for release, verdict in zip(found.releases, found.verdicts, strict=True)
        }

    assert facts(prepared) == facts(judged_now) == facts(unkeyed)
    assert UUID(record) in facts(prepared)
    assert prepared.stale == judged_now.stale


def test_an_admin_organization_gained_after_the_guard_never_enters_the_walk(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard counts exactly the organizations it retained - the scene's, 180 candidates - and serves; before the
    decision reads the records, another connection commits a changed pair set: the writer becomes an admin of a further
    organization with 200 releases, which a new guard would count and withhold. The record read asks exactly the
    retained organizations, so none of the further organization's releases enters the walk and the record is served;
    the next decision counts the new set and withholds."""
    private, record, session = _scene(keys)
    _fillers(keys, LIMIT - 1)
    reader = keys.bill.scene.reader.id

    def gained() -> None:
        further = _admin_org(keys)
        keys.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user',"
            " 'member', 0)",
            further,
            reader,
        )
        _fillers(keys, 200, further)
        gained_orgs.append(further)

    gained_orgs: list[str] = []
    retained = _guard_then(monkeypatch, gained)
    reads = _record_reads(monkeypatch)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, record)
    assert retained == [(keys.org,)]
    [further] = gained_orgs
    assert reads
    for orgs, found in reads:
        assert further not in orgs
        assert len(found) <= LIMIT
        assert all(further not in release.orgs() for release in found)
    monkeypatch.undo()
    with keys.hub.pool.connection() as connection:
        writer = keys.bill.scene.writer.id
        assert sorted(shared.admin_orgs(connection, private, writer, on=True, devices=False)) == sorted(
            [keys.org, further]
        )
    assert not _served(_decide(keys, session, T0 + timedelta(seconds=1)), record)


def test_a_count_kept_in_the_pass_is_not_noted_again_against_a_newer_observation(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass of `decide_again` keeps a count (`kept`): the first `withheld` reads it at 181 and logs the change; a
    newer observation elsewhere in the process says served and logs that; a second `withheld` of the pass answers from
    the kept count and notes nothing - the old observation is not logged again under a newer stamp."""
    private, _record, _session = _scene(keys)
    _fillers(keys, LIMIT)
    monkeypatch.setattr(shared, "_NOTED", {})
    calls = _Calls()
    monkeypatch.setattr(shared, "LOG", calls)
    kept: dict[Any, Any] = {}
    with keys.hub.pool.connection() as connection:
        served = _served_by_rule(connection, private, keys.bill.scene.writer.id)
        assert shared.withheld(connection, served, kept) == {private}
        shared._note(private, False, LIMIT, next(shared._STAMPS))
        assert shared.withheld(connection, served, kept) == {private}
    assert calls.lines == ["admin_private_withheld", "admin_private_served_again"]


class _SlowNoted(dict[str, tuple[int, bool]]):
    """A `shared._NOTED` whose read, once made, holds its reader until `readers` have read (or a moment passed):
    threads that compared and set it without the lock would all have read the old state before any of them sets it.
    Under the lock only one reads at a time, so the first waits out the moment, the barrier breaks and every later read
    passes at once."""

    def __init__(self, readers: int) -> None:
        super().__init__()
        self.inside = threading.Barrier(readers, timeout=0.5)

    def get(self, key: str, default: Any = None) -> Any:
        found = super().get(key, default)
        with contextlib.suppress(threading.BrokenBarrierError):
            self.inside.wait()
        return found


class _Calls:
    """A stand-in for `shared.LOG` that keeps the name of every line `_note` writes, from any thread - the calls
    themselves, before any handler or filter of the logging setup."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def warning(self, message: str, *args: Any) -> None:
        self.lines.append(message.split(" ", 1)[0])

    def info(self, message: str, *args: Any) -> None:
        self.lines.append(message.split(" ", 1)[0])


def test_concurrent_observations_log_a_change_once_and_an_older_one_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sixteen threads of one hub process observe the same private organization withheld at once: the change is
    logged once (`shared._note`, the compare-and-set under `_NOTED_LOCK`), and the newest observation's stamp is kept.
    An observation older than that one - a count that began before it, now reporting `served` - changes nothing and
    logs nothing; a newer one logs the change back once. The logger's calls are counted themselves (`_Calls`)."""
    stamps = [next(shared._STAMPS) for _ in range(16)]
    monkeypatch.setattr(shared, "_NOTED", _SlowNoted(len(stamps)))
    calls = _Calls()
    monkeypatch.setattr(shared, "LOG", calls)
    start = threading.Barrier(len(stamps))

    def observe(stamp: int) -> None:
        start.wait()
        shared._note("private", True, LIMIT + 1, stamp)

    threads = [threading.Thread(target=observe, args=(stamp,)) for stamp in stamps]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert calls.lines == ["admin_private_withheld"]
    assert shared._NOTED["private"] == (max(stamps), True)
    shared._note("private", False, LIMIT, min(stamps))
    assert shared._NOTED["private"] == (max(stamps), True)
    assert calls.lines == ["admin_private_withheld"]
    shared._note("private", False, LIMIT, next(shared._STAMPS))
    assert calls.lines == ["admin_private_withheld", "admin_private_served_again"]


# --- the aggregate bound and the records it governs from one snapshot (ADR-1907 section 7a) ---

RELEASE = "release"
"""The 181st candidate committed after the guard is a further subscription released for the admin organization: the
guard counted 179 releases and the admin organization's record of the second program."""
PROGRAM = "program"
"""The 181st candidate committed after the guard is the admin organization's record of the second program: the guard
counted 180 releases."""
mixed = pytest.mark.parametrize("direction", [RELEASE, PROGRAM])


@dataclasses.dataclass
class _Mixed:
    """A scene at exactly 180 candidates of both programs over the private organization and the scene's organization X,
    and the one change that makes them 181 with a candidate of the other family (`_mixed`)."""

    private: str
    release: str
    """The reader's release for X (`_scene`)."""
    session: str
    fillers: list[str]
    records: list[str]
    """X's record of the second program once it exists."""
    change: Any


def _mixed(keys: Keys, direction: str) -> _Mixed:
    """`_scene` at 180 candidates: with `RELEASE` 179 releases for X and X's record of the second program, the change
    commits one more release; with `PROGRAM` 180 releases, the change commits X's record of the second program. The
    session's device holds X's credential key either way."""
    private, release, session = _scene(keys)
    _holds_key(keys, keys.org, keys.device)
    records: list[str] = []
    fillers: list[str] = []
    if direction == RELEASE:
        records.append(_program_record(keys, keys.org))
        fillers.extend(_fillers(keys, LIMIT - 2))
    else:
        fillers.extend(_fillers(keys, LIMIT - 1))

    def change() -> None:
        if direction == RELEASE:
            fillers.extend(_fillers(keys, 1))
        else:
            records.append(_program_record(keys, keys.org))

    assert _counted(keys, private) == LIMIT
    return _Mixed(private, release, session, fillers, records, change)


def _closed_reads(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What each read that failed closed read (`admin_private_closed ... read=<what>`)."""
    return [
        entry.getMessage().rsplit("read=", 1)[1]
        for entry in caplog.records
        if entry.getMessage().startswith("admin_private_closed")
    ]


@pytest.mark.parametrize(
    "case",
    [(RELEASE, False), (RELEASE, True), (PROGRAM, False), (PROGRAM, True)],
    ids=["release-first-program", "release-second-program", "program-first-program", "program-second-program"],
)
def test_a_candidate_of_the_other_family_committed_after_the_guard_never_lets_the_decision_serve_above_the_bound(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: tuple[str, bool]
) -> None:
    """The guard counts 180 candidates of both programs and serves; before the decision reads the records it serves,
    another connection commits the 181st, of the other family than the one the guard's count was cut by. The read of
    the served records judges the aggregate in its own statement and fails closed: a session of the first program gets
    no release of X (the prepared lists' own count, `candidate_rows.admin_read` with `shared.admin_within_bound`, read
    `prepared`), one pinned to the second program no record of X (`shared.admin_records`). One candidate fewer serves it
    again."""
    direction, pinned = case
    caplog.set_level("INFO", logger="agent_hub.subscriptions")
    scene = _mixed(keys, direction)
    if pinned:
        _pin(keys, scene.session)
    if not pinned or scene.records:
        expected = scene.records[0] if pinned else scene.release
        assert _decide(keys, scene.session, T0) == Order("subscription", SHARED, expected)
    retained = _guard_then(monkeypatch, scene.change)
    reads = _record_reads(monkeypatch)
    order = _decide(keys, scene.session, T0 + timedelta(seconds=1))
    assert retained == [(keys.org,)]
    assert not (order is not None and order.source == SHARED), order
    assert set(_closed_reads(caplog)) == {"records" if pinned else "prepared"}
    for _orgs, found in reads:
        assert found == []  # the private organization holds no release of its own
    assert _counted(keys, scene.private) == LIMIT + 1
    keys.execute("DELETE FROM hub.credential WHERE id = %s", scene.fillers[0])
    expected = scene.records[0] if pinned else scene.release
    assert _decide(keys, scene.session, T0 + timedelta(seconds=2)) == Order("subscription", SHARED, expected)


def _picked_releases(monkeypatch: pytest.MonkeyPatch) -> list[list[shared.Release]]:
    """The releases every read of the model picker (`choice.released_in`) returned."""
    reads: list[list[shared.Release]] = []
    read = cast(Any, choice).released_in

    def spy(*args: Any, **kwargs: Any) -> list[shared.Release]:
        found: list[shared.Release] = read(*args, **kwargs)
        reads.append(found)
        return found

    monkeypatch.setattr(choice, "released_in", spy)
    return reads


@mixed
def test_a_candidate_of_the_other_family_committed_after_the_guard_never_lets_the_picker_offer_above_the_bound(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch, direction: str
) -> None:
    """The private organization's model picker (`GET /v1/orgs/{org}/models`): its reading counts 180 candidates and
    serves; another connection then commits the 181st, of either family. The picker's pool entries
    (`choice.shared_with`) keep only the private organization's own releases - none here - and it offers no record of
    X of the second program (`choice._family_pool`). One candidate fewer offers X's record again."""
    scene = _mixed(keys, direction)
    if scene.records:
        assert _program_offered(keys, scene.private)
    retained = _guard_then(monkeypatch, scene.change)
    reads = _picked_releases(monkeypatch)
    assert not _program_offered(keys, scene.private)
    assert retained == [(keys.org,)]
    assert reads == [[]]
    monkeypatch.undo()
    keys.execute("DELETE FROM hub.credential WHERE id = %s", scene.fillers[0])
    assert _program_offered(keys, scene.private)


@mixed
def test_a_candidate_of_the_other_family_committed_after_the_guard_never_lets_the_reviewer_take_above_the_bound(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, direction: str
) -> None:
    """The Review 2 reviewer's access of a task of the private organization (`review_child._access`): its reading counts
    180 candidates and serves; another connection then commits the 181st, of either family. It takes no record of X
    (`shared.admin_records` fails closed) and, holding none of its own, has `credential`. One candidate fewer and it
    takes X's record."""
    scene = _mixed(keys, direction)
    _runs_the_program(keys)
    writer = UUID(keys.bill.scene.writer.id)
    held = combinations.find(combinations.CODEX, combinations.OPENAI, combinations.SUBSCRIPTION)

    def reviewer() -> Any:
        with keys.hub.pool.connection() as connection:
            return review_child._access(
                connection,
                combinations.CODEX,
                task=UUID(int=1),
                owner=writer,
                org=UUID(scene.private),
                model="m",
                now=T0,
                admin_on=True,
            )

    if scene.records:
        assert reviewer() == (held, None)
    retained = _guard_then(monkeypatch, scene.change)
    assert reviewer() == (None, review2_fallback.CREDENTIAL)
    assert retained == [(keys.org,)]
    monkeypatch.undo()
    keys.execute("DELETE FROM hub.credential WHERE id = %s", scene.fillers[0])
    assert reviewer() == (held, None)


def test_the_read_and_its_count_are_one_statement(keys: Keys, bound: None) -> None:
    """`shared.RELEASED_BOUNDED` and `shared.ADMIN_RECORDS` read the served records and the aggregate count of
    `shared.CANDIDATES` in one statement (`shared.COUNTED`), so both come from one snapshot: each is a single statement,
    one row with the count alone when nothing is found, the count in every row otherwise."""
    private, release, _session_id = _scene(keys)
    with keys.hub.pool.connection() as connection:
        names = shared._bounded_names(private, [private, keys.org])
        asked = {"orgs": sorted([private, keys.org]), "pooled": False, "kinds": list(shared.FIRST_PROGRAM)}
        rows = shared.pinned(connection, shared.RELEASED_BOUNDED, {**names, **asked})
        assert [(row[0], str(row[1])) for row in rows] == [(1, release)]
        rows = shared.pinned(connection, shared.ADMIN_RECORDS, {**names, "admin": [keys.org], "kind": PROGRAM_KIND})
        assert rows == [(1, None, None)]
        record = _program_record(keys, keys.org)
        rows = shared.pinned(connection, shared.ADMIN_RECORDS, {**names, "admin": [keys.org], "kind": PROGRAM_KIND})
        assert [(row[0], row[1], str(row[2])) for row in rows] == [(2, keys.org, record)]
    for statement in (shared.RELEASED_BOUNDED, shared.ADMIN_RECORDS):
        assert ";" not in statement
        assert shared.CANDIDATES in statement


def test_the_read_counts_once_however_many_records_it_reads(keys: Keys, bound: None) -> None:
    """At 180 candidates `shared.RELEASED_BOUNDED` reads 180 releases and counts once: every aggregate of its plan runs
    in one loop and no node runs more loops than there are candidates, so the count is never made again for each
    record read (`shared.COUNTED`)."""
    private, _release, _session_id = _scene(keys)
    _fillers(keys, LIMIT - 1)
    with keys.hub.pool.connection() as connection:
        names = {**shared._bounded_names(private, [private, keys.org]), "orgs": sorted([private, keys.org])}
        names.update(pooled=False, kinds=list(shared.FIRST_PROGRAM))
        [row] = shared.pinned(connection, "EXPLAIN (ANALYZE, FORMAT JSON) " + shared.RELEASED_BOUNDED, names)
        found = next(iter(row.values())) if isinstance(row, dict) else row[0]
        plan = json.loads(found) if isinstance(found, str) else found
        found = shared.released_in(connection, [private, keys.org], None, kinds=shared.FIRST_PROGRAM, private=private)
        assert len(found) == LIMIT
    nodes = _plan_nodes(plan[0]["Plan"], [])
    aggregates = [int(node["Actual Loops"]) for node in nodes if node["Node Type"] == "Aggregate"]
    assert aggregates
    assert set(aggregates) == {1}
    assert [node["Node Type"] for node in nodes if int(node["Actual Loops"]) > LIMIT + 1] == []


# --- the transition log follows one organization-level observation (ADR-1907 section 7a) ---


def test_two_devices_of_the_private_organization_never_make_its_log_alternate(
    keys: Keys, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two devices read the private organization's verdict over different organizations: the scene's device acts in X
    (100 candidates) and in a further admin organization Y (81 more), so its decisions count 181 and withhold; another
    device acts only in X, so its decisions count 100 and serve. Alternating decisions of the two devices log nothing -
    the decision's reading with a device is no observation of the organization -, and the organization-level reading
    (without a device: the views, the quotas, the figure) logs its verdict once, however the devices alternate around
    it. Nothing changed in between, so nothing more is logged."""
    private, _release, _session_id = _scene(keys)
    _fillers(keys, 99)
    further = _admin_org(keys)
    keys.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " VALUES (%s, %s, 'user', 'member', 0)",
        further,
        keys.bill.scene.reader.id,
    )
    _fillers(keys, 81, further)
    other = keys.issuer
    _admits(keys, other)
    _joins(keys, keys.org, other)
    keys.execute(
        "INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) SELECT id, %s, 0 FROM hub.wg WHERE org_id = %s"
        " AND is_default",
        other.id,
        keys.org,
    )
    monkeypatch.setattr(shared, "_NOTED", {})
    calls = _Calls()
    monkeypatch.setattr(shared, "LOG", calls)
    writer = keys.bill.scene.writer.id
    with keys.hub.pool.connection() as connection:
        for _ in range(3):
            assert shared.admin_orgs(connection, private, writer, on=True, device=keys.device.id) == []
            assert shared.admin_orgs(connection, private, writer, on=True, device=other.id) == [keys.org]
        assert calls.lines == []
        for _ in range(3):
            assert shared.admin_orgs(connection, private, writer, on=True) == []
            assert shared.admin_orgs(connection, private, writer, on=True, device=other.id) == [keys.org]
            assert shared.admin_orgs(connection, private, writer, on=True, device=keys.device.id) == []
            assert shared.admin_orgs_of(connection, [private], on=True) == []
    assert _quotas_state(keys, private) == "withheld"
    assert calls.lines == ["admin_private_withheld"]


# --- above the bound the read keeps exactly the private organization's own releases (`shared._own_only`) ---


def test_above_the_bound_the_read_keeps_exactly_the_private_organizations_own_releases(keys: Keys, bound: None) -> None:
    """The read of the served releases above the bound (`released_in` with `private`, failing closed through
    `shared._own_only`): a release named for the private organization P, one in the operator's pool (granted for P and
    X), one named for both P and X, and releases exclusive to X. At 180 candidates every one is returned with its
    organizations; at 181 exactly the three that serve P itself, each with P as its only organization - the one named
    for both keeps `named` (P,), the pool's keeps `pooled` (P,) - and none exclusive to X."""
    private, release, _session_id = _scene(keys)
    writer = keys.bill.scene.writer.id
    own = _further(keys, writer, orgs=[private])
    pooled = _further(keys, writer, orgs=[], pool=True)
    both = _further(keys, writer, orgs=[private, keys.org])
    fillers = _fillers(keys, LIMIT - 4)
    assert _counted(keys, private) == LIMIT
    platform = cast(
        Any,
        SimpleNamespace(
            operator_subscribed=lambda _org: True,
            has_role=lambda owner, role: owner == writer and role == shared.OPERATOR,
        ),
    )
    asked = sorted([private, keys.org])

    def read() -> dict[str, tuple[tuple[str, ...], tuple[str, ...]]]:
        with keys.hub.pool.connection() as connection:
            found = shared.released_in(
                connection, [private, keys.org], platform, kinds=shared.FIRST_PROGRAM, private=private
            )
        assert len({release.id for release in found}) == len(found)
        return {str(release.id): (release.named, release.pooled) for release in found}

    served = read()
    assert len(served) == LIMIT
    assert served[own] == ((private,), ())
    assert served[pooled] == ((), tuple(asked))
    assert served[both] == (tuple(asked), ())
    assert served[release] == ((keys.org,), ())
    assert all(served[filler] == ((keys.org,), ()) for filler in fillers)
    _fillers(keys, 1)
    assert read() == {own: ((private,), ()), pooled: ((), (private,)), both: ((private,), ())}
