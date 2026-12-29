"""ADR-1882 as amended on 2026-12-21 and 2026-12-23 through the real hub: the organization's subscription of the second
program.

The owner decided that the second program's subscription is held by the organization exactly like its first-program
subscriptions (ADR-1892), not as a person's own login: "das von mir hinterlegte gpt abo muss gleich hinterlegt sein wie
die 77 claude abos" (2026-12-23). The Review 2 reviewer of every task of the organization - and every other session
pinned to the second program's family - takes it in the one walk of both programs (ADR-818 section 2): its owner's own
record first, the organization's where the crossing rules allow it, released by the one rule of the organization's
first-program subscriptions (`access.released_owners`: the session's device holds the organization's credential key),
with no relay as a condition. Only the facts this change does not own are simulated, as in
`test_review_child`: the release's acceptance, the records (rows of `hub.credential`), the wraps of the organization's
credential key, and a device that announces the program's runtime. No relay is configured anywhere (`_no_relay`): the
devices take no relay form and no central executor serves one, as in production today. The registration, the child's
combination, its access order and the device state are the hub's own code against PostgreSQL.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import timedelta
from importlib.resources import files
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import combinations, relay, review_child
from agent_hub.central import relay as central_relay
from agent_hub.models import access, limits
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from tests.platform.hub.models import programs
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    T0,
    _account,
    _candidates,
    _current,
    _decide,
    _further,
    _limit,
    _log,
    _private_org,
    _session,
    _settings,
    _task,
    org_credential,
)
from tests.platform.hub.models.test_pinned import CODEX_LOGIN, _desk, _order, _put, _record
from tests.platform.hub.models.test_review_child import ASTRA, CODEX, FABLE, _accepted, _instructed, _main, _review
from tests.platform.hub.orgs.support import new_id

KIND = "openai_subscription"


def _org_record(keys: Keys, org: str | None = None) -> str:
    """The organization's subscription of the second program: its primary record of the kind (the check
    `credential_org_check` admits it), signed by an admin of it; `org` another organization than the scene's."""
    return org_credential(keys, org or _desk(keys).org, KIND, primary=True)


@pytest.fixture(autouse=True)
def _no_relay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Production as it is now (`RELAY_URL`/`RELAY_LISTEN` unset): no device takes the relay form and no central
    executor serves a relay. The release of the organization's record never asks either (`access.released_owners`)."""
    monkeypatch.setattr(relay, "runs_relay", lambda _connection, _device: False)
    monkeypatch.setattr(central_relay, "executors_to_tell", lambda _connection, _root, _online: [])


def _wrap(keys: Keys, *devices: Any, org: str | None = None) -> None:
    """The devices hold the organization's credential key: a wrap of its current epoch each
    (`eligibility.ORG_KEY_HOLDER`); `org` another organization than the scene's."""
    org = org or _desk(keys).org
    keys.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
        " ON CONFLICT DO NOTHING",
        org,
        T0,
    )
    for device in devices:
        keys.execute(
            "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
            " VALUES ('cred', %s, 1, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            org,
            device.id,
            b"\x00" * 80,
            keys.bill.scene.admin.id,
            b"\x00" * 64,
            T0,
        )


def _holds_key(keys: Keys) -> None:
    """The organization's devices hold its credential key, as for its first-program subscriptions: the scene's device
    (`keys.device`, where the parent and the pinned main sessions run) and the other device (`keys.issuer`), where a
    review child of the second program runs while the parent's runner does not start one beside its parent
    (`test_review_child._main`)."""
    _wrap(keys, keys.device, keys.issuer)


def _crossing(keys: Keys, record: str) -> None:
    """The writer's setting lets their sessions cross to the organization's subscriptions, and `record` has a reading
    with most of it left: it outranks an own subscription nobody read (`access.outranks`)."""
    _settings(keys, own_to_dfx=True)
    programs.SECOND.read(keys, record, programs.windows(5, 0, keys.hub.clock()))


def _child(keys: Keys, ops: Any, session: str) -> str:
    operation, answer = _review(ops, session, *_instructed())
    assert ops.operation(operation)[:2] == ("accepted", None)
    return str(answer["child_session_id"])


def test_the_review_2_of_an_owner_without_an_own_record_runs_on_the_organizations_subscription(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The defect: the reviewer took only its task owner's own record of the family, so every other owner's Review 2
    was refused with `combination_unavailable`. With the organization's subscription the request is accepted, the child
    runs the second program on the subscription kind, and its order is the organization's record (`shared` with its
    ID) - no record of the owner, no first-program record."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    record = _org_record(keys)
    _holds_key(keys)
    child = _child(keys, ops, session)
    assert keys.rows(
        "SELECT agent_program, provider_family, access_kind, model_id FROM hub.session_combination"
        " WHERE session_id = %s",
        child,
    ) == [(CODEX, "openai", "subscription", ASTRA)]
    assert _order(keys, child)[:3] == ("subscription", "shared", record)
    # the child runs on the other device (`test_review_child._main`), whose state names its access
    assert keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", child) == [(keys.issuer.id,)]
    entries = {item["session_id"]: item for item in keys.state(keys.issuer)["sessions"]}
    assert entries[child]["access"]["source"] == "shared"
    assert entries[child]["access"]["subscription_id"] == record


@pytest.mark.parametrize("crossing", [False, True])
def test_the_organizations_subscription_serves_an_owner_with_an_own_record_only_where_they_may_cross(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, crossing: bool
) -> None:
    """The order of the first program: the owner's own record serves the reviewer, and the organization's with the
    higher figure only while the owner's setting lets the session cross."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, KIND)
    record = _org_record(keys)
    _holds_key(keys)
    _crossing(keys, record)
    if not crossing:
        _settings(keys)
    child = _child(keys, ops, session)
    assert _order(keys, child)[:3] == (
        ("subscription", "shared", record) if crossing else ("subscription", "own", None)
    )


def test_an_own_login_of_the_organizations_account_leaves_the_reviewer_to_the_organizations_record(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HOT-39 in the reviewer's request, as in the walk (`opening.yields_in`): a used-up own login of an account
    the organization holds is no own access, so it bars nothing without the consent and the reviewer runs on the
    organization's record; of another account it falls back with `quota`."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    writer = keys.bill.scene.writer.id
    _record(keys, writer, KIND)
    record = _org_record(keys)
    _holds_key(keys)
    _limit(keys, limits.own_key(writer, "openai"), limits.EXHAUSTED, session, at=keys.hub.clock())
    _review(ops, session, *_instructed())
    assert keys.rows("SELECT reason FROM hub.review2_fallback WHERE task_id = %s", task) == [("quota",)]
    [(own,)] = keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = %s", writer, KIND)
    _account(keys, own, record)
    child = _child(keys, ops, session)
    assert _order(keys, child)[:3] == ("subscription", "shared", record)


def test_without_a_relay_a_member_without_an_own_record_gets_the_reviewer_on_the_organizations_subscription(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DFXswiss/intern#787, the owner decision of 2026-12-23: a member of the organization who holds no own record of
    the family gets the Review 2 reviewer although no relay is configured. `review_child.decide` answers the
    subscription combination (the organization holds the record), and the access decision of the child opens the
    organization's record (`shared` with its ID) on the child's device, which holds the organization's key - the rule
    of the organization's first-program subscriptions (`access.released_owners`)."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    record = _org_record(keys)
    _holds_key(keys)
    desk = _desk(keys)
    owner = UUID(desk.scene.writer.id)
    with keys.hub.pool.connection() as connection:
        assert not access.has_record(connection, owner, KIND)
        assert not access.has_record(connection, owner, "openai_api_key")
        decided = review_child.decide(
            connection,
            task_id=UUID(task),
            owner=owner,
            held=None,
            profile=review_child.PROFILE,
            model=ASTRA,
            features=keys.hub.config.features,
            org=UUID(desk.org),
        )
    assert decided == combinations.find(CODEX, "openai", combinations.SUBSCRIPTION)
    child = _child(keys, ops, session)
    assert _order(keys, child)[:3] == ("subscription", "shared", record)
    with keys.hub.pool.connection() as connection:
        assert access.released_owners(connection, UUID(keys.issuer.id), [desk.org]) == {UUID(desk.org)}


def test_a_session_whose_device_does_not_hold_the_organizations_key_runs_the_owners_own_record(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one rule of the organization's subscriptions (`access.released_owners`, as for its first-program ones): the
    record is released to a session whose device holds the organization's key. The child's device (`keys.issuer`)
    holds none here, only the parent's: the organization's record is not usable for the child, although its owner may
    cross to it and it has the higher figure, so the owner's own record of the same family and model serves."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, KIND)
    _crossing(keys, _org_record(keys))
    _wrap(keys, keys.device)
    child = _child(keys, ops, session)
    assert _order(keys, child)[:2] == ("subscription", "own")


def test_the_subscription_of_another_organization_serves_no_session_of_this_one(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No access for another organization: a record of the family that another organization holds, whose key the
    scene's devices even hold, is no record of the task's organization - the reviewer of a member without an own record
    gets no session of the second program; since the ADR-1882 amendment "Review 2 falls back to the base's model" it
    runs on the base's `review2_model` with the reason `credential`, and a pinned session never orders the record."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    other = str(new_id())
    foreign = _org_record(keys, other)
    _wrap(keys, keys.device, keys.issuer, org=other)
    _holds_key(keys)
    operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(0,)]
    child = str(answer["child_session_id"])
    assert keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", child) == [(FABLE,)]
    assert keys.rows("SELECT reason FROM hub.review2_fallback WHERE task_id = %s", task) == [("credential",)]
    with keys.hub.pool.connection() as connection:
        assert access.org_record(connection, UUID(_desk(keys).org), KIND) is None
        assert access.org_record(connection, UUID(other), KIND) == UUID(foreign)


def test_an_organization_serves_a_session_of_the_family_only_with_a_record_its_device_opens(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`access._served`, the rule of the hosted orchestrator's organization, for the second program: the organization
    holds a record of the family and the session's device its key, by the one rule (`released_owners`) - no relay or
    executor is asked. A further record counts on a device that opens it. A pin to the API key of the family changes
    nothing: the hosted orchestrator runs on the organization's subscription, as with the first program."""
    session, record = _pinned_main(keys)
    facts = _facts(keys, session)

    def never(*_args: Any) -> Any:
        raise AssertionError("the release asks no relay")

    monkeypatch.setattr(central_relay, "executors_to_tell", never)
    monkeypatch.setattr(relay, "runs_relay", never)

    def served(**changed: Any) -> bool:
        with keys.hub.pool.connection() as connection:
            return bool(access._served(connection, dataclasses.replace(facts, **changed), facts.org))

    assert served()
    assert not served(device=UUID(str(new_id())))
    assert served(pinned=combinations.find(CODEX, "openai", combinations.API_KEY))
    keys.execute("UPDATE hub.credential SET is_primary = false WHERE id = %s", record)
    assert not served(takes_further=False)
    assert served(takes_further=True)


@pytest.mark.parametrize("kind", [combinations.SUBSCRIPTION, combinations.API_KEY])
def test_a_hosted_orchestrator_pinned_to_the_family_runs_on_the_subscription_of_an_organization_of_its_owner(
    keys: Keys, kind: str
) -> None:
    """`access.pool_org` and `access.pooled` for the second program, as `test_access.py::
    test_the_hosted_orchestrator_runs_on_the_subscriptions_of_an_organization_of_its_owner` for the first: in its
    owner's private organization it takes the subscription of another organization the owner is only a member of - no
    admin, so ADR-1907 serves nothing here -, whatever kind its task is pinned to and never the owner's own record;
    with that subscription used up it waits for it. Any other session of the private organization gets the owner's own
    record. No route pins a hosted orchestrator today (ADR-1027 section 13), so the test writes the pin itself: it
    holds the rule the hub and the session's device (`agent_runner.model.ordered._served_opened`) share for one."""
    _session_id, record = _pinned_main(keys)
    org, writer = _desk(keys).org, keys.bill.scene.writer.id
    assert keys.rows("SELECT role FROM hub.org_member WHERE org_id = %s AND principal_id = %s", org, writer) == [
        ("member",)
    ]
    private = _private_org(keys, keys.device)
    _record(keys, writer, f"openai_{kind}")
    session = _session(keys, keys.device, org_id=private)
    _task(keys, session, org_id=private)
    keys.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " SELECT task_id, %s, 'openai', %s, %s FROM hub.session WHERE id = %s",
        CODEX, kind, T0, session,
    )  # fmt: skip
    now = keys.hub.clock()
    ordinary = _decide(keys, session, now)
    assert ordinary is not None
    assert (ordinary.kind, ordinary.source, ordinary.key) == (kind, "own", None)
    _task(keys, session, agent_profile=json.dumps(BUILTIN[ORCHESTRATOR].as_json()))
    facts = _facts(keys, session)
    assert facts.pinned == combinations.find(CODEX, "openai", kind)
    with keys.hub.pool.connection() as connection:
        assert access.admin_served(connection, facts) == ()
        assert access.pool_org(connection, facts) == UUID(org)
    assert _decide(keys, session, now) == access.Order("subscription", access.SHARED, record)
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, 'exhausted', %s, %s, %s, %s, %s, %s)",
        new_id(), record, now - timedelta(minutes=1), now + timedelta(hours=1), private, session, keys.device.id, now,
    )  # fmt: skip
    waiting = _decide(keys, session, now)
    assert waiting is not None
    assert (waiting.kind, waiting.source, waiting.key) == ("subscription", access.SHARED, record)
    assert waiting.wait_until is not None


def _mark_crossed(keys: Keys, session: str) -> None:
    """What the migration `20261227164741_session_access_crossed` does to the orders of before the one walk: its own
    statement, run over the rows of this test."""
    text = files("agent_hub.db").joinpath("migrations", "20261227164741_session_access_crossed.sql").read_text()
    keys.execute("UPDATE hub.session_access SET crossed = false")
    keys.execute(text[text.index("UPDATE hub.session_access") :])
    assert keys.rows("SELECT session_id::text FROM hub.session_access WHERE crossed") == [(session,)]


def test_a_session_from_before_the_one_walk_keeps_its_organizations_record_while_it_is_eligible(keys: Keys) -> None:
    """`access.CROSSED_AT`: a running session that got the organization's record before the crossing rules applied to
    its program keeps exactly that one, although its owner holds an own record and allows no crossing - through every
    decision while it stays eligible. Used up, the session takes the own record, the mark is gone, and it never comes
    back. A session of the first program, one on its own record and an ended one get no mark."""
    session, record = _pinned_main(keys)
    writer = keys.bill.scene.writer.id
    _record(keys, writer, KIND)
    _record(keys, writer, "claude_subscription")
    _mark_crossed(keys, session)
    for _ in range(2):
        _again(keys, session)
        assert _order(keys, session)[:3] == ("subscription", "shared", record)
    assert keys.rows("SELECT crossed FROM hub.session_access WHERE session_id = %s", session) == [(True,)]
    # a session that starts now walks the order of today
    _task, other = _desk(keys).started()
    assert _order(keys, other)[:2] == ("subscription", "own")
    _mark_crossed(keys, session)
    now = keys.hub.clock()
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, 'exhausted', %s, %s, %s, %s, %s, %s)",
        new_id(), record, now - timedelta(minutes=1), now + timedelta(hours=1), _desk(keys).org, session,
        keys.device.id, now,
    )  # fmt: skip
    _again(keys, session)
    assert _order(keys, session)[:2] == ("subscription", "own")
    assert keys.rows("SELECT crossed FROM hub.session_access WHERE session_id = %s", session) == [(False,)]
    keys.execute("UPDATE hub.access_limit SET ended_at = at WHERE access_key = %s", record)
    _again(keys, session)
    assert _order(keys, session)[:2] == ("subscription", "own")


def test_the_mark_of_a_crossed_order_opens_no_other_subscription(keys: Keys) -> None:
    """The mark holds for exactly the record of its order: with that one used up and a further one of the organization
    free the session takes the own record its owner's crossing rules name, not the further one."""
    session, record = _pinned_main(keys)
    _record(keys, keys.bill.scene.writer.id, KIND)
    programs.SECOND.shared(keys)
    _mark_crossed(keys, session)
    now = keys.hub.clock()
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, 'exhausted', %s, %s, %s, %s, %s, %s)",
        new_id(), record, now - timedelta(minutes=1), now + timedelta(hours=1), _desk(keys).org, session,
        keys.device.id, now,
    )  # fmt: skip
    _again(keys, session)
    assert _order(keys, session)[:2] == ("subscription", "own")


def test_a_used_up_organization_subscription_leaves_the_owners_own_record(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Used up by a limit the hub keeps under the record's ID (`limits.ACCESS_KEY` of a `shared` order): the own record
    serves the preferred model; without one the reviewer runs the base's model instead (ADR-1882 amendment of
    2026-12-23, reason `quota`), never another program or family for the preferred model."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    record = _org_record(keys)
    _holds_key(keys)
    now = _desk(keys).hub.clock()
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, 'exhausted', %s, %s, %s, %s, %s, %s)",
        new_id(),
        record,
        now - timedelta(minutes=1),
        now + timedelta(hours=1),
        _desk(keys).org,
        session,
        keys.device.id,
        now,
    )
    fallen = _child(keys, ops, session)
    assert keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", fallen) == [(FABLE,)]
    assert keys.rows("SELECT 1 FROM hub.session_combination WHERE session_id = %s", fallen) == []
    assert keys.rows("SELECT reason FROM hub.review2_fallback") == [("quota",)]
    # a free own subscription of the owner keeps the preferred model: the access walk takes it first
    _record(keys, keys.bill.scene.writer.id, KIND)
    served = _child(keys, ops, session)
    assert keys.rows("SELECT model_id FROM hub.session_combination WHERE session_id = %s", served) == [(ASTRA,)]
    assert _order(keys, served)[:2] == ("subscription", "own")
    assert keys.rows("SELECT count(*) FROM hub.review2_fallback") == [(1,)]


def _block(keys: Keys, record: str, session: str) -> None:
    """The provider refused the record (`401`/`403`, `limits.BLOCKED`, no known end)."""
    now = _desk(keys).hub.clock()
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, 'blocked', %s, NULL, %s, %s, %s, %s)",
        new_id(), record, now - timedelta(minutes=1), _desk(keys).org, session, keys.device.id, now,
    )  # fmt: skip


def _again(keys: Keys, session: str) -> None:
    """A new decision for the placed session (`access.decide`, the trigger of a refusal)."""
    hub = keys.hub
    with hub.pool.connection() as connection, connection.transaction():
        access.decide(
            connection,
            session,
            hub.clock(),
            trigger=access.REFUSAL,
            again=True,
            catalog=hub.config.model_catalog,
            root_key=hub.config.platform_root_key,
        )


def test_a_session_on_the_organizations_subscription_leaves_it_while_its_provider_refuses_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first program's rule for a subscription of the organization (`access.pool`): refused by its provider it
    serves no session, so one on it whose owner holds no own record has nothing to run on and looks again at the time
    of the next try (`access.HELD`) - it does not fail -, never held on the refused record (`access._holds` is the own
    record's alone). With a free own record of the family it moves there."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    record = _org_record(keys)
    _holds_key(keys)
    child = _child(keys, ops, session)
    assert _order(keys, child)[:3] == ("subscription", "shared", record)
    _block(keys, record, child)
    assert not _kept(keys, _facts(keys, child), ("subscription", "shared", record))
    _again(keys, child)
    assert _order(keys, child)[:3] == (None, None, None)
    assert _current(keys, child)[4] is not None
    assert [item["reason"] for item in _log(keys, child)[-1][8]] == [access.BLOCKED]
    _record(keys, keys.bill.scene.writer.id, KIND)
    _again(keys, child)
    assert _order(keys, child)[:2] == ("subscription", "own")


def _refuse(keys: Keys, session: str, device: str, reason: str) -> None:
    """The runner of `device` refused the session's current order (`outbox.access_refused` keeps it with the pushing
    device)."""
    seq = _current(keys, session)[0]
    refused = limits.Refused(UUID(session), seq, UUID(_desk(keys).org), UUID(device), reason)
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert limits.refuse(connection, refused, keys.hub.clock())


@pytest.mark.parametrize("reason", ["unreadable", "order_invalid"])
def test_a_refusal_by_the_runner_of_the_sessions_device_leaves_the_owners_own_record(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    """The runner of the session's device opens the organization's record (`agent_runner.model.ordered._program_org`),
    so its refusal - `unreadable` (it lost the organization's key or the record), or `order_invalid` of a runner of an
    older version - bars the record for that session, and the next decision orders the owner's own record of the
    family instead of the organization's again."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, KIND)
    record = _org_record(keys)
    _holds_key(keys)
    _crossing(keys, record)
    child = _child(keys, ops, session)
    assert _order(keys, child)[:3] == ("subscription", "shared", record)
    # the child runs on the other device, whose runner refused its order
    assert keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", child) == [(keys.issuer.id,)]
    _refuse(keys, child, keys.issuer.id, reason)
    _again(keys, child)
    assert _order(keys, child)[:2] == ("subscription", "own")


def test_a_refusal_of_the_organizations_record_by_another_device_does_not_count(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the session's own device bars the organization's record for it: a refusal kept with another device - the
    parent's device of the organization, or an unknown one - leaves the order on the organization's record."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, KIND)
    record = _org_record(keys)
    _holds_key(keys)
    _crossing(keys, record)
    child = _child(keys, ops, session)
    for device in (keys.device.id, str(new_id())):
        _refuse(keys, child, device, "unreadable")
        _again(keys, child)
        assert _order(keys, child)[:3] == ("subscription", "shared", record)


def _pinned_main(keys: Keys, *, crossing: bool = False) -> tuple[str, str]:
    """A main session of a task pinned to the second program's subscription (the workgroup's default) on the
    organization's record: the session and the record. Its owner has no own record of the family, or `crossing` lets
    the session leave the own one (`_crossing`)."""
    from agent_hub.device.features import MODEL_ACCESS_ORDER  # noqa: PLC0415

    desk = _desk(keys)
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s",
        [MODEL_ACCESS_ORDER, "agent.codex-app-server"],
        keys.device.id,
    )
    desk.online(keys.device)
    assert _put(keys, CODEX_LOGIN).status_code == 200
    record = _org_record(keys)
    _holds_key(keys)
    if crossing:
        _crossing(keys, record)
    _task, session = desk.started()
    assert _order(keys, session)[:3] == ("subscription", "shared", record)
    return session, record


def test_a_main_session_on_the_organizations_subscription_is_judged_as_one_of_the_first_program(keys: Keys) -> None:
    """ADR-1148 section 1: the order of a second-program session on its organization's subscription is `shared`, and
    the hold by urgency may hold it like one of the first program (`Subject.pooled`), by the figure of the second
    program's subscriptions (`Subject.variant`). Its decision names the source in the log, so it is a moment the
    organization's subscriptions served (`notifications.rules._SERVED` over the partial index
    `access_decision_served`): it ends a running outage of the organization, which counts both programs."""
    from agent_hub.notifications import rules  # noqa: PLC0415

    session, record = _pinned_main(keys)
    hub = keys.hub
    with hub.pool.connection() as connection:
        facts = access.facts_of(connection, session, hub.clock(), hub.config.platform_root_key)
        assert facts is not None
        reader = access.Reader(connection, facts, hub.config.model_catalog, facts.org)
        order = access.Order("subscription", access.SHARED, record)
        subject = access._subject(connection, facts, reader, None, order)
        assert (subject.depth, subject.hosted, subject.obeys) == (0, False, True)
        assert (subject.pooled, subject.variant) == (True, "openai")
        assert connection.execute(rules._SERVED, (facts.org,)).fetchone() is not None
    assert keys.rows("SELECT source, chosen FROM hub.access_decision WHERE session_id = %s ORDER BY seq", session) == [
        ("shared", record)
    ]
    assert keys.rows("SELECT source, key FROM hub.session_access WHERE session_id = %s", session) == [
        ("shared", record)
    ]


@pytest.mark.parametrize("program", ["first", "second"])
@pytest.mark.parametrize(("reason", "device"), [("missing", True), ("unreadable", True), ("token_expired", False)])
def test_a_refusal_of_the_organizations_only_subscription_is_a_reason_of_the_device(
    keys: Keys, program: str, reason: str, device: bool
) -> None:
    """The runner of the session's device refused the only subscription of the organization: the decision after it
    names no access and logs the subscription as `runner_refused`, for either agent program, so the start counts for
    the device when the reason lies with it (`health.DEVICE_ACCESS`) and not for a reason of the record."""
    from agent_hub.scheduler import health  # noqa: PLC0415

    if program == "first":
        record = _further(keys, keys.bill.scene.writer.id, 20)
        session = _session(keys)
        assert _decide(keys, session, keys.hub.clock(), applied=True) == access.Order("subscription", "shared", record)
    else:
        session, record = _pinned_main(keys)
        assert _candidates(keys, session)[record]["eligible"]  # the walk logs the record that serves it
    _refuse(keys, session, keys.device.id, reason)
    _again(keys, session)
    assert _current(keys, session)[1] is None
    found = _candidates(keys, session)
    assert {key: (item["eligible"], item["reason"]) for key, item in found.items()} == {
        record: (False, access.RUNNER_REFUSED)
    }
    with keys.hub.pool.connection() as connection:
        assert health.device_access(connection, session) is device


def test_a_record_that_is_not_released_to_the_device_is_no_refusal_of_its_runner(keys: Keys) -> None:
    """The device lost the organization's key: the record is not usable there, but no runner refused it - it is logged
    as `not_eligible`, never as `runner_refused`, and the start does not count for the device."""
    from agent_hub.scheduler import health  # noqa: PLC0415

    session, record = _pinned_main(keys)
    keys.execute("DELETE FROM hub.key_wrap WHERE scope = 'cred' AND recipient_id = %s", keys.device.id)
    _again(keys, session)
    assert _current(keys, session)[1] is None
    found = _candidates(keys, session)
    assert {key: (item["eligible"], item["reason"]) for key, item in found.items()} == {
        record: (False, access.NOT_ELIGIBLE)
    }
    with keys.hub.pool.connection() as connection:
        assert health.device_access(connection, session) is False


@pytest.mark.parametrize("logged", ["shared", None])
def test_the_session_page_says_a_session_runs_on_the_organizations_subscription(keys: Keys, logged: str | None) -> None:
    """Review 2 of #1979 at 56955b9: a log row written before the second program's orders named their source has none
    (`logged` None), yet `GET /v1/sessions/{session}` reports it as that subscription
    of the organization - `source` `shared`, `chosen` the record without a figure - and never as the owner's own
    subscription (`kind` `subscription`, `source` null, `chosen` null). The record carries its ID where the reader may
    see it (`explain.Shown`): since the amendment of 2026-12-23 the list of "My subscriptions" of every member names
    the organization's record of the second program like its first-program subscriptions (`shared.usable_by`), so the
    task's owner, a member, sees it by its ID."""
    session, record = _pinned_main(keys)
    assert keys.rows("SELECT source, chosen FROM hub.access_decision WHERE session_id = %s", session) == [
        ("shared", record)
    ]
    # the log is append-only: the newest row is the one of the hub the parameter names
    keys.execute(
        "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, wait,"
        " reason, candidates, applied, decided_at) SELECT %s, session_id, seq + 1, org_id, device_id, trigger, kind,"
        " %s, chosen, wait, reason, candidates, applied, decided_at FROM hub.access_decision WHERE session_id = %s",
        new_id(),
        logged,
        session,
    )
    response = keys.bill.scene.writer.browser.get(f"/v1/sessions/{session}")
    assert response.status_code == 200, response.text
    found = response.json()["subscriptions"]["decision"]
    assert (found["kind"], found["source"], found["wait"], found["reason"]) == ("subscription", "shared", None, None)
    assert found["chosen"] == {
        "source": "shared",
        "provider": "openai",
        "eligible": True,
        "reason": None,
        "free_percent": None,
        "measured_at": None,
        "placements": 0,
        "rank": None,
        "until": None,
        "subscription_id": record,
    }
    # no figure: it is not called the freest, and nothing else was compared
    assert (found["most_free"], found["in_flight"], found["candidates"]) == (False, False, [])


def test_a_session_on_the_organizations_subscription_is_named_where_the_reader_may_see_it(keys: Keys) -> None:
    """The record of the organization's subscription is named exactly as every other one (`explain.Shown.named`): by
    its ID for a reader who may see it - here a reader the decision of `explain.shown` names it to."""
    from agent_hub.log.platform import PlatformState  # noqa: PLC0415
    from agent_hub.models import explain  # noqa: PLC0415

    session, record = _pinned_main(keys)
    hub = keys.hub
    with pytest.MonkeyPatch.context() as patch, hub.pool.connection() as connection:
        patch.setattr(explain, "shown", lambda *_args, **_names: explain.Shown(frozenset({record}), False))
        platform: PlatformState | None = None
        found = explain.decision(connection, UUID(session), UUID(_desk(keys).org), UUID(new_id()), platform)
    assert found is not None
    assert (found["source"], found["chosen"]["subscription_id"]) == ("shared", record)


def _former_of(keys: Keys, session: str) -> tuple[dict[str, Any], list[Any]]:
    """`cause.former` of the session's current order and the details of its audit rows `session.model_switched`."""
    from agent_hub.models import moves  # noqa: PLC0415

    cause = _order(keys, session)[3]
    rows = keys.rows(
        "SELECT detail FROM hub.audit WHERE action = %s AND session_id = %s ORDER BY seq", moves.ACTION, session
    )
    return cause["former"], [row[0] for row in rows]


def _switch(former: str, to: str, cause: str, until: str | None) -> dict[str, Any]:
    return {"from_access": former, "to_access": to, "cause": cause, "until": until}


def _shown(rows: list[Any]) -> list[dict[str, Any]]:
    return [{key: row[key] for key in ("from_access", "to_access", "cause", "until")} for row in rows]


def test_leaving_a_used_up_organization_subscription_names_its_release(keys: Keys) -> None:
    """Review 2 of #1979 at 56955b9: the former access of a session pinned to the second program's family is judged by
    the candidates the decision read (`Reader.former`), never by the first program's catalog: leaving the
    organization's record used up by a limit the hub keeps under its ID writes `exhausted` with the release, in
    `cause.former` and in the audit row `session.model_switched`."""
    from agent_hub.crypto.encoding import format_time  # noqa: PLC0415

    session, record = _pinned_main(keys)
    _record(keys, keys.bill.scene.writer.id, KIND)
    now = _desk(keys).hub.clock()
    until = (now + timedelta(hours=1)).replace(microsecond=0)
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, 'exhausted', %s, %s, %s, %s, %s, %s)",
        new_id(), record, now - timedelta(minutes=1), until, _desk(keys).org, session, keys.device.id, now,
    )  # fmt: skip
    _again(keys, session)
    assert _order(keys, session)[:2] == ("subscription", "own")
    former, rows = _former_of(keys, session)
    assert former == {"access": "operator", "why": "exhausted", "until": format_time(until)}
    assert _shown(rows) == [_switch("operator", "subscription", "exhausted", format_time(until))]


def test_leaving_a_refused_organization_subscription_stays_on_the_own_one(keys: Keys) -> None:
    """The organization's record its provider refused (`REFUSED`): the session moves to its owner's free own record
    with `unusable` and no release; once the block is gone it stays there - a running session never moves back
    (ADR-081 section 4), whatever its owner's setting allows."""
    session, record = _pinned_main(keys)
    _record(keys, keys.bill.scene.writer.id, KIND)
    _block(keys, record, session)
    _again(keys, session)
    assert _order(keys, session)[:2] == ("subscription", "own")
    former, rows = _former_of(keys, session)
    assert former == {"access": "operator", "why": "unusable", "until": None}
    assert _shown(rows) == [_switch("operator", "subscription", "unusable", None)]
    # a newer fact ended the block (a readable reading of the record, `limits.ENDED_BY_READING`)
    keys.execute(
        "UPDATE hub.access_limit SET ended_at = %s, ended_by = 'reading' WHERE access_key = %s",
        _desk(keys).hub.clock(),
        record,
    )
    _crossing(keys, record)
    _again(keys, session)
    assert _order(keys, session)[:2] == ("subscription", "own")
    assert _shown(_former_of(keys, session)[1]) == _shown(rows)


def test_leaving_an_organization_subscription_that_is_gone_or_replaced(keys: Keys) -> None:
    """The organization's record the order names is gone, or replaced by a new login of the organization - another
    record ID than the order's: the session takes the new record, and the former one, which serves nobody any more
    (`access.NOT_RELEASED`), is `unusable` (the same access label, so no audit row)."""
    session, record = _pinned_main(keys)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", record)
    replaced = _org_record(keys)
    _again(keys, session)
    assert _order(keys, session)[:3] == ("subscription", "shared", replaced)
    former, rows = _former_of(keys, session)
    assert (former, rows) == ({"access": "operator", "why": "unusable", "until": None}, [])
    _record(keys, keys.bill.scene.writer.id, KIND)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", replaced)
    _again(keys, session)
    assert _order(keys, session)[:2] == ("subscription", "own")
    former, rows = _former_of(keys, session)
    assert former == {"access": "operator", "why": "unusable", "until": None}
    assert _shown(rows) == [_switch("operator", "subscription", "unusable", None)]


def test_the_former_access_of_a_further_family_follows_the_step_the_decision_read(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Reader.former` for the second program on what a decision keeps (`Reader.seen`, `Reader.candidates`): the own
    record used up with its release, used up for a time nobody knows (`probe`: no release), not usable, missing; a step
    the decision did not read; a task that read production logs (as before the read for the permitted second program's
    family, fail closed for a family outside the list); and a session of a relayed family, which no step serves."""
    from agent_hub.agents import combinations  # noqa: PLC0415
    from agent_hub.models import moves  # noqa: PLC0415

    session, record = _pinned_main(keys)
    facts = _facts(keys, session)
    later = facts.now + timedelta(hours=2)
    own, shared = ("subscription", "own", None, None, True), ("subscription", "shared", record, None, True)
    with keys.hub.pool.connection() as connection:
        reader = access.Reader(connection, facts, keys.hub.config.model_catalog, facts.org)
        assert reader.former(own) == moves.Former("subscription", moves.RELEASED)
        assert reader.former(shared) == moves.Former(access.OPERATOR, moves.RELEASED)
        reader.seen["subscription"] = access.Step(access.USED_UP, until=later)
        assert reader.former(own) == moves.Former("subscription", moves.EXHAUSTED, later)
        reader.seen["subscription"] = access.Step(access.USED_UP, until=later, probe=True)
        assert reader.former(own) == moves.Former("subscription", moves.EXHAUSTED)
        reader.seen["subscription"] = access.Step(access.UNUSABLE, until=later)
        assert reader.former(own) == moves.Former("subscription", moves.UNUSABLE)
        reader.seen["subscription"] = access.Step(access.MISSING)
        assert reader.former(own) == moves.Former("subscription", moves.REMOVED)
        reader.candidates = [access.Candidate(record, access.SHARED, None)]
        assert reader.former(shared) == moves.Former(access.OPERATOR, moves.RELEASED)
        reader.candidates = [access.Candidate(record, access.SHARED, access.USED_UP, until=later)]
        assert reader.former(shared) == moves.Former(access.OPERATOR, moves.EXHAUSTED, later)
        reader.candidates = [access.Candidate(record, access.SHARED, access.NOT_RELEASED)]
        assert reader.former(shared) == moves.Former(access.OPERATOR, moves.UNUSABLE)
        # ADR-775 section 3 as amended on 2026-12-23: the second program's family is permitted, so a task that read
        # production logs is judged by the steps as before the read; a family outside the list fails closed
        logs = access.Reader(
            connection, dataclasses.replace(facts, logs=True), keys.hub.config.model_catalog, facts.org
        )
        logs.candidates = [access.Candidate(record, access.SHARED, None)]
        assert logs.former(shared) == moves.Former(access.OPERATOR, moves.RELEASED)
        assert logs.former(own) == moves.Former("subscription", moves.RELEASED)
        monkeypatch.setattr(combinations, "LOG_PROVIDERS", frozenset({"claude"}))
        assert logs.former(shared) == moves.Former(access.OPERATOR, moves.UNUSABLE)
        assert logs.former(own) == moves.Former("subscription", moves.UNUSABLE)
        monkeypatch.undo()
        # Review 1 of #1979 at 4387a64: a session that fails whatever is free (`Facts.unavailable`: `_fixed` decides
        # before the walk reads any step, `Reader.seen` stays empty) is not released from either record -
        # a session the further program cannot run yet, still pinned, and one whose pin is not read while the feature
        # is off (`facts_of`: no combination, so not the further family's rule either)
        limited = (combinations.FEATURE_OFF, combinations.SUBAGENTS, combinations.PROFILE, combinations.RESTORE)
        cases: list[dict[str, Any]] = [{"unavailable": detail} for detail in limited]
        cases.append({"unavailable": combinations.FEATURE_OFF, "pinned": None, "family": None})
        for changed in cases:
            fixed = access.Reader(
                connection, dataclasses.replace(facts, **changed), keys.hub.config.model_catalog, facts.org
            )
            assert fixed.seen == {}
            assert fixed.former(shared) == moves.Former(access.OPERATOR, moves.UNUSABLE)
            assert fixed.former(own) == moves.Former("subscription", moves.UNUSABLE)
        # no step is of a relayed family (`access.family_of`)
        relayed = combinations.find("antigravity-cli", "google", "api_key")
        google = access.Reader(
            connection,
            dataclasses.replace(facts, pinned=relayed, family="google"),
            keys.hub.config.model_catalog,
            facts.org,
        )
        assert google.former(shared) == moves.Former(access.OPERATOR, moves.UNUSABLE)


def test_a_session_on_the_organizations_subscription_is_not_released_when_the_feature_is_switched_off(
    keys: Keys,
) -> None:
    """Review 1 of #1979 at 4387a64: the feature switched off while a session runs on the organization's record of the
    second program: the decision fails it with `combination_unavailable` and `feature_off` (`_fixed`, no step read),
    and the record it leaves is `unusable` in `cause.former` - never `released`, which the new order does not give."""
    from agent_hub.features import Switches  # noqa: PLC0415
    from agent_hub.scheduler import settings  # noqa: PLC0415

    session, _record_id = _pinned_main(keys)
    hub = keys.hub
    settings.bind(dataclasses.replace(hub.config, features=Switches("stg")))
    try:
        _again(keys, session)
    finally:
        settings.bind(hub.config)
    kind, source, key, cause = _order(keys, session)
    assert (kind, source, key) == (None, None, None)
    assert cause["former"] == {"access": "operator", "why": "unusable", "until": None}


def _org_reading(keys: Keys, *, unavailable: bool = False) -> tuple[str, str | None]:
    """The organization's reading of the second program's family, pushed by the device that holds its key (its
    measuring device, `polling.poll_owners` of an organization) as `quota` with `family` and the organization as
    owner; the device is a central executor that takes the measurement (`as_central` of the test), its announcement
    made again after it came online."""
    from agent_hub.crypto.encoding import format_time  # noqa: PLC0415
    from tests.platform.hub.models.test_program_quota import announce  # noqa: PLC0415

    body: dict[str, Any] = {
        "owner_id": _desk(keys).org,
        "family": "openai",
        "fetched_at": format_time(keys.hub.clock()),
    }
    if unavailable:
        body["unavailable"] = True
    else:
        body["windows"] = [{"window": "five_hour", "used_percent": 12, "resets_at": None, "severity": None}]
    keys.online(keys.device)
    announce(keys, keys.device)
    return keys.status("quota", body, keys.device)


def test_a_reading_of_the_organizations_subscription_ends_a_wrong_block_and_decides_again(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1979: the measuring device reads the organization's record under the family's key of the
    organization (`own:openai:<org>`), while the limits of its sessions are kept under the record's ID. A readable
    reading is applied to the record's key as well (`outbox.quota_read`): it ends a block of the record's current
    version made of one wrong `401`/`403` (`limits._works`, "A record that works again"), and the hub decides again for
    the sessions on the record (`limits.sessions_on`); a reading the usage endpoint refused (`unavailable`) ends
    nothing but decides again for the sessions that wait on the record."""
    from agent_hub.models import limits, pending  # noqa: PLC0415
    from agent_hub.usage import binding  # noqa: PLC0415
    from tests.platform.hub.models.test_program_quota import as_central  # noqa: PLC0415

    session, record = _pinned_main(keys)
    as_central(keys, monkeypatch, keys.device)
    now = keys.hub.clock()
    # the record's current version was written before the block and the reading
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", now - timedelta(hours=1), record)
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at,"
        " identity) VALUES (%s, %s, 'blocked', %s, NULL, %s, %s, %s, %s, '1')",
        new_id(), record, now - timedelta(minutes=1), _desk(keys).org, session, keys.device.id, now,
    )  # fmt: skip
    queued: list[tuple[str, list[Any]]] = []
    reported = pending.sessions

    def spy(connection: Any, effects: Any, sessions: Any, trigger: str, at: Any) -> None:
        queued.append(("reported", sorted(str(found) for found in sessions)))
        reported(connection, effects, sessions, trigger, at)

    monkeypatch.setattr(pending, "sessions", spy)
    binding.bind(keys.hub.config)
    try:
        # refused by the usage endpoint: the block stays, the sessions that wait on the record are asked again
        assert _org_reading(keys, unavailable=True) == ("ok", None)
        assert keys.rows("SELECT ended_by FROM hub.access_limit WHERE access_key = %s", record) == [(None,)]
        assert queued == [("reported", [])]
        queued.clear()
        # readable: the block of the record's current version ends by the reading, its session is decided again
        assert _org_reading(keys) == ("ok", None)
    finally:
        binding.unbind()
    assert keys.rows("SELECT ended_by FROM hub.access_limit WHERE access_key = %s", record) == [
        (limits.ENDED_BY_READING,)
    ]
    assert ("reported", [session]) in queued


def test_two_sessions_of_one_organization_read_its_record_once_in_a_pass(keys: Keys) -> None:
    """ADR-1191 section 4: a pass of `access.decide_again` reads the organization's record of the family once for
    every session of the organization pinned to the second program (`access._program_reads`, `Scope.shared`)."""
    from agent_hub.scheduler import settings  # noqa: PLC0415
    from agent_hub.sessions.effects import Effects  # noqa: PLC0415

    first, record = _pinned_main(keys)
    _task, second = _desk(keys).started()
    assert _order(keys, second)[:3] == ("subscription", "shared", record)
    reads: list[Any] = []
    real = access._program_reads

    def counted(connection: Any, scope: Any, family: str) -> Any:
        reads.append(scope.session)
        return real(connection, scope, family)

    settings.bind(keys.hub.config)
    try:
        hub = keys.hub
        with pytest.MonkeyPatch.context() as patch, hub.pool.connection() as connection:
            patch.setattr(access, "_program_reads", counted)
            with connection.transaction(force_rollback=True):
                access.decide_again(
                    connection, [UUID(first), UUID(second)], hub.clock(), trigger=access.TIMER, effects=Effects()
                )
    finally:
        settings.unbind()
    assert len(reads) == 1  # one read for the pass, although it decides both sessions


def _facts(keys: Keys, session: str) -> Any:
    hub = keys.hub
    with hub.pool.connection() as connection:
        facts = access.facts_of(connection, session, hub.clock(), hub.config.platform_root_key)
    assert facts is not None
    return facts


def _kept(keys: Keys, facts: Any, current: tuple[Any, ...]) -> bool:
    """`access._holds` of the current order `current` with an order that gives no access, for `facts`."""
    hub = keys.hub
    with hub.pool.connection() as connection:
        reader = access.Reader(connection, facts, hub.config.model_catalog, facts.org)
        return access._holds((*current, None, True, None, False), access.Order(reason=access.UNAVAILABLE), reader)


def test_the_review_decision_of_a_registration_is_asked_with_the_tasks_organization(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`register._review_decision` (check H4b) hands `review_child.decide` the task's organization, whose subscription
    of the family serves the reviewer as well, and its workgroup, whose devices decide where; another type than
    `subagent.request` asks nothing, and a call outside a registration (no kept decisions) decides every time."""
    from types import SimpleNamespace  # noqa: PLC0415

    from agent_hub.agents import review_child  # noqa: PLC0415
    from agent_hub.operations import register  # noqa: PLC0415

    asked: list[Any] = []

    def decide(_connection: Any, **kwargs: Any) -> None:
        asked.append((kwargs["org"], kwargs["wg"]))

    monkeypatch.setattr(review_child, "decide", decide)
    desk = _desk(keys)
    task = SimpleNamespace(id=new_id(), owner_id=new_id(), org_id=UUID(desk.org), wg_id=UUID(desk.wg))
    request = SimpleNamespace(type="subagent.request", operation_id=new_id(), child_profile="review", child_model=ASTRA)
    features = keys.hub.config.features
    with keys.hub.pool.connection() as connection:
        other = SimpleNamespace(type="github.comment", operation_id=new_id())
        assert register._review_decision(connection, other, task, None, features) is None  # type: ignore[arg-type]
        assert asked == []
        for _ in range(2):
            assert register._review_decision(connection, request, task, None, features) is None  # type: ignore[arg-type]
    assert asked == [(task.org_id, task.wg_id)] * 2


def test_the_organizations_subscription_serves_a_task_that_read_production_logs(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-775 section 3 as amended on 2026-12-23 holds for the organization's subscription as for the owner's own
    record: the second program's family is a permitted provider family, so the reviewer of a task that read production
    logs runs the second program on the organization's subscription, and no fallback is recorded."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    record = _org_record(keys)
    _holds_key(keys)
    desk = _desk(keys)
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id,"
        " logql, range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, %s, %s, '{app=\"api\"}', %s, %s, 100, 'backward', 'ok', 3, %s, %s)",
        new_id(), desk.org, desk.wg, task, session, desk.scene.writer.id, desk.scene.device.id,
        now - timedelta(hours=1), now, now, now,
    )  # fmt: skip
    operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    assert keys.rows("SELECT agent_program, model_id FROM hub.session_combination WHERE session_id = %s", child) == [
        (CODEX, ASTRA)
    ]
    assert keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", child) == [(ASTRA,)]
    assert keys.rows("SELECT count(*) FROM hub.review2_fallback WHERE task_id = %s", task) == [(0,)]
    assert _order(keys, child)[:3] == ("subscription", "shared", record)


def test_an_organization_holds_at_most_one_primary_record_of_the_kind(keys: Keys) -> None:
    """The unique index `credential_owner_primary`: a second primary record of the kind is refused; the check
    `credential_org_check`: an organization holds no API key of the program."""
    _org_record(keys)
    with pytest.raises(Exception, match="credential_owner_primary"):
        _org_record(keys)
    with pytest.raises(Exception, match="credential_org_check"):
        keys.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " owner_kind, created_at, is_primary) VALUES (%s, %s, 'openai_api_key', 1, 1, 'h', %s, %s, %s, 'org', %s,"
            " true)",
            new_id(), _desk(keys).org, b"ct", bytes(64), T0, T0,
        )  # fmt: skip
