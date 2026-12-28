"""ADR-1882: several subscriptions of the second program of one organization, each refused by the runner of the session's
device, in the decision log of the access decision (`agent_hub.models.access._program_order`), through the real hub."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.models import access, limits
from agent_hub.scheduler import health, settings
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current, _log
from tests.platform.hub.models.test_org_program_records import _further, _reading, _sessions
from tests.platform.hub.models.test_pinned import _desk, _order
from tests.platform.hub.models.test_review_child_org import _again, _refuse


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The decision reads the hub configuration it is bound to (`agent_hub.scheduler.settings`)."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def test_each_of_several_refused_subscriptions_is_logged_once_with_the_values_of_its_ranking(keys: Keys) -> None:
    """The runner of the session's device refused every subscription of the organization, one order after the other, and
    none is free. `_ranked_steps` logs each with its figure, the time of its reading and its placements, and the entry
    `_program_order` makes for an organization's only record is added to none of them. The raw list of the log is read,
    because a second entry of a record would disappear in one keyed by the record."""
    session, first, second = _sessions(keys)
    third = _further(keys)
    _reading(keys, first, 60)
    _reading(keys, second, 10)
    # another session runs on the subscription with the most left: a placement only the ranking counts
    _task, other = _desk(keys).started()
    assert _order(keys, other)[:3] == ("subscription", "shared", second)
    refused = []
    for _ in range(3):
        refused.append(_current(keys, session)[3])
        _refuse(keys, session, keys.device.id, "unreadable")
        _again(keys, session)
    assert refused == [first, second, third]
    assert _current(keys, session)[1] is None

    until = dict(keys.rows("SELECT access_key, until FROM hub.access_limit WHERE kind = %s", limits.RUNNER_REFUSED))
    read = dict(keys.rows("SELECT credential_id::text, fetched_at FROM hub.subscription_quota"))
    ranking = {first: (40.0, 0), second: (90.0, 1), third: (None, 0)}
    assert _log(keys, session)[-1][8] == [
        {
            "key": record,
            "source": access.SHARED,
            "eligible": False,
            "reason": access.RUNNER_REFUSED,
            "free": ranking[record][0],
            "measured_at": format_time(read[record]) if record in read else None,
            "placements": ranking[record][1],
            "rank": ranking[record][0],
            "until": format_time(until[record]),
        }
        for record in sorted(refused)
    ]
    with keys.hub.pool.connection() as connection:
        assert health.device_access(connection, session)
