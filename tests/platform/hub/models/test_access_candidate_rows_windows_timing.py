"""U-HUB-models (timing, rule E-87, ADR-1963 section 2): the windows before the prepared candidate rows are built, at
1,000 candidates of one organization (one and ten owners, the estate of `test_access_candidate_rows_timing.py`).

What no write can build: the lists after a rotation of the hub's key (every MAC fails) and an organization without a
list. The job `access.candidate_rows` builds them right after the hub's start; the time it takes after a restart
(`E-87 window ... the job`) and the first decision inside that window, which judges every candidate in the request,
are measured and printed - that request is over 100 ms at this volume, a known violation recorded in the hub call
inventory (V7), so it decides no verdict here. The first decision after the job must answer within 100 ms (`BOUND`)
and judge no verdict."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

import pytest

from agent_hub.db.pool import transaction
from agent_hub.http import timing
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import settings
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access_candidate_rows_timing import (
    BOUND,
    CANDIDATES,
    HUB_LINE,
    ROOM,
    Judged,
    _build,
    _restart,
    _stored,
    bound,
    estate,
)
from tests.platform.hub.models.test_pinned import _desk

pytestmark = [pytest.mark.timing, pytest.mark.timeout(1200)]

__all__ = ["bound", "estate"]


def _owner(keys: Keys) -> str:
    """The owner of the most candidates (the scene's reader owns one of every `n`)."""
    return str(
        keys.rows(
            "SELECT owner_id FROM hub.access_candidate WHERE org_id = %s GROUP BY owner_id ORDER BY count(*) DESC,"
            " owner_id LIMIT 1",
            keys.org,
        )[0][0]
    )


def _write(keys: Keys, work: Callable[[object], object]) -> float:
    """The milliseconds of `work` in one transaction of the hub's pool, its commit included."""
    started = time.perf_counter()
    with transaction(keys.hub.pool) as connection:
        work(connection)
    return (time.perf_counter() - started) * 1000


def _decision(keys: Keys, caplog: pytest.LogCaptureFixture, create: Callable[[], object]) -> float:
    """The hub's milliseconds of one `POST /v1/tasks`."""
    caplog.clear()
    create()
    lines = [line for record in caplog.records if (line := HUB_LINE.search(record.getMessage())) is not None]
    assert len(lines) == 1
    return float(lines[0].group(3))


@pytest.mark.usefixtures("estate")
@pytest.mark.parametrize("window", ["hub key rotated", "no list"])
def test_the_window_before_the_job_after_a_restart_is_measured(
    keys: Keys, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, window: str
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    desk = _desk(keys)
    desk.online(keys.device, ROOM)
    desk.set_capacity(keys.device, ROOM)

    def create() -> None:
        assert desk.create(keys.bill.scene.writer).status_code == 200

    create()

    def moved() -> None:
        if window == "hub key rotated":
            keys.execute("UPDATE hub.access_candidate SET key_id = 'rotated-before'")
        else:
            keys.execute("DELETE FROM hub.access_candidate")
            keys.execute("DELETE FROM hub.access_candidate_list")
        _restart(keys)
        settings.bind(keys.hub.config)

    moved()
    decision = _decision(keys, caplog, create)
    assert _stored(keys) == CANDIDATES  # the request built the rows itself
    moved()
    began = time.perf_counter()
    assert _build(keys) >= 1
    job = (time.perf_counter() - began) * 1000
    assert _stored(keys) == CANDIDATES
    judged = Judged(monkeypatch)
    after = _decision(keys, caplog, create)
    assert (judged.verdicts, judged.releases) == (0, 0)
    print(
        f"\nE-87 window {window}: the job after a restart {job:.1f} ms; a decision inside the window {decision:.1f} ms"
        f" (judges every candidate in the request); the first after the job {after:.1f} ms"
    )
    assert after < BOUND * 1000
    with transaction(keys.hub.pool) as connection:
        assert platform_state(connection, keys.hub.config.platform_root_key) is None
