"""U-HUB-models (ADR-3361): the access decision looked at before its placement takes any lock (`access.look_ahead`) and
what the decision under the locks takes from it (`access._taken`): the organization's subscriptions only while no list
of them moved, the drafts and figures made from them only for the same device and the same limits. Whatever is taken,
the decision is the one it makes without a look."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.models import access, candidate_rows, limits
from agent_hub.scheduler import reschedule, settings
from tests.platform.hub.models.candidate_support import key_of, owners, seed
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _candidates, _limit, _settings
from tests.platform.hub.models.test_pinned import _desk, _obeying
from tests.platform.hub.models.test_subscription_summary_org import _platform as platform_log


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """How often the organization's subscriptions are read (`_org_reads`) and drafts made of them (`released_owners`,
    asked once per set of drafts)."""
    found: Counter[str] = Counter()
    real_reads, real_owners = access._org_reads, access.released_owners

    def org_reads(*args: Any) -> Any:
        found["lists"] += 1
        return real_reads(*args)

    def released_owners(*args: Any) -> Any:
        found["drafts"] += 1
        return real_owners(*args)

    monkeypatch.setattr(access, "_org_reads", org_reads)
    monkeypatch.setattr(access, "released_owners", released_owners)
    return found


def _scope(keys: Keys, *, device: str | None = None, **columns: Any) -> access.Scope:
    return access.Scope(
        UUID(uuid7()), UUID(keys.org), UUID(device or keys.device.id), None, None, keys.hub.clock(), **columns
    )


def _look(keys: Keys) -> access.Ahead:
    """The reads a look at the scene's device keeps."""
    kept: dict[Any, Any] = {}
    scope = _scope(keys, shared=kept)
    with transaction(keys.hub.pool) as connection:
        access.candidates(connection, scope)
    return access.Ahead(scope.now, kept)


def _found(keys: Keys, ahead: access.Ahead | None, device: str | None = None) -> list[access.Candidate]:
    with transaction(keys.hub.pool) as connection:
        return access.candidates(connection, _scope(keys, device=device, ahead=ahead))


def test_the_decision_takes_the_lists_the_drafts_and_the_figures_of_the_look(
    keys: Keys, reads: Counter[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    records = seed(keys, owners(keys, 2), 4)
    ahead = _look(keys)
    keys.hub.clock.advance(1)
    expected = _found(keys, None)
    assert {item.key for item in expected if item.reason is None} == {str(record) for record in records}
    reads.clear()
    figures: list[Any] = []
    real = access.product

    def product(*args: Any, **options: Any) -> float | None:
        figures.append(args)
        return real(*args, **options)

    monkeypatch.setattr(access, "product", product)
    assert _found(keys, ahead) == expected
    assert reads == {}
    assert figures == []


def test_a_limit_met_since_the_look_excludes_its_subscription(keys: Keys, reads: Counter[str]) -> None:
    """Another session may meet a limit between the look and the locks: the limits are read again, and the drafts are
    made anew from the lists of the look."""
    records = seed(keys, owners(keys, 1), 3)
    ahead = _look(keys)
    until = keys.hub.clock() + timedelta(hours=1)
    _limit(keys, str(records[0]), limits.EXHAUSTED, uuid7(), at=keys.hub.clock(), until=until)
    reads.clear()
    found = {item.key: item.reason for item in _found(keys, ahead)}
    assert reads == {"drafts": 1}
    assert found == {str(records[0]): access.USED_UP, str(records[1]): None, str(records[2]): None}


def test_a_list_that_moved_since_the_look_is_read_again(keys: Keys, reads: Counter[str]) -> None:
    """A release withdrawn, or added, after the look: nothing of the look is taken."""
    holders = owners(keys, 1)
    records = seed(keys, holders, 3)
    ahead = _look(keys)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", records[0])
    reads.clear()
    assert {item.key for item in _found(keys, ahead)} == {str(records[1]), str(records[2])}
    assert reads == {"lists": 1, "drafts": 1}
    ahead = _look(keys)
    [added] = seed(keys, holders, 1)
    reads.clear()
    assert str(added) in {item.key for item in _found(keys, ahead)}
    assert reads == {"lists": 1, "drafts": 1}


def test_a_look_at_another_device_gives_the_lists_alone(keys: Keys, reads: Counter[str]) -> None:
    """Which records a device opens is the device's: the drafts of another one are never taken."""
    seed(keys, owners(keys, 1), 3)
    ahead = _look(keys)
    stranger = uuid7()
    expected = _found(keys, None, stranger)
    assert {item.reason for item in expected} == {access.NOT_ELIGIBLE}
    reads.clear()
    assert _found(keys, ahead, stranger) == expected
    assert reads == {"drafts": 1}


def test_a_look_that_read_no_prepared_list_is_not_taken(keys: Keys, reads: Counter[str]) -> None:
    """Without the hub's key nothing is read from a list, so nothing tells whether it moved; and a look at another
    organization holds nothing of this one."""
    seed(keys, owners(keys, 1), 2)
    settings.unbind()
    ahead = _look(keys)
    reads.clear()
    assert len(_found(keys, ahead)) == 2
    assert reads == {"lists": 1, "drafts": 1}
    reads.clear()
    assert len(_found(keys, access.Ahead(ahead.now, {}))) == 2
    assert reads == {"lists": 1, "drafts": 1}


# --- the versions of the lists ---


def _versions(keys: Keys, *orgs: UUID, platform: bool = False) -> candidate_rows.Versions:
    with transaction(keys.hub.pool) as connection:
        return candidate_rows.versions_now(connection, orgs, platform=platform)


def test_the_versions_now_are_the_ones_the_read_took(keys: Keys) -> None:
    """In both modes `versions_now` gives what `read` and `admin_read` keep, until a use or the organization's log
    moves; an organization that does not exist has none."""
    org, key = UUID(keys.org), key_of(keys)
    records = seed(keys, owners(keys, 1), 3)
    state = platform_log(keys, operators=(), granted=False)
    with transaction(keys.hub.pool) as connection:
        now = keys.hub.clock()
        plain = candidate_rows.read(connection, org, None, now, key).versions
        assert candidate_rows.admin_read(connection, org, None, now, key, admin=()).versions == plain
        platform = candidate_rows.read(connection, org, state, now, key).versions
    assert set(plain) == {org}
    assert _versions(keys, org, UUID(uuid7())) == plain
    assert _versions(keys, org, platform=True) == platform != plain
    keys.execute("UPDATE hub.org SET log_head_seq = log_head_seq + 1 WHERE id = %s", keys.org)
    moved = _versions(keys, org)
    assert moved != plain
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", records[0])
    assert _versions(keys, org) != moved


# --- a waiting session ---


def _waiting(keys: Keys) -> str:
    """A main session that waits for a device, and the scene's device online again."""
    desk = _desk(keys)
    _settings(keys, "subscription")
    desk.offline(keys.device)
    desk.offline(keys.issuer)
    _task, session = desk.started()
    _obeying(keys)
    return session


def test_a_look_takes_no_lock_and_records_nothing(keys: Keys) -> None:
    records = seed(keys, owners(keys, 1), 3)
    session = _waiting(keys)
    with transaction(keys.hub.pool) as connection:
        ahead = access.look_ahead(connection, session, UUID(keys.device.id), keys.hub.clock())
        held = "SELECT count(*) FROM pg_catalog.pg_locks WHERE pid = pg_backend_pid() AND locktype = 'advisory'"
        assert connection.execute(held).fetchone() == (0,)
    assert ahead is not None
    [drafts] = [value for key, value in ahead.shared.items() if key[0] == "drafts"]
    assert {draft.key for draft in drafts} == {str(record) for record in records}
    assert keys.rows("SELECT count(*) FROM hub.access_decision WHERE session_id = %s", session) == [(0,)]
    assert keys.rows("SELECT device_id FROM hub.session WHERE id = %s", session) == [(None,)]


def test_there_is_no_look_for_a_session_that_is_gone_or_before_the_settings_are_bound(keys: Keys) -> None:
    session = _waiting(keys)
    device, now = UUID(keys.device.id), keys.hub.clock()
    with transaction(keys.hub.pool) as connection:
        assert access.look_ahead(connection, uuid7(), device, now) is None
        settings.unbind()
        assert access.look_ahead(connection, session, device, now) is None


def test_the_worker_reads_the_subscriptions_once_and_before_its_locks(
    keys: Keys, reads: Counter[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The placement of a waiting session end to end: the lists are read and the drafts made once, by the look; the
    decision under the locks takes both and logs every candidate."""
    records = seed(keys, owners(keys, 1), 3)
    session = _waiting(keys)
    taken: list[bool] = []
    real = access._taken

    def spied(*args: Any) -> Any:
        found = real(*args)
        taken.append(found is not None)
        return found

    monkeypatch.setattr(access, "_taken", spied)
    reads.clear()
    assert reschedule.reschedule(keys.hub.app.state.hub, [UUID(_desk(keys).wg)]) == 1
    assert taken == [False, True]  # the look has no look before it; the decision takes the look's
    assert reads == {"lists": 1, "drafts": 1}
    logged = _candidates(keys, session)
    assert {key for key, item in logged.items() if item["eligible"]} == {str(record) for record in records}
