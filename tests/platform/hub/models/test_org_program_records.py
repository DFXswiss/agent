"""ADR-1882, "Amendment of 2026-12-24: several subscriptions of the second program per organization", through the real
hub: an organization that holds a primary and further `openai_subscription` records runs its sessions on all of them.

The scene is the one of `test_review_child_org`: the records are rows of `hub.credential`, both devices hold the
organization's credential key, a review child runs on the other device (`keys.issuer`) and a main session on the
scene's device (`keys.device`). A device opens a further record only once its runner announced `model.program_records`
(`_announce`); without it every decision is the one an organization with a single record gets, which the unchanged
suites of the single record prove."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import combinations, review2_fallback, review_child
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import (
    CAPACITY_MOVE,
    MODEL_ACCESS_ORDER,
    PROGRAM_PERSONAL,
    PROGRAM_RECORDS,
    SUBAGENT_RETRY,
)
from agent_hub.models import access, limits
from agent_hub.scheduler import load, settings
from agent_hub.sessions import child_retry
from agent_hub.subscriptions import shared, summary, verdict
from agent_hub.usage import binding
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    T0,
    _account,
    _current,
    _decide,
    _kind,
    _log,
    _refused,
    _settings,
    org_credential,
)
from tests.platform.hub.models.test_access import _further as _persons
from tests.platform.hub.models.test_admin_private_access import (
    LIMIT,
    ON,
    _counted,
    _fillers,
    _obeying,
    _pass,
    _pinned_session,
    _program_offered,
    _program_scene,
    _reviewer_decision,
)
from tests.platform.hub.models.test_pinned import _desk, _order, _record
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions
from tests.platform.hub.models.test_review2_fallback import _linked
from tests.platform.hub.models.test_review_child import (
    ASTRA,
    CODEX,
    CODEX_RUNTIME,
    FABLE,
    _accepted,
    _attempts_of,
    _features,
    _kept_with_parent,
    _main,
)
from tests.platform.hub.models.test_review_child_org import (
    KIND,
    _again,
    _child,
    _holds_key,
    _org_record,
    _pinned_main,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.usage.support import window


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The decision reads the hub configuration it is bound to (`agent_hub.scheduler.settings`)."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _further(keys: Keys, org: str | None = None) -> str:
    """A further subscription of the second program of the organization (`is_primary` false), signed by an admin."""
    return org_credential(keys, org or _desk(keys).org, KIND)


def _announce(keys: Keys, *devices: Any) -> None:
    """The runners of `devices` keep the organization's subscriptions of the second program by their record ID."""
    for device in devices:
        keys.execute(
            "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", PROGRAM_RECORDS, device.id
        )


def _mark(
    keys: Keys,
    record: str,
    kind: str = limits.EXHAUSTED,
    until: timedelta | None = timedelta(hours=1),
    model: str | None = None,
) -> None:
    """A limit the hub keeps under the record's ID, from a minute ago until `until` from now (None: no known end);
    `model`: the model a limit of the kind `limits.REFUSED_MODEL` names."""
    now = _desk(keys).hub.clock()
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, model, at, until, org_id, session_id, device_id,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        new_id(), record, kind, model, now - timedelta(minutes=1), None if until is None else now + until,
        _desk(keys).org, new_id(), keys.device.id, now,
    )  # fmt: skip


def _reading(keys: Keys, record: str, used: float) -> None:
    """The newest reading of the record: `used` percent of its 5-hour window, its week whole."""
    now = _desk(keys).hub.clock()
    windows = [window("five_hour", used, format_time(now + timedelta(hours=2)))]
    keys.execute(
        "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
        " SELECT id, owner_id, %s::jsonb, false, %s, %s FROM hub.credential WHERE id = %s",
        json.dumps(windows), now - timedelta(minutes=5), keys.device.id, record,
    )  # fmt: skip


def _needs_login(keys: Keys, record: str, cause: str = "token_refused") -> None:
    """The measuring device reported that the record's current version needs a login: its token was refused, or its
    renewal was (`renewal_failed`, the elected device's report of a record of this kind)."""
    now = _desk(keys).hub.clock()
    keys.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
        " SELECT id, owner_id, %s, 'manual', %s, GREATEST(updated_at, %s), %s FROM hub.credential"
        " WHERE id = %s",
        cause, now, now, keys.device.id, record,
    )  # fmt: skip


def _waits(keys: Keys, session: str, record: str) -> None:
    """The session's order waits for `record` until exactly the end of its limit, moved by the session's own offset."""
    [(until,)] = keys.rows("SELECT until FROM hub.access_limit WHERE access_key = %s", record)
    wait = {"until": format_time(until + access.offset(session)), "dfx_choice": False}
    assert _current(keys, session)[1:5] == ("subscription", "shared", record, wait)


def _reasons(keys: Keys) -> list[str]:
    return [row[0] for row in keys.rows("SELECT reason FROM hub.review2_fallback ORDER BY created_at, id")]


def _model(keys: Keys, child: str) -> tuple[Any, Any]:
    """The program of the child's own combination (None: the task's program) and the model it was requested on."""
    [(program, model)] = keys.rows(
        "SELECT c.agent_program, s.requested_model FROM hub.session s"
        " LEFT JOIN hub.session_combination c ON c.session_id = s.id WHERE s.id = %s",
        child,
    )
    return program, model


def _reviewers(keys: Keys, monkeypatch: pytest.MonkeyPatch, *, announced: bool = True) -> tuple[str, Any, str, str]:
    """An accepted second program, a member's task without an own record of the family and an organization that holds
    two: `(session, operations, primary record, further record)`."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    primary, further = _org_record(keys), _further(keys)
    _holds_key(keys)
    if announced:
        _announce(keys, keys.issuer)
    return session, ops, primary, further


RETRYING = (MODEL_ACCESS_ORDER, CAPACITY_MOVE, SUBAGENT_RETRY, CODEX_RUNTIME)
"""The features of a device that takes the next attempt of a reviewer, but opens no further record."""


def _assigned_reviewer(keys: Keys, ops: Any, session: str, *, parent: bool, other: bool) -> tuple[str, str]:
    """`(task, reviewer)`: a reviewer of `session` about to start on its parent's device, so the other device, which
    refused nothing, can take its next attempt; `parent` and `other`: whether each device opens further records."""
    [(task,)] = keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)
    child = _child(keys, ops, session)
    _kept_with_parent(keys, child)
    _features(keys, keys.device, *RETRYING, *([PROGRAM_RECORDS] if parent else []))
    _features(keys, keys.issuer, *RETRYING, *([PROGRAM_RECORDS] if other else []))
    keys.bill.scene.sessions[child] = (task, _desk(keys).wg)
    _desk(keys).walk(child, "vm_assigning")
    return str(task), child


def _refused_attempt(keys: Keys, child: str, *, placed: bool = True) -> str:
    """The next attempt of `child` once its device refused it for lack of capacity, on the other device (`placed`) or
    without a device."""
    _desk(keys).transition(child, "failed", "capacity_exhausted")
    [(attempt, device)] = _attempts_of(keys, child)
    assert device == (keys.issuer.id if placed else None)
    return attempt


def _sessions(keys: Keys) -> tuple[str, str, str]:
    """A main session pinned to the second program that runs on the organization's primary record, on a device that
    opens further ones, and a further record the organization gets then: `(session, primary, further)`."""
    session, primary = _pinned_main(keys)
    _announce(keys, keys.device)
    return session, primary, _further(keys)


# --- the Review 2 reviewer ---


def test_another_members_review_2_starts_on_the_second_record_while_the_first_is_used_up(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The acceptance of the owner's order: the reviewer of a member who holds no login of the family starts on the
    organization's second subscription while its first is used up - no fallback, on the preferred model."""
    session, ops, primary, further = _reviewers(keys, monkeypatch)
    _mark(keys, primary)
    child = _child(keys, ops, session)
    assert _model(keys, child) == (CODEX, ASTRA)
    assert _order(keys, child)[:3] == ("subscription", "shared", further)
    entries = {item["session_id"]: item for item in keys.state(keys.issuer)["sessions"]}
    assert entries[child]["access"]["subscription_id"] == further
    assert _reasons(keys) == []


def test_review_2_falls_back_with_quota_only_when_every_record_is_used_up(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Used up by a limit or by its newest reading, for each record on its own; the fallback comes with the last."""
    session, ops, primary, further = _reviewers(keys, monkeypatch)
    _reading(keys, primary, 100)
    assert _model(keys, _child(keys, ops, session)) == (CODEX, ASTRA)
    _mark(keys, further)
    assert _model(keys, _child(keys, ops, session)) == (None, FABLE)
    assert _reasons(keys) == [review2_fallback.QUOTA]


@pytest.mark.parametrize("why", ["removed", "blocked", "token_refused", "renewal_failed"])
def test_a_record_that_needs_a_login_is_passed_over_for_the_other(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    session, ops, primary, further = _reviewers(keys, monkeypatch)
    if why == "removed":
        keys.execute("DELETE FROM hub.credential WHERE id = %s", primary)
    elif why == "blocked":
        _mark(keys, primary, limits.BLOCKED, None)
    else:
        _needs_login(keys, primary, why)
    child = _child(keys, ops, session)
    assert _model(keys, child) == (CODEX, ASTRA)
    assert _order(keys, child)[:3] == ("subscription", "shared", further)
    assert _reasons(keys) == []


@pytest.mark.parametrize("forged", [False, True], ids=["writer-no-admin", "forged"])
def test_a_primary_record_the_verdict_refuses_is_passed_over_for_the_further_one(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, forged: bool
) -> None:
    """The reviewer's request asks the verdict of the walk (`review_child._verified`). A primary record whose writer is
    no active admin of the organization - it left, or never was one -, or whose signature a stranger made, serves no
    session: alone it falls back with `credential`, as if the organization held none. Beside a valid further one the
    reviewer runs on that one and needs the device feature, with and without a clock."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    scene, org = keys.bill.scene, _desk(keys).org
    org_credential(keys, org, KIND, primary=True, author=scene.admin if forged else scene.reader, forged=forged)
    _holds_key(keys)
    _announce(keys, keys.issuer)

    def decided(now: datetime | None) -> Any:
        with keys.hub.pool.connection() as connection:
            return review_child.decide(
                connection,
                task_id=UUID(str(task)),
                owner=UUID(scene.writer.id),
                held=None,
                profile=review_child.PROFILE,
                model=ASTRA,
                features=keys.hub.config.features,
                org=UUID(org),
                now=now,
            )

    now = keys.hub.clock()
    for at in (now, None):
        refused = decided(at)
        assert isinstance(refused, review2_fallback.Fallback)
        assert refused.reason == review2_fallback.CREDENTIAL
    assert _model(keys, _child(keys, ops, session)) == (None, FABLE)
    assert _reasons(keys) == [review2_fallback.CREDENTIAL]
    further = _further(keys)
    for at in (now, None):
        found = decided(at)
        assert isinstance(found, combinations.Combination)
        assert found.needs == PROGRAM_RECORDS
    child = _child(keys, ops, session)
    assert _model(keys, child) == (CODEX, ASTRA)
    assert _order(keys, child)[:3] == ("subscription", "shared", further)
    assert _reasons(keys) == [review2_fallback.CREDENTIAL]


def test_every_record_needing_a_login_falls_back_with_credential(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """No subscription is there to wait for, so the reason is the one of a missing record; as soon as one of them is
    only used up, it is `quota`."""
    session, ops, primary, further = _reviewers(keys, monkeypatch)
    _needs_login(keys, primary)
    _needs_login(keys, further)
    assert _model(keys, _child(keys, ops, session)) == (None, FABLE)
    _mark(keys, _further(keys))
    assert _model(keys, _child(keys, ops, session)) == (None, FABLE)
    assert _reasons(keys) == [review2_fallback.CREDENTIAL, review2_fallback.QUOTA]


def test_the_reviewer_needs_the_feature_only_for_a_further_record(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """`Combination.needs`: nothing while the primary record serves, the feature once only a further one does - also
    without a clock, when no limit is judged and the organization holds no primary one."""
    session, _ops, primary, _further_id = _reviewers(keys, monkeypatch)
    [(task,)] = keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)

    def needs(now: datetime | None) -> str | None:
        with keys.hub.pool.connection() as connection:
            found = review_child.decide(
                connection,
                task_id=UUID(task),
                owner=UUID(keys.bill.scene.writer.id),
                held=None,
                profile=review_child.PROFILE,
                model=ASTRA,
                features=keys.hub.config.features,
                org=UUID(_desk(keys).org),
                now=now,
            )
        assert isinstance(found, combinations.Combination)
        assert found == combinations.find(CODEX, "openai", combinations.SUBSCRIPTION)
        return found.needs

    now = keys.hub.clock()
    assert (needs(now), needs(None)) == (None, None)
    _mark(keys, primary)
    assert (needs(now), needs(None)) == (PROGRAM_RECORDS, None)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", primary)
    assert (needs(now), needs(None)) == (PROGRAM_RECORDS, PROGRAM_RECORDS)


# --- the device feature ---


def test_a_further_record_is_ordered_only_to_a_device_with_the_feature(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While no device of the organization opens further records, the used-up primary one falls back with `quota`, as
    for an organization with one record. While only the parent's device does, whose older runner starts no reviewer, no
    device takes the reviewer, and the fallback says so. The other device gets it once its runner announced it."""
    session, ops, primary, further = _reviewers(keys, monkeypatch, announced=False)
    _mark(keys, primary)
    assert _model(keys, _child(keys, ops, session)) == (None, FABLE)
    _announce(keys, keys.device)
    assert _model(keys, _child(keys, ops, session)) == (None, FABLE)
    assert _reasons(keys) == [review2_fallback.QUOTA, review2_fallback.NO_DEVICE]
    _announce(keys, keys.issuer)
    child = _child(keys, ops, session)
    assert _order(keys, child)[:3] == ("subscription", "shared", further)
    assert len(_reasons(keys)) == 2


def test_the_placement_beside_the_parent_asks_for_the_feature_as_well(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same with the switch `child_anywhere` off (`placement._beside_parent`)."""
    from agent_hub.scheduler import load  # noqa: PLC0415

    monkeypatch.setattr(load, "child_anywhere", lambda: False)
    session, ops, primary, further = _reviewers(keys, monkeypatch, announced=False)
    _mark(keys, primary)
    _announce(keys, keys.device)
    assert _model(keys, _child(keys, ops, session)) == (None, FABLE)
    assert _reasons(keys) == [review2_fallback.NO_DEVICE]
    _announce(keys, keys.issuer)
    assert _order(keys, _child(keys, ops, session))[:3] == ("subscription", "shared", further)


def test_a_session_on_a_device_without_the_feature_waits_for_the_primary_record(keys: Keys) -> None:
    session, primary = _pinned_main(keys)
    _further(keys)
    _mark(keys, primary)
    _again(keys, session)
    _waits(keys, session, primary)  # never the further one, which is free
    assert [(item["key"], item["reason"]) for item in _log(keys, session)[-1][8]] == [(primary, access.USED_UP)]


@pytest.mark.parametrize("opens", [True, False])
def test_the_next_attempt_of_a_refused_reviewer_needs_the_feature_for_a_further_record(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, opens: bool
) -> None:
    """A device refuses the reviewer for lack of capacity after the primary record was used up: its next attempt goes
    only to a device that opens the further one and runs on it there; while only its parent's device does, it falls back
    with `no_device` at once instead of starting without an access. The sweep of the waiting attempts filters the same
    way."""
    session, ops, primary, further = _reviewers(keys, monkeypatch, announced=False)
    task, child = _assigned_reviewer(keys, ops, session, parent=True, other=opens)
    desk = _desk(keys)
    _mark(keys, primary)
    attempt = _refused_attempt(keys, child)
    if not opens:
        assert _model(keys, attempt) == (None, FABLE)
        assert _reasons(keys) == [review2_fallback.NO_DEVICE]
        return
    assert _model(keys, attempt) == (CODEX, ASTRA)
    assert _order(keys, attempt)[:3] == ("subscription", "shared", further)
    assert _reasons(keys) == []

    def swept() -> tuple[list[str], list[str]]:
        now = keys.hub.clock()
        with keys.hub.pool.connection() as connection:
            found = load.inputs(
                connection,
                UUID(desk.wg),
                now,
                binding.online_window(),
                owner=UUID(keys.bill.scene.writer.id),
                task=UUID(task),
            ).candidates
            waiting = child_retry.waiting(connection, attempt)
            assert waiting is not None
            off = child_retry.candidates(connection, attempt, found, now)
            on = child_retry.waiting_candidates(connection, waiting, found, now)
        assert off is not None
        return [item.device_id for item in off], [item.device_id for item in on]

    assert swept() == ([keys.issuer.id], [keys.issuer.id])
    _features(keys, keys.issuer, *RETRYING)
    assert swept() == ([], [])
    # only a login of the operator's pool is free, and the one platform device does not run the program: the other
    # device announced both features, but its walk refuses the pool, so the attempt waits instead of going there
    keys.execute("DELETE FROM hub.credential WHERE id = ANY(%s::uuid[])", [primary, further])
    _pool_beside_the_program(keys)
    assert swept() == ([], [])
    keys.bill.platform(keys.issuer)
    assert swept() == ([keys.issuer.id], [keys.issuer.id])


def _pool_beside_the_program(keys: Keys) -> str:
    """The organization has a login of the second program through the operator's pool alone. Both devices announced
    that they open such a one, but the platform device (the parent's) lacks the program and the other one is none."""
    keys.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", keys.org)
    owner = keys.bill.scene.reader.id
    _grant_operator_subscriptions(keys, owner)
    _features(keys, keys.device, *(name for name in RETRYING if name != CODEX_RUNTIME), PROGRAM_PERSONAL)
    _features(keys, keys.issuer, *RETRYING, PROGRAM_PERSONAL)
    keys.bill.platform(keys.device)
    _kind(keys, keys.issuer, "org")  # the scene made it a platform device
    return _persons(keys, owner, orgs=[], pool=True, kind=KIND)


def test_a_reviewer_falls_back_while_no_platform_device_runs_the_program_for_the_pool(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No device takes the only free login, which is no permission for every device: the request falls back at once."""
    session, ops, primary, further = _reviewers(keys, monkeypatch, announced=False)
    keys.execute("DELETE FROM hub.credential WHERE id = ANY(%s::uuid[])", [primary, further])
    pooled = _pool_beside_the_program(keys)
    assert _model(keys, _child(keys, ops, session)) == (None, FABLE)
    assert _reasons(keys) == [review2_fallback.NO_DEVICE]
    keys.bill.platform(keys.issuer)
    child = _child(keys, ops, session)
    assert _model(keys, child) == (CODEX, ASTRA)
    assert _order(keys, child)[:3] == ("subscription", "shared", pooled)


@pytest.mark.parametrize("retried", [False, True], ids=["request", "retry"])
def test_a_reviewer_goes_to_the_device_that_opens_another_holders_login(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, retried: bool
) -> None:
    """Review 2 of #3711: only the parent's device, whose older runner starts no reviewer, opens the organization's
    free primary login; the other one opens a free login a member released. The request, and the next attempt of a
    refused reviewer, run there on that one instead of falling back with `no_device`."""
    session, ops, _primary, further = _reviewers(keys, monkeypatch, announced=False)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", further)
    keys.execute("DELETE FROM hub.key_wrap WHERE scope = 'cred' AND recipient_id = %s", keys.issuer.id)
    lent = _persons(keys, keys.bill.scene.reader.id, kind=KIND)
    keys.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", PROGRAM_PERSONAL, keys.issuer.id
    )
    if retried:
        _task, refused = _assigned_reviewer(keys, ops, session, parent=False, other=False)
        _features(keys, keys.issuer, *RETRYING, PROGRAM_PERSONAL)
        child = _refused_attempt(keys, refused)
    else:
        child = _child(keys, ops, session)
        assert keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", child) == [(keys.issuer.id,)]
    assert _model(keys, child) == (CODEX, ASTRA)
    assert _order(keys, child)[:3] == ("subscription", "shared", lent)
    assert _reasons(keys) == []


@pytest.mark.parametrize(
    ("why", "reason"),
    [
        ("no device opens the free further record", review2_fallback.QUOTA),
        ("no primary record and no device opens the further one", review2_fallback.CREDENTIAL),
        ("every record is used up", review2_fallback.QUOTA),
        ("every record needs a login", review2_fallback.CREDENTIAL),
    ],
)
@pytest.mark.parametrize("held", [False, True])
def test_the_next_attempt_without_a_usable_record_falls_back_with_the_reason_of_its_access(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, why: str, reason: str, held: bool
) -> None:
    """The records changed since the reviewer's request, so its next attempt has no access: it is an ordinary child on
    the base's model at once, recorded with the reason a request would get now, and never an attempt on the preferred
    model that fails before it works. One held by the limit of refusals in a row waits for its hold the same way."""
    if held:
        monkeypatch.setattr(settings, "capacity_refusals", lambda: 1)
    session, ops, primary, further = _reviewers(keys, monkeypatch, announced=False)
    opened = why.startswith("every")
    _task, child = _assigned_reviewer(keys, ops, session, parent=opened, other=opened)
    if why.startswith("no primary"):
        keys.execute("DELETE FROM hub.credential WHERE id = %s", primary)
    elif why.endswith("login"):
        _needs_login(keys, primary)
        _needs_login(keys, further)
    else:
        _mark(keys, primary)
        if opened:
            _mark(keys, further)
    attempt = _refused_attempt(keys, child, placed=not held)
    assert _model(keys, attempt) == (None, FABLE)
    assert _reasons(keys) == [reason]
    assert _model(keys, child) == (CODEX, ASTRA)  # the refused child keeps what it was
    # the operation of the refused child is the one the fallback names
    assert keys.rows(
        "SELECT count(*) FROM hub.review2_fallback f JOIN hub.session s ON s.origin_operation_id = f.operation_id"
        " WHERE s.id = %s",
        child,
    ) == [(1,)]


def test_the_next_attempt_of_an_organization_with_one_record_falls_back_with_quota(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same rule without a further record: the only one was used up after the reviewer's request."""
    session, ops, primary, further = _reviewers(keys, monkeypatch, announced=False)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", further)
    _task, child = _assigned_reviewer(keys, ops, session, parent=False, other=False)
    _mark(keys, primary)
    assert _model(keys, _refused_attempt(keys, child)) == (None, FABLE)
    assert _reasons(keys) == [review2_fallback.QUOTA]


def test_the_next_attempt_runs_on_the_owners_api_key_once_every_record_is_used_up(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The access judged again is the one a request would get: an API key of the owner is never used up, so the attempt
    stays on the preferred model and takes that combination, not the refused child's subscription."""
    session, ops, primary, further = _reviewers(keys, monkeypatch, announced=False)
    _task, child = _assigned_reviewer(keys, ops, session, parent=True, other=True)
    _record(keys, keys.bill.scene.writer.id, "openai_api_key")
    _mark(keys, primary)
    _mark(keys, further)
    attempt = _refused_attempt(keys, child)
    assert _model(keys, attempt) == (CODEX, ASTRA)
    kinds = "SELECT access_kind FROM hub.session_combination WHERE session_id = %s"
    assert keys.rows(kinds, attempt) == [(combinations.API_KEY,)]
    assert keys.rows(kinds, child) == [(combinations.SUBSCRIPTION,)]
    assert _order(keys, attempt)[0] == combinations.API_KEY
    assert _reasons(keys) == []


def test_the_next_attempt_leaves_the_owners_api_key_once_a_record_is_usable_again(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reverse: the reviewer was refused on the owner's API key, which a request takes only while every record is
    used up. A record is free again, so the attempt runs on that subscription."""
    session, ops, primary, further = _reviewers(keys, monkeypatch, announced=False)
    _record(keys, keys.bill.scene.writer.id, "openai_api_key")
    _mark(keys, primary)
    _mark(keys, further)
    _task, child = _assigned_reviewer(keys, ops, session, parent=True, other=True)
    kinds = "SELECT access_kind FROM hub.session_combination WHERE session_id = %s"
    assert keys.rows(kinds, child) == [(combinations.API_KEY,)]
    keys.execute("UPDATE hub.access_limit SET ended_at = at WHERE access_key = %s", primary)
    attempt = _refused_attempt(keys, child)
    assert _model(keys, attempt) == (CODEX, ASTRA)
    assert keys.rows(kinds, attempt) == [(combinations.SUBSCRIPTION,)]
    assert _order(keys, attempt)[:3] == ("subscription", "shared", primary)
    assert _reasons(keys) == []


def test_the_next_attempt_of_a_reviewer_on_an_api_key_falls_back_once_the_key_is_gone(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reviewer on the owner's API key is judged again as one on a subscription is; while it waits it needs no
    further record."""
    session, ops, primary, further = _reviewers(keys, monkeypatch, announced=False)
    keys.execute("DELETE FROM hub.credential WHERE id = ANY(%s::uuid[])", [primary, further])
    _record(keys, keys.bill.scene.writer.id, "openai_api_key")
    _task, child = _assigned_reviewer(keys, ops, session, parent=True, other=True)
    with keys.hub.pool.connection() as connection:
        read = child_retry.waiting(connection, child)
        assert read is not None
        assert read.reviewer is not None
        assert read.reviewer.kind == combinations.API_KEY
        assert child_retry.needed(connection, read.reviewer, keys.hub.clock()) is None
    keys.execute("DELETE FROM hub.credential WHERE kind = 'openai_api_key'")
    assert _model(keys, _refused_attempt(keys, child)) == (None, FABLE)
    assert _reasons(keys) == [review2_fallback.CREDENTIAL]


def test_an_attempt_whose_model_has_no_fallback_keeps_its_program(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """No base prefers the reviewer's model any more: there is no model to fall back to, so the attempt keeps its
    combination and goes to a device of its program, where the access decision judges it, as before."""
    session, ops, primary, further = _reviewers(keys, monkeypatch, announced=False)
    _task, child = _assigned_reviewer(keys, ops, session, parent=True, other=True)
    _mark(keys, primary)
    _mark(keys, further)
    monkeypatch.setattr(review_child, "preferred_of", lambda _model: None)
    assert _model(keys, _refused_attempt(keys, child)) == (CODEX, ASTRA)
    assert _reasons(keys) == []


# --- the choice among the records ---


def test_a_running_session_keeps_its_record_while_it_is_usable(keys: Keys) -> None:
    """A record with more left moves no session (ADR-818 section 6), nor does a deferral; a used-up record does, and
    the session stays on the new one once the old one is free again."""
    session, primary, further = _sessions(keys)
    _reading(keys, primary, 90)
    _reading(keys, further, 5)
    _again(keys, session)
    assert _order(keys, session)[:3] == ("subscription", "shared", primary)
    _mark(keys, primary, limits.DEFERRED)
    _again(keys, session)
    assert _order(keys, session)[:3] == ("subscription", "shared", primary)
    _mark(keys, primary)
    _again(keys, session)
    assert _order(keys, session)[:3] == ("subscription", "shared", further)
    keys.execute("UPDATE hub.access_limit SET ended_at = at WHERE access_key = %s", primary)
    _again(keys, session)
    assert _order(keys, session)[:3] == ("subscription", "shared", further)


def test_a_new_session_takes_the_record_with_the_most_left(keys: Keys) -> None:
    """The first program's rule (`order_key`): the highest selection figure, shared with what is placed there; the
    decision log names every record with its reason, as for the first program's subscriptions."""
    _session, primary, further = _sessions(keys)
    _reading(keys, primary, 60)
    _reading(keys, further, 10)
    _task, session = _desk(keys).started()
    assert _order(keys, session)[:3] == ("subscription", "shared", further)
    logged = {item["key"]: item for item in _log(keys, session)[-1][8]}
    assert set(logged) == {primary, further}
    assert (logged[primary]["free"], logged[further]["free"]) == (40.0, 90.0)
    assert all(item["eligible"] and item["reason"] is None for item in logged.values())


def test_records_without_a_reading_share_the_sessions(keys: Keys) -> None:
    """The fewest placements first: the running session counts on the primary record, so the next goes to the further
    one."""
    _session, _primary, further = _sessions(keys)
    _task, session = _desk(keys).started()
    assert _order(keys, session)[:3] == ("subscription", "shared", further)


def test_a_deferred_record_is_passed_over_and_waited_for_when_nothing_else_is_free(keys: Keys) -> None:
    _session, primary, further = _sessions(keys)
    _reading(keys, primary, 5)
    _reading(keys, further, 80)
    _mark(keys, primary, limits.DEFERRED)
    _task, session = _desk(keys).started()
    assert _order(keys, session)[:3] == ("subscription", "shared", further)
    logged = {item["key"]: item["reason"] for item in _log(keys, session)[-1][8]}
    assert logged == {primary: access.DEFERRED, further: None}
    # a deferral holds for every new placement, as for the first program's subscriptions: with all of them deferred a
    # new session waits for the one whose deferral ends first
    _mark(keys, further, limits.DEFERRED, until=timedelta(hours=2))
    _task, session = _desk(keys).started()
    _waits(keys, session, primary)


def test_a_record_on_probation_takes_one_session_at_a_time(keys: Keys) -> None:
    """The primary record's block ended by a reading and nobody was answered on it since; the running session tries it,
    so a second one goes to the other record although that one has less left."""
    _session, primary, further = _sessions(keys)
    now = _desk(keys).hub.clock()
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, ended_at, ended_by, identity, org_id,"
        " session_id, device_id, created_at) VALUES (%s, %s, 'blocked', %s, NULL, %s, 'reading', '1', %s, %s, %s, %s)",
        new_id(), primary, now - timedelta(minutes=20), now - timedelta(minutes=10), _desk(keys).org, new_id(),
        keys.device.id, now,
    )  # fmt: skip
    _reading(keys, primary, 5)
    _reading(keys, further, 80)
    _task, session = _desk(keys).started()
    assert _order(keys, session)[:3] == ("subscription", "shared", further)
    logged = {item["key"]: item["reason"] for item in _log(keys, session)[-1][8]}
    assert logged == {primary: access.DEFERRED, further: None}


def test_a_session_refused_with_429_leaves_its_record_for_the_other(keys: Keys) -> None:
    """The session alone leaves the record (`limits.rate_limited`); refused on both, it waits until the first of the two
    marks ends, as a session of the first program does."""
    session, primary, further = _sessions(keys)
    now = _desk(keys).hub.clock()
    _refused(keys, session, primary, now - timedelta(seconds=30))
    _again(keys, session)
    assert _order(keys, session)[:3] == ("subscription", "shared", further)
    logged = {item["key"]: item["reason"] for item in _log(keys, session)[-1][8]}
    assert logged == {primary: access.RATE_LIMITED, further: None}
    _refused(keys, session, further, now - timedelta(seconds=20))
    _again(keys, session)
    assert _current(keys, session)[1:4] == ("subscription", "shared", primary)
    assert _current(keys, session)[4] is not None


@pytest.mark.parametrize("crossing", [False, True])
def test_with_every_record_used_up_the_session_waits_for_the_earliest_release_or_takes_the_own_login(
    keys: Keys, crossing: bool
) -> None:
    """Without an own login of its owner the session waits for the record that is free first; with one it runs on that,
    whether its owner lets it cross or not. With the own one used up as well it waits for the earliest release of the
    subscriptions it may take: with the crossing the organization's, without it the own one alone."""
    session, primary, further = _sessions(keys)
    _settings(keys, own_to_dfx=crossing)
    _mark(keys, primary, until=timedelta(hours=5))
    _mark(keys, further, until=timedelta(hours=2))
    _again(keys, session)
    _waits(keys, session, further)
    writer = keys.bill.scene.writer.id
    _record(keys, writer, KIND)
    _again(keys, session)
    assert _order(keys, session)[:2] == ("subscription", "own")
    _mark(keys, limits.own_key(writer, "openai"), until=timedelta(hours=3))
    _again(keys, session)
    if crossing:
        _waits(keys, session, further)
    else:
        assert _current(keys, session)[1:4] == ("subscription", "own", None)
        assert _current(keys, session)[4] is not None


def test_the_log_tells_a_record_that_refuses_the_model_from_a_used_up_one(keys: Keys) -> None:
    """The words of the first program (`candidates`): `refuses_model` until the refusal's time has passed, `used_up`
    once the record is used up as well."""
    session, primary, further = _sessions(keys)
    keys.execute(
        "UPDATE hub.task SET model_id = %s WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)", ASTRA, session
    )
    _mark(keys, primary, limits.REFUSED_MODEL, model=ASTRA)
    [(until,)] = keys.rows("SELECT until FROM hub.access_limit WHERE access_key = %s", primary)
    _again(keys, session)
    assert _order(keys, session)[:3] == ("subscription", "shared", further)
    logged = {item["key"]: (item["reason"], item["until"]) for item in _log(keys, session)[-1][8]}
    assert logged == {primary: (access.REFUSES_MODEL, format_time(until)), further: (None, None)}
    _mark(keys, primary)
    _mark(keys, further)
    _again(keys, session)
    assert [item["reason"] for item in _log(keys, session)[-1][8]] == [access.USED_UP, access.USED_UP]


def test_the_marks_of_the_familys_key_count_for_the_primary_record_alone(keys: Keys) -> None:
    """The measuring device reads the primary record under the family's key of the organization (`limits.own_key`)."""
    session, _primary, further = _sessions(keys)
    _mark(keys, limits.own_key(_desk(keys).org, "openai"))
    _again(keys, session)
    assert _order(keys, session)[:3] == ("subscription", "shared", further)


def test_no_record_serves_a_device_without_the_organizations_key(keys: Keys) -> None:
    session, _primary, _further_id = _sessions(keys)
    _record(keys, keys.bill.scene.writer.id, KIND)
    keys.execute("DELETE FROM hub.key_wrap WHERE scope = 'cred' AND recipient_id = %s", keys.device.id)
    _settings(keys, own_to_dfx=True)
    _again(keys, session)
    assert _order(keys, session)[:2] == ("subscription", "own")
    assert {item["reason"] for item in _log(keys, session)[-1][8]} == {access.NOT_ELIGIBLE}


# --- the views ---


def test_a_member_sees_every_record_of_the_organization(keys: Keys) -> None:
    primary, further = _org_record(keys), _further(keys)
    with keys.hub.pool.connection() as connection:
        found = shared.usable_by(connection, UUID(keys.bill.scene.reader.id), None)
    opened = {str(item.id): item.opened for item in found if item.kind == KIND}
    assert opened == {primary: True, further: False}


def test_a_list_shows_a_record_no_device_opens_as_not_usable(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The database holds the record, so "My subscriptions" and its summary list it; while no device of the
    organization runs sessions on it, it is not usable and names no release, whatever its reading says."""
    primary, further = _org_record(keys), _further(keys)
    _reading(keys, further, 20)

    def verified(_connection: Any, pairs: Any, *_args: Any, **_kinds: Any) -> dict[Any, str]:
        return {pair[0]: verdict.VERIFIED for pair in pairs}

    monkeypatch.setattr(verdict, "of_records", verified)

    def states() -> tuple[Any, Any, Any, Any]:
        response = keys.bill.scene.reader.browser.get("/v1/me/subscriptions")
        assert response.status_code == 200, response.text
        listed = {row["id"]: row for row in response.json()["shared"]}
        with keys.hub.pool.connection() as connection:
            usable = shared.usable_by(connection, UUID(keys.bill.scene.reader.id), None)
            rows = summary.shared_rows(connection, usable, keys.hub.clock(), None)
        shown = {row.key: None if row.usage is None else row.usage.state for row in rows}
        return listed[primary]["state"], listed[further]["state"], shown[primary], shown[further]

    closed = {"usable": False, "binding": "five_hour", "release": None}
    assert states() == (None, closed, None, "exhausted")
    _announce(keys, keys.device)
    assert states() == (None, {**closed, "usable": True}, None, "usable")


@pytest.mark.parametrize("named", [True, False])
def test_a_persons_released_login_is_listed_and_opened_by_a_device_that_checks_its_use(keys: Keys, named: bool) -> None:
    """Owner order of 2026-12-27: a member's further login of the second program released for the organization is listed
    to the others like one of the first program, and not usable until a device of the organization announced that it
    opens such a record under its sealed use (`model.program_personal`); one released for another organization is
    listed to nobody here."""
    record, writer, reader = new_id(), keys.bill.scene.writer.id, keys.bill.scene.reader.id
    org = _desk(keys).org
    keys.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " owner_kind, created_at, is_primary) VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, %s, 'user', %s, false)",
        record, writer, KIND, b"ct", bytes(64), T0, T0,
    )  # fmt: skip
    keys.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, false, %s, %s)",
        record, writer, json.dumps([org if named else new_id()]), T0,
    )  # fmt: skip
    seen(keys.hub)

    def listed(user: str) -> dict[str, tuple[str | None, bool]]:
        with keys.hub.pool.connection() as connection:
            found = shared.usable_by(connection, UUID(user), None)
        return {str(item.id): (item.kind, item.opened) for item in found if item.kind == KIND}

    expected = {record: (KIND, False)} if named else {}
    assert (listed(reader), listed(writer)) == (expected, {})
    _announce(keys, keys.device)  # keeping the organization's records by ID opens no person's
    assert listed(reader) == expected
    keys.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", PROGRAM_PERSONAL, keys.device.id
    )
    assert listed(reader) == ({record: (KIND, True)} if named else {})


def test_a_record_whose_use_was_taken_back_serves_nobody(keys: Keys) -> None:
    """The release rule of the first program holds for the organization's logins of the second one: with the empty use a
    record is measured only - listed to nobody and in no decision, the primary one too, whatever a device opens."""
    session, primary, further = _sessions(keys)
    org = _desk(keys).org
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", primary)
    _again(keys, session)
    assert _order(keys, session)[:3] == ("subscription", "shared", further)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", further)
    _again(keys, session)
    assert _current(keys, session)[3] not in (primary, further)
    with keys.hub.pool.connection() as connection:
        found = shared.usable_by(connection, UUID(keys.bill.scene.reader.id), None)
        assert [item for item in found if item.kind == KIND] == []
        assert shared.org_further(connection, org, KIND) == ()
        assert access.org_record(connection, UUID(org), KIND) is None
    assert not _program_offered(keys, org)


def test_both_readers_of_the_use_ask_the_same_question() -> None:
    """`review2_fallback` holds its own copy of the rule, since `shared` imports what reaches that package."""
    assert review2_fallback.SERVES_OWNER == shared.SERVES_OWNER


def test_a_task_with_a_further_record_alone_starts_the_preferred_model_only_once_a_device_opens_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the hub names before a reviewer is asked for (`review2_fallback`: the device state, the tasks and the pull
    requests) is what the request then decides, with and without a device that opens the record."""
    session, ops, primary, _further_id = _reviewers(keys, monkeypatch, announced=False)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", primary)
    [(task,)] = keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)
    repo = _linked(keys, task)

    def named() -> tuple[Any, Any, Any]:
        with keys.hub.pool.connection() as connection:
            return (
                review2_fallback.task_models(connection, [task]),
                review2_fallback.of_tasks_and_models(connection, [task])[1],
                review2_fallback.unstartable_pulls(connection, [(repo, 7)]),
            )

    assert named() == ({task: {ASTRA: FABLE}}, {task: {ASTRA: FABLE}}, {(repo, 7): FABLE})
    assert _model(keys, _child(keys, ops, session)) == (None, FABLE)
    assert _reasons(keys) == [review2_fallback.CREDENTIAL]
    _announce(keys, keys.issuer)
    assert named() == ({}, {}, {})
    assert _model(keys, _child(keys, ops, session)) == (CODEX, ASTRA)


@pytest.mark.parametrize("pool", [False, True], ids=["named", "pool"])
def test_a_task_with_a_released_record_alone_starts_the_preferred_model_only_once_a_device_opens_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, pool: bool
) -> None:
    """The same for a record a person released for the organization, by name or through the operator's pool, which
    serves on a platform device alone: the hub names the base's model exactly while the request falls back, also for a
    record the hub does not verify."""
    session, ops, primary, further = _reviewers(keys, monkeypatch, announced=False)
    _kind(keys, keys.issuer, "org")  # the scene made it a platform device
    keys.execute("DELETE FROM hub.credential WHERE id = ANY(%s::uuid[])", [primary, further])
    keys.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", keys.org)
    [(task,)] = keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)
    repo, owner = _linked(keys, task), keys.bill.scene.reader.id
    _grant_operator_subscriptions(keys, owner)

    def lent(*, forged: bool = False) -> str:
        return _persons(keys, owner, orgs=[] if pool else None, pool=pool, kind=KIND, forged=forged)

    def named() -> tuple[Any, Any, Any]:
        with keys.hub.pool.connection() as connection:
            return (
                review2_fallback.task_models(connection, [task]),
                review2_fallback.of_tasks_and_models(connection, [task])[1],
                review2_fallback.unstartable_pulls(connection, [(repo, 7)]),
            )

    base = ({task: {ASTRA: FABLE}}, {task: {ASTRA: FABLE}}, {(repo, 7): FABLE})
    record = lent()
    assert named() == base
    keys.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", PROGRAM_PERSONAL, keys.issuer.id
    )
    if pool:
        _kind(keys, keys.issuer, "org")
        assert named() == base
        assert _model(keys, _child(keys, ops, session)) == (None, FABLE)
        keys.bill.platform(keys.issuer)
    assert named() == ({}, {}, {})
    child = _child(keys, ops, session)
    assert _model(keys, child) == (CODEX, ASTRA)
    assert _order(keys, child)[:3] == ("subscription", "shared", record)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", record)
    lent(forged=True)
    assert named() == base


def test_the_reviewer_keeps_an_own_login_while_no_device_opens_the_organizations_further_one(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The own login of an account the organization holds as a further record serves the reviewer until a device opens
    that record (`opening.yields_in`): skipped before, the request fell back although it could start."""
    session, ops, primary, further = _reviewers(keys, monkeypatch, announced=False)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", primary)
    writer = keys.bill.scene.writer.id
    _record(keys, writer, KIND)
    [(own,)] = keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = %s", writer, KIND)
    _account(keys, own, further)
    child = _child(keys, ops, session)
    assert _model(keys, child) == (CODEX, ASTRA)
    assert _order(keys, child)[:3] == ("subscription", "own", None)
    _announce(keys, keys.issuer)
    child = _child(keys, ops, session)
    assert _model(keys, child) == (CODEX, ASTRA)
    assert _order(keys, child)[:3] == ("subscription", "shared", further)
    assert _reasons(keys) == []


def test_the_reviewer_keeps_an_own_login_while_no_device_opens_the_releasing_members_credentials(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3707: every device announced the feature, but none holds the key of the member who released the
    record of the same account."""
    session, ops, primary, further = _reviewers(keys, monkeypatch, announced=False)
    keys.execute("DELETE FROM hub.credential WHERE id = ANY(%s::uuid[])", [primary, further])
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    _record(keys, writer, KIND)
    [(own,)] = keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = %s", writer, KIND)
    _account(keys, own, _persons(keys, reader, kind=KIND))
    for device in (keys.device, keys.issuer):
        keys.execute(
            "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", PROGRAM_PERSONAL, device.id
        )
    keys.execute("UPDATE hub.org_member SET consented = false WHERE principal_id = %s", reader)
    child = _child(keys, ops, session)
    assert _model(keys, child) == (CODEX, ASTRA)
    assert _order(keys, child)[:3] == ("subscription", "own", None)
    assert _reasons(keys) == []


def test_a_reviewer_on_the_operators_pool_never_goes_to_a_device_that_is_no_platform_device(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3707: both devices announced the feature, but only the parent's is a platform device, where a
    reviewer never starts. It falls back at once instead of starting on the other one, whose walk refuses the pool."""
    session, ops, primary, further = _reviewers(keys, monkeypatch, announced=False)
    keys.execute("DELETE FROM hub.credential WHERE id = ANY(%s::uuid[])", [primary, further])
    keys.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", keys.org)
    owner = keys.bill.scene.reader.id
    _grant_operator_subscriptions(keys, owner)
    pooled = _persons(keys, owner, orgs=[], pool=True, kind=KIND)
    for device in (keys.device, keys.issuer):
        keys.execute(
            "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", PROGRAM_PERSONAL, device.id
        )
    keys.bill.platform(keys.device)
    _kind(keys, keys.issuer, "org")  # the scene made it a platform device
    assert _model(keys, _child(keys, ops, session)) == (None, FABLE)
    assert _reasons(keys) == [review2_fallback.NO_DEVICE]
    keys.bill.platform(keys.issuer)
    child = _child(keys, ops, session)
    assert _model(keys, child) == (CODEX, ASTRA)
    assert _order(keys, child)[:3] == ("subscription", "shared", pooled)


def test_the_model_picker_offers_a_further_record_once_a_device_opens_it(keys: Keys) -> None:
    org = _desk(keys).org
    _further(keys)
    assert not _program_offered(keys, org)
    _announce(keys, keys.device)
    assert _program_offered(keys, org)


# --- an admin's private organization (ADR-1907) ---


def test_a_further_record_of_an_admins_organization_serves_the_private_one(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1907: the private organization reaches every record of the organizations it is served for - its sessions, its
    reviewer and its model picker - and still those alone that a device of it opens."""
    _accepted(monkeypatch, accepted=True)
    private, primary, session = _program_scene(keys)
    further = _further(keys, keys.org)
    _mark_at(keys, primary)
    assert isinstance(_reviewer_decision(keys, private, session, ON), review2_fallback.Fallback)
    _announce(keys, keys.device)
    assert _decide(keys, session, T0) == access.Order("subscription", access.SHARED, further)
    found = _reviewer_decision(keys, private, session, ON)
    assert isinstance(found, combinations.Combination)
    assert found.needs == PROGRAM_RECORDS
    keys.execute("DELETE FROM hub.credential WHERE id = %s", primary)
    assert _program_offered(keys, private)
    assert isinstance(_reviewer_decision(keys, private, session, ON), combinations.Combination)


def _mark_at(keys: Keys, record: str) -> None:
    """`_mark` around `T0`, the time the decisions of the private organization's scene are made at."""
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, 'exhausted', %s, %s, %s, %s, %s, %s)",
        new_id(), record, T0 - timedelta(minutes=1), T0 + timedelta(hours=1), keys.org, new_id(), keys.device.id, T0,
    )  # fmt: skip


def test_a_pass_reads_the_records_of_an_admins_organization_once(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two sessions of the private organization in one pass of `decide_again`: the further records are read once and the
    two locks taken once, and the second session counts the first one's placement."""
    private, primary, first = _program_scene(keys)
    further = _further(keys, keys.org)
    _obeying(keys)  # only an order a runner carries out is a placement that counts
    _announce(keys, keys.device)
    second = _pinned_session(keys, org_id=private)
    read: list[str] = []
    real_admin, real_org = shared.admin_further, shared.org_further

    def admin_further(*args: Any) -> Any:
        read.append("admin")
        return real_admin(*args)

    def org_further(*args: Any) -> Any:
        read.append("org")
        return real_org(*args)

    monkeypatch.setattr(shared, "admin_further", admin_further)
    monkeypatch.setattr(shared, "org_further", org_further)
    _pass(keys, [first, second])
    assert sorted(read) == ["admin", "org"]
    assert {_current(keys, session)[3] for session in (first, second)} == {primary, further}


def test_the_further_records_count_toward_the_volume_bound(keys: Keys) -> None:
    """ADR-1907 section 7a: 180 candidates with the further record serve the private organization, one more withholds
    every record of the organization, its further ones too."""
    private, _primary, session = _program_scene(keys)
    further = _further(keys, keys.org)
    _announce(keys, keys.device)
    _fillers(keys, LIMIT - 3)  # with the reader's release and the two records of the second program 180
    assert _counted(keys, private) == LIMIT
    order = _decide(keys, session, T0)
    assert order is not None
    assert order.source == access.SHARED
    _further(keys, keys.org)
    assert _counted(keys, private) == LIMIT + 1
    order = _decide(keys, session, T0 + timedelta(seconds=1))
    assert not (order is not None and order.source == access.SHARED), order
    with keys.hub.pool.connection() as connection:
        assert shared.admin_further(connection, private, [keys.org], KIND) == {}
        assert shared.admin_further(connection, private, [], KIND) == {}
        assert UUID(further) in shared.org_further(connection, keys.org, KIND)
