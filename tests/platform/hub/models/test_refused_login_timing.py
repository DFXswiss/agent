"""U-HUB-models (timing, ADR-1191, ADR-4686): the passes over the tasks that wait for a login, with a full page of them
on one renewed login and `TRANSITIONS` transitions in each of their sessions: a refused try every 22 minutes with a
suspension in each wait, so every chain is read to its longest bound.

The slowest statement of the passes is the row `WORK models.refused_logins` of the list of the response times; the test
judges no time (ADR-3753)."""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest

from agent_hub.http import timing
from agent_hub.models import refused_login
from agent_hub.scheduler import settings
from agent_hub.sessions import model_wake
from tests.platform.hub import statement_budget
from tests.platform.hub.measured import measured
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_own_new_login import _new_version
from tests.platform.hub.models.test_refused_login import _on_own, _restarted

TRANSITIONS = 10_000
PASSES = 5
TRIES = """
INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)
SELECT s.id, o.seq + 5 * n + k.place, k.state, k.reason, x.at, x.at
FROM unnest(%(sessions)s::uuid[]) s(id)
CROSS JOIN LATERAL (SELECT COALESCE(max(seq), 0) AS seq FROM hub.session_transition t WHERE t.session_id = s.id) o
CROSS JOIN generate_series(0, %(tries)s - 1) n
CROSS JOIN (VALUES (1, 0, 'working', 'platform_prompt'), (2, 1, 'idle', %(reason)s), (3, 2, 'suspended', NULL),
  (4, 1200, 'resuming', NULL), (5, 1201, 'idle', NULL)) k(place, seconds, state, reason)
CROSS JOIN LATERAL (SELECT %(since)s + make_interval(mins => 22 * n, secs => k.seconds) AS at) x
"""


@pytest.fixture
def waiting(keys: Keys) -> Iterator[list[str]]:
    """A page of tasks that stand still for the same login, which works again."""
    settings.bind(keys.hub.config)
    _restarted()
    with statement_budget.fixture_setup("refused_logins"):
        sessions = _on_own(keys, keys.kind, model_wake.LOGIN_PAGE_LIMIT)
        tries = TRANSITIONS // 5
        values = {"sessions": sessions, "tries": tries, "reason": refused_login.REASON, "since": keys.hub.clock()}
        with keys.hub.pool.connection() as connection, connection.transaction():
            connection.execute(TRIES, values)
        keys.hub.clock.advance(tries * 22 * 60)
        for session in sessions:
            keys.bill.meter.desk.transition(session, "working", "platform_prompt")
            keys.bill.meter.desk.transition(session, "idle", refused_login.REASON)
        keys.hub.clock.advance(400)
        _new_version(keys, keys.bill.scene.writer.id, keys.kind)
        keys.execute("ANALYZE hub.session_transition, hub.session, hub.task")
    yield sessions
    settings.unbind()
    _restarted()
    model_wake.LOGINS.clear()


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_passes_over_the_tasks_that_wait_for_a_login_are_measured(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, waiting: list[str]
) -> None:
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    context, steps, passes = keys.hub.app.state.hub, [], []
    for _ in range(PASSES):
        with timing.attributed(model_wake.LOGIN_JOB):
            begun = time.perf_counter()
            steps.append(model_wake.logins(context))
            passes.append(time.perf_counter() - begun)
    # the page is full, so the pass after it finds the end of the circle; every stop is decided once
    assert steps == [{"exhausted": len(waiting)}, *[{}] * (PASSES - 1)]
    statements = [kept for kept in figures.snapshot().statements if kept.owner.endswith(model_wake.LOGIN_JOB)]
    slowest = max(statements, key=lambda kept: kept.largest)
    print(f"\n{model_wake.LOGIN_JOB}: ms per pass {[round(value * 1000, 1) for value in passes]}")
    measured("models.refused_logins", slowest.largest, slowest.shape.text[:120])
