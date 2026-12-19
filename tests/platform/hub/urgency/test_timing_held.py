"""ADR-1191 section 6 for ADR-1148: the decision calls with every session held, STEADY and CHANGE, of
`tests/platform/hub/urgency/test_timing.py` (its module docstring), moved unchanged into a file of their own so each
file fits a part of the job `timing` (`scripts/affected_tests.py` `TIMING_SECONDS`). The volume, the scenes, the
helpers and the fixtures are those of `test_timing.py`. Marked `timing`: CI runs it without coverage tracing
(CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.urgency import signals as urgency_signals
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.urgency.test_timing import (
    CHANGE_READINGS,
    HELD_USED,
    MAINS,
    _bound,
    _held,
    _job,
    _pushes,
    _report,
    _scene,
    _steady,
    _writes,
    bound,  # noqa: F401 - a fixture of test_timing.py
    hub_config,  # noqa: F401 - a fixture of test_timing.py
    measured,
)

pytestmark = pytest.mark.timing


@pytest.mark.usefixtures("bound")
def test_steady_decision_calls_with_every_session_held(
    keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """STEADY with the figure below the thresholds of `low` and `normal`: every session is held and stays held in each
    call. Beside it the decision a change of the urgency leaves for after the answer (on the notification worker: no
    call, ADR-1191 section 4, reported, not bound) and the job's pass."""
    writer, task, sessions = _scene(keys, owner, HELD_USED, migrated_db)
    assert _held(keys, sessions) == len(sessions)  # urgency only
    figures = _steady(keys, writer, task, sessions)
    assert _held(keys, sessions) == len(sessions)  # urgency only
    after = {
        f"decision after the answer of the urgency change ({MAINS} live sessions)": measured(
            lambda: urgency_signals.on_changed_work(UUID(task), None)(keys.hub)
        )
    }
    after.update(_job(keys))  # urgency only
    report = _report({**figures, **{name: (times, 0.0, 0.0) for name, times in after.items()}})
    print("\nTIMING steady, every session held\n" + report)
    _bound(figures, report)


@pytest.mark.usefixtures("bound")
def test_change_decision_call(keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> None:
    """CHANGE: the outbox push whose readings (`CHANGE_READINGS`) begin and end a quota wait of every session in turn
    - on the base's own code the order change of every session by that mechanism; with the rule (the figure of
    `HELD_USED`) the request keeps every held order and leaves the end and the beginning of the holds to the decision
    after its answer, so it writes nothing of the rule. One subscription, so the used-up one leaves the sessions none
    to move to."""
    writer, _task, sessions = _scene(keys, owner, HELD_USED, migrated_db, subscriptions=1)
    assert _held(keys, sessions) == len(sessions)  # urgency only
    push_reading, _store = _pushes(keys, writer, sessions, CHANGE_READINGS)
    figures = {f"POST /v1/device/outbox (reading, {len(sessions)} sessions on it)": _writes(keys, push_reading)}
    assert _held(keys, sessions) in {0, len(sessions)}  # urgency only
    report = _report(figures)
    print("\nTIMING change\n" + report)
    _bound(figures, report)
