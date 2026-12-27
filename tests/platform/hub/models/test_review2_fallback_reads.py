"""ADR-1191, V33 of the hub call inventory: the registration of a reviewer that falls back reads each row it decides on
once.

Its time is the sum of its round trips to the database - no statement of it is slow -, and it asked for the same rows
again and again: the task's pin and model, the row of the parent's device, the profiles, and for the reason `no_device`
every input of the scheduler a second time, because the reviewer is placed first and the ordinary child after it. What a
placement must see under the placement lock is still read for each placement."""

from __future__ import annotations

from collections import Counter
from typing import Any

import psycopg
import pytest

from agent_hub.agents import pinning, review2_fallback
from agent_hub.device import row as device_row
from agent_hub.device.features import MODEL_ACCESS_ORDER
from agent_hub.profiles import store as profiles
from agent_hub.scheduler import load, occupancy
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_review2_fallback import _cause, _fallbacks
from tests.platform.hub.models.test_review_child import (
    ASTRA,
    CODEX_RUNTIME,
    FABLE,
    _accepted,
    _features,
    _main,
    _review,
)

_DEVICE_READS = ("FROM hub.device WHERE id = %s", "FROM hub.device d WHERE d.id = %s")
"""Every form of a read of one device's row (`agent_hub.device`)."""


def _registered(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, reason: str, *, other: tuple[str, ...] | None = None
) -> list[str]:
    """The statements of the registration of a reviewer that falls back for `reason`; `other` the features of the
    device that is not the parent's, in place of those of the scene."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _cause(keys, ops, task, session, reason)
    if other is not None:
        _features(keys, keys.issuer, *other)
    found: list[str] = []
    real = psycopg.Connection.execute

    def execute(self: Any, query: Any, params: Any = None, **kwargs: Any) -> Any:
        found.append(str(query))
        return real(self, query, params, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(psycopg.Connection, "execute", execute)
        operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    assert keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", child) == [(FABLE,)]
    assert _fallbacks(keys, task)[-1][-1] == reason
    # only the registration: from its operation row to the frame of the operation it answers with
    first = next(index for index, query in enumerate(found) if query.startswith("INSERT INTO hub.operation "))
    last = max(index for index, query in enumerate(found) if "FROM hub.operation WHERE id = %s" in query)
    return found[first : last + 1]


@pytest.mark.parametrize("reason", [review2_fallback.QUOTA, review2_fallback.NO_DEVICE])
def test_the_registration_reads_the_rows_of_its_decision_once(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    found = _registered(keys, monkeypatch, reason)
    reads = Counter(found)
    scheduler = load.candidates_sql(by_free=load.free_placement())
    once = (pinning.PINNED, load.TASK_MODEL_SQL, profiles._DEFINITIONS, device_row.READ, scheduler)
    assert {query[:70]: reads[query] for query in once} == {query[:70]: 1 for query in once}
    assert [query for query in found if any(form in query for form in _DEVICE_READS)] == [device_row.READ]
    # the chain of the parent's session and the one of the new child, each once
    assert reads[profiles._STARTS] == 2
    assert sum("SELECT vm_per_task FROM hub.wg_vm_policy" in query for query in found) == 1


def test_each_placement_reads_what_it_must_see_under_its_lock(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The occupancy is read after the placement lock for every placement, never kept. The other device runs the
    reviewer's program but takes no remote child, so the reviewer's placement gets as far as the occupancy before it
    finds that no device could ever start it, and the ordinary child's placement reads it again; the candidates both
    judge are read once."""
    found = _registered(keys, monkeypatch, review2_fallback.NO_DEVICE, other=(MODEL_ACCESS_ORDER, CODEX_RUNTIME))
    scheduler = load.candidates_sql(by_free=load.free_placement())
    assert (found.count(scheduler), found.count(occupancy.COUNTS)) == (1, 2)
    assert found.index(scheduler) < found.index(occupancy.COUNTS)
    for index in (at for at, query in enumerate(found) if query == occupancy.COUNTS):
        # the audit lock and after it the placements' own one, in one statement (`occupancy.lock`, #2805)
        assert found[index - 1] == occupancy._BOTH_LOCKS
