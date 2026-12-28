"""U-HUB-models (ADR-1191 section 4, rule E-87): a pass of `access.decide_again` reads what no decision writes once for
all its sessions - the organization's further subscriptions with their limits, needs and readings, the owners a device
may open, an owner's own record and duplicate account, the limits and the records on probation of the same keys - and
decides exactly as one pass per session; each of these reads covers every subscription in one statement."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub.credentials.eligibility import eligible_owners, is_eligible
from agent_hub.models import access
from agent_hub.scheduler import settings
from agent_hub.sessions.effects import Effects
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import OPUS, _decide, _further, _session
from tests.platform.kind_cases import each_kind

API_KEY = "anthropic_api_key"


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration of the decisions, bound for each test."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _placed(keys: Keys) -> UUID:
    """A session that runs `OPUS` on the scene's device, decided now and carried out by its runner."""
    session = _session(keys, None, model_id=OPUS)
    assert _decide(keys, session, keys.hub.clock(), applied=True) is not None
    return UUID(session)


def test_one_pass_decides_as_one_pass_per_session_and_reads_the_subscriptions_once(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = sorted(_placed(keys) for _ in range(3))
    for _ in range(4):  # further subscriptions of the organization: the decisions are made again with them
        _further(keys, keys.bill.scene.reader.id, 20)
    now = keys.hub.clock()
    reads: list[Any] = []
    original = access._org_reads

    def counted(connection: Any, scope: access.Scope) -> access.OrgReads:
        reads.append(scope.session)
        return original(connection, scope)

    monkeypatch.setattr(access, "_org_reads", counted)

    def decided(passes: list[list[UUID]]) -> dict[str, dict[str, Any]]:
        """The orders after `passes`, each a call of `decide_again` - all of it rolled back."""
        reads.clear()
        with keys.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
            for group in passes:
                access.decide_again(connection, group, now, trigger=access.TIMER, effects=Effects(), notices=[])
            return access.orders(connection, sessions)

    together = decided([sessions])
    read_together = len(reads)
    apart = decided([[session] for session in sessions])
    assert together == apart
    assert set(together) == {str(session) for session in sessions}
    # one read of the organization's subscriptions for the pass, one per pass when each session has its own
    assert (read_together, len(reads)) == (1, len(sessions))


def test_the_owners_a_device_may_open_are_those_it_is_eligible_for(keys: Keys) -> None:
    owners = [keys.bill.scene.writer.id, keys.bill.scene.reader.id, str(uuid4())]
    device = keys.device.id
    with keys.hub.pool.connection() as connection:
        found = eligible_owners(connection, device, owners)
        assert found == {UUID(owner) for owner in owners if is_eligible(connection, device, owner)}
        assert found  # the scene's device holds the key of its owner
        assert eligible_owners(connection, device, []) == set()


@each_kind()
def test_a_pass_answers_an_owners_record_from_what_it_read(keys: Keys, subscription_kind: str) -> None:
    """The API key by whether there is one, a subscription by the records that serve the owner's own sessions."""
    owner = UUID(keys.bill.scene.writer.id)
    kept: dict[Any, Any] = {}
    with keys.hub.pool.connection() as connection:
        first = access.has_record(connection, owner, API_KEY, kept)
        assert kept == {("record", owner, API_KEY): first}
        # the pass reads it no more: what it kept is the answer
        kept[("record", owner, API_KEY)] = not first
        assert access.has_record(connection, owner, API_KEY, kept) is (not first)
        assert access.has_record(connection, owner, API_KEY) is first
        records = access.own_records(connection, owner, subscription_kind)
        assert access.has_record(connection, owner, subscription_kind, kept) is bool(records)
        kept[("own_records", owner, subscription_kind)] = [] if records else [uuid4()]
        assert access.has_record(connection, owner, subscription_kind, kept) is (not records)


@each_kind()
def test_a_pass_answers_an_organizations_records_from_what_it_read(keys: Keys, subscription_kind: str) -> None:
    """`access.own_records` (ADR-1882 as amended): within a pass the organization's records of a kind are read once and
    then answered from what the pass kept, also when it has none; without a pass they are read every time."""
    org = UUID(keys.org)
    kept: dict[Any, Any] = {}
    with keys.hub.pool.connection() as connection:
        assert access.own_records(connection, org, subscription_kind, kept) == []
        assert kept == {("own_records", org, subscription_kind): []}
        held = [uuid4()]
        kept[("own_records", org, subscription_kind)] = held  # the pass reads it no more: what it kept is the answer
        assert access.own_records(connection, org, subscription_kind, kept) == held
        assert access.own_records(connection, org, subscription_kind) == []


def test_a_pass_that_fails_keeps_nothing_it_read(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    session = _placed(keys)
    verified = access.platform_once(keys.hub.config.platform_root_key)

    def failing(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("decision failed")

    monkeypatch.setattr(access, "decide", failing)
    with pytest.raises(RuntimeError), keys.hub.pool.connection() as connection, connection.transaction():
        access.decide_again(
            connection, [session], keys.hub.clock(), trigger=access.TIMER, effects=None, verified=verified
        )
    assert verified.shared is None
