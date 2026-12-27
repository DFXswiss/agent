"""U-HUB-usage (ADR-1907): the one rule of an admin's private organization (`agent_hub.subscriptions.shared.admin_orgs`
and its readings the other way), and the use such an organization's session makes of a subscription of an
organization its owner is an active admin of: kept on the record that served it (`hub.subscription_usage`, the same
counters as a use of that organization) with the session's own organization as `org_id`, never dropped while the
switch `admin_private_accesses` is on - and dropped as before while it is off or the admin role is gone. What the
other organization's people read of such a use: the record's owner the person's row (IDs and figures, no workgroup or
organization of the private one), any other member nothing but the record's totals."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from agent_hub.config import HubConfig, load_config
from agent_hub.device.features import ADMIN_PRIVATE
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, FEATURES, Switches
from agent_hub.subscriptions import shared
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.usage.support import Meter
from tests.platform.hub.usage.test_subscription_usage import _push, _record, _second, _use

WITHOUT = Switches("local", frozenset(FEATURES) - {ADMIN_PRIVATE_ACCESSES})
MEMBER = "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, %s, %s, 0)"


@pytest.fixture
def hub_config(migrated_db: HubDatabase, budget_value: str, switches: Switches | None) -> HubConfig:
    """The usage suites' hub (`conftest.hub_config`) with the switches of `switches` (here: one switch off)."""
    config = load_config(hub_environ(migrated_db, AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY=budget_value))
    return config if switches is None else dataclasses.replace(config, features=switches)


def _admits(meter: Meter, admits: bool = True) -> None:
    """The runner of the scene's device announced (or, an older runner, did not announce) `model.admin_private`."""
    device = meter.desk.scene.device.id
    meter.execute("UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s", ADMIN_PRIVATE, device)
    if admits:
        meter.execute("UPDATE hub.device SET features = features || %s::text[] WHERE id = %s", [ADMIN_PRIVATE], device)


def _private(meter: Meter, owner: Actor) -> str:
    """A private organization of `owner`, its only user member, in which the scene's device acts with a runner that
    admits the orders of an admin's private organization."""
    org, wg = new_id(), new_id()
    meter.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, true, %s, %s, %s, 0, 'h')",
        org,
        wg,
        owner.id,
        meter.hub.clock(),
    )
    meter.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", wg, org)
    meter.execute(MEMBER, org, owner.id, "user", "admin")
    meter.execute(MEMBER, org, meter.desk.scene.device.id, "device", "device")
    meter.execute(
        "INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", wg, meter.desk.scene.device.id
    )
    _admits(meter)
    return org


def _role(meter: Meter, org: str, user: str, role: str) -> None:
    meter.execute("UPDATE hub.org_member SET role = %s WHERE org_id = %s AND principal_id = %s", role, org, user)


def _rule(meter: Meter, call: Any) -> Any:
    with meter.hub.pool.connection() as connection:
        return call(connection)


def test_the_rule_and_its_readings(meter: Meter) -> None:
    admin, writer, reader = meter.scene.admin, meter.scene.writer, meter.scene.reader
    org, device = meter.desk.org, meter.desk.scene.device
    private, others = _private(meter, admin), _private(meter, writer)

    def admin_orgs(of: str, owner: Actor, *, on: bool = True, at: str | None = None) -> list[str]:
        return list(_rule(meter, lambda c: shared.admin_orgs(c, of, owner.id, on=on, device=at)))

    assert admin_orgs(private, admin) == [org]
    assert _rule(meter, lambda c: shared.serving(c, private, admin.id, on=True)) == [private, org]
    assert _rule(meter, lambda c: shared.admin_private_of(c, [org], on=True)) == [private]
    assert _rule(meter, lambda c: shared.admin_orgs_of(c, [private, others, org], on=True)) == [org]
    # only while the switch is on
    assert admin_orgs(private, admin, on=False) == []
    assert _rule(meter, lambda c: shared.serving(c, private, admin.id, on=False)) == [private]
    assert _rule(meter, lambda c: shared.admin_private_of(c, [org], on=False)) == []
    # a member who is no admin, an organization that is not private, a session owner who is not the only user
    assert admin_orgs(others, writer) == []
    assert admin_orgs(org, admin) == []
    assert admin_orgs(private, writer) == []
    # with a device: only the organizations it acts in
    assert admin_orgs(private, admin, at=device.id) == [org]
    assert admin_orgs(private, admin, at=new_id()) == []
    # an older runner (no `model.admin_private`): not with that device, and the readings without a device count no
    # organization no device of the private organization can serve
    _admits(meter, admits=False)
    assert admin_orgs(private, admin, at=device.id) == []
    assert admin_orgs(private, admin) == []
    assert _rule(meter, lambda c: shared.admin_private_of(c, [org], on=True)) == []
    assert _rule(meter, lambda c: shared.admin_orgs_of(c, [private], on=True)) == []
    _admits(meter)
    # a second active user member: nobody's private organization any more; gone again: it is
    meter.execute(MEMBER, private, reader.id, "user", "member")
    assert admin_orgs(private, admin) == []
    meter.execute(
        "UPDATE hub.org_member SET removed_seq = 1 WHERE org_id = %s AND principal_id = %s", private, reader.id
    )
    assert admin_orgs(private, admin) == [org]
    # read at every call: a lost admin role ends it at once, a removal as well
    _role(meter, org, admin.id, "member")
    assert admin_orgs(private, admin) == []
    assert _rule(meter, lambda c: shared.admin_private_of(c, [org], on=True)) == []
    _role(meter, org, admin.id, "admin")
    meter.execute("UPDATE hub.org_member SET removed_seq = 1 WHERE org_id = %s AND principal_id = %s", org, admin.id)
    assert admin_orgs(private, admin) == []


def _session_in(meter: Meter, private: str, owner: Actor) -> tuple[str, str]:
    """A working main session (on a subscription) of `owner` in the private organization."""
    task, session = meter.session("subscription")
    wg = "(SELECT default_wg FROM hub.org WHERE id = %s)"
    meter.execute(
        f"UPDATE hub.session SET org_id = %s, wg_id = {wg}, owner_id = %s WHERE id = %s",
        private,
        private,
        owner.id,
        session,
    )
    meter.execute(f"UPDATE hub.task SET org_id = %s, wg_id = {wg} WHERE id = %s", private, private, task)
    return task, session


def _kept(meter: Meter) -> list[tuple[Any, ...]]:
    return meter.rows(
        "SELECT credential_id::text, owner_id::text, user_id::text, org_id::text, session_id::text, requests"
        " FROM hub.subscription_usage ORDER BY slot"
    )


def test_the_use_is_kept_on_the_record_with_the_private_organization(meter: Meter) -> None:
    admin, reader, writer, org = meter.scene.admin, meter.scene.reader, meter.scene.writer, meter.desk.org
    private = _private(meter, admin)
    record = _record(meter, reader, primary=False)
    _use(meter, record, reader, orgs=[org])
    _task, session = _session_in(meter, private, admin)
    assert _push(meter, session, record) == ("ok", None)
    # the record that served it, its owner, the person, the session's own organization
    assert _kept(meter) == [(record, reader.id, admin.id, private, session, 1)]
    [(access,)] = meter.rows("SELECT access FROM hub.token_usage WHERE session_id = %s", session)
    assert access == "shared"
    # the record's owner (a member of the organization) sees the person's use: IDs and figures, no workgroup or
    # organization of the private one, which the owner does not read
    owned = reader.browser.get(f"/v1/me/subscriptions/usage?period=week&subscription={record}").json()
    [entry] = [item for item in owned["subscriptions"] if item["subscription_id"] == record]
    [person] = entry["people"]
    assert (person["user_id"], person["requests"]) == (admin.id, 1)
    [row] = person["by_session"]
    assert (row["session_id"], row["readable"], row["wg_id"], row["org_id"]) == (session, False, None, None)
    # another member of the organization sees nothing of it: the use of the private organization's sessions is no use
    # of its workspace
    seen = writer.browser.get("/v1/me/subscriptions/usage?period=week").json()
    assert record not in {item["subscription_id"] for item in seen["subscriptions"]}
    # the admin sees the own use
    mine = admin.browser.get("/v1/me/subscriptions/usage?period=week").json()
    assert {item["subscription_id"] for item in mine["subscriptions"]} >= {record}
    # the device conditions of the decision changed since the order (an older runner, no workgroup of the private
    # organization): a use the hub ordered and the runner admitted is still kept on the record, with the session's
    # own organization - the accounting reads the rule alone
    _admits(meter, admits=False)
    meter.execute(
        "UPDATE hub.wg_device SET unassigned_seq = assigned_seq + 1 WHERE device_id = %s AND wg_id = "
        "(SELECT default_wg FROM hub.org WHERE id = %s)",
        meter.desk.scene.device.id,
        private,
    )
    with meter.hub.pool.connection() as connection:
        assert shared.admin_orgs(connection, private, admin.id, on=True) == []  # what the views count now
    assert _push(meter, session, record) == ("ok", None)
    assert _kept(meter) == [(record, reader.id, admin.id, private, session, 2)]
    [(access,)] = meter.rows("SELECT DISTINCT access FROM hub.token_usage WHERE session_id = %s", session)
    assert access == "shared"
    # the admin role is gone: the next use is dropped, as any use of a record that may not serve the session
    _role(meter, org, admin.id, "member")
    assert _push(meter, session, record) == ("ok", None)
    assert [row[5] for row in _kept(meter)] == [2]


def test_the_use_of_the_organizations_second_program_subscription_is_kept_as_well(meter: Meter) -> None:
    admin, org = meter.scene.admin, meter.desk.org
    private = _private(meter, admin)
    record = _second(meter, org, organization=True)
    _task, session = _session_in(meter, private, admin)
    assert _push(meter, session, record) == ("ok", None)
    assert _kept(meter) == [(record, org, admin.id, private, session, 1)]
    assert meter.rows("SELECT access FROM hub.token_usage WHERE session_id = %s", session) == [("shared",)]


@pytest.mark.parametrize("switches", [WITHOUT], ids=["admin-private-off"])
def test_with_the_switch_off_the_use_is_dropped_as_before(meter: Meter) -> None:
    admin, reader, org = meter.scene.admin, meter.scene.reader, meter.desk.org
    # the private organization with its admitting device, as in the switched-on test: only the switch differs
    private = _private(meter, admin)
    record = _record(meter, reader, primary=False)
    _use(meter, record, reader, orgs=[org])
    _task, session = _session_in(meter, private, admin)
    assert _push(meter, session, record) == ("ok", None)
    assert _kept(meter) == []
    [(access,)] = meter.rows("SELECT access FROM hub.token_usage WHERE session_id = %s", session)
    assert access != "shared"  # by the runner's or the session's access, as before
    # the rule itself would serve the session: only the switch of the configuration keeps the use out
    assert _rule(meter, lambda c: shared.admin_orgs(c, private, admin.id, on=True)) == [org]
