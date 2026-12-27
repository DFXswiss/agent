"""The conflict scene of the occupancy (rule E-87, ADR-1191 sections 1, 2 and 6, ML-05;
`tests/platform/hub/scheduler/occupancy_calls.py`): `POST /v1/device/pr-watch` that reports a conflict of a pull request
whose task's main session failed, so the watch starts a new main session (`agent_hub.contexts.watch`, which counts the
occupancy in `load.decide`), over the volume of the route's own measurements (V17,
`tests/platform/hub/automerge/reasons_timing.py`: the core pull requests' seed of 50 repositories with 1,000 pull
requests each, about 303,000 task links with their involvement rows, the 6,000 links of the workgroup with their states)
and the scheduler's candidate population (`occupancy_calls.candidates`). Every single call is held to 100 ms.

The estate is the fixture `watch_estate`, set up before the test's call (each test file imports it). The scene runs
once with the switch `central_images` off and once with it on, in a file of its own each
(`test_occupancy_pr_watch_timing.py` and `test_occupancy_pr_watch_on_timing.py`): each run builds the whole estate, so
one file per run keeps each within a part of the job `timing` (`scripts/affected_tests.py`, `TIMING_SECONDS`)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.crypto import context
from agent_hub.scheduler import signals as scheduler_signals
from tests.platform.hub.automerge.reasons_timing import SEEDED as WATCH_SEEDED
from tests.platform.hub.automerge.reasons_timing import prepare
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints
from tests.platform.hub.contexts.test_pr_links import post, sealed
from tests.platform.hub.contexts.test_pr_watch import TARGET
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.occupancy_calls import candidates, failed_session, held, measured
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED, TRIES, _ok

KEY = "B" * 42 + "Q"
NOTICE = "D" * 400


@pytest.fixture
def watch_estate(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[str, str]]:
    """V17's volume (`reasons_timing.prepare`), the scheduler's candidate population and `TRIES` tasks, each with a
    working main session on the scene's device (written as the tasks area stores it, `Scene.start_session`) and a device
    link of its pull request, quieted; each link's tag and session."""
    prepare(checkpoints, owner, monkeypatch)
    candidates(checkpoints.outbox.desk, owner)
    watched: list[tuple[str, str]] = []
    for index in range(TRIES):
        tag = context.pr_link_tag(context.pr_link_key(WK), "example-org/example-repo", 1000 + index)
        task, session = checkpoints.outbox.session()
        linked = post(checkpoints, session, tag=tag, sealed=sealed(task, f"device:{session}", tag=tag))
        assert linked[0] == 200, linked
        watched.append((tag, session))
    quiet(migrated_db, *dict.fromkeys((*WATCH_SEEDED, *SEEDED, "hub.core_repo")))
    return watched


def conflict_started(
    checkpoints: Checkpoints,
    *,
    estate: list[tuple[str, str]],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    """A reported conflict of each watched pull request, each after its task's main session failed (outside the
    measure); each call starts a new main session. The hub places that session after the answer, on the scheduler's
    worker (ADR-2431): it is done before the next call, which would else wait for the audit lock the placement holds."""
    desk, watched = checkpoints.outbox.desk, estate
    central_images.seed(migrated_db)

    def ended(index: int) -> None:  # the task's main session failed for a cause the platform restarts
        scheduler_signals.wait()
        failed_session(desk, watched[index][1], "guest_unreachable")
        desk.hub.clock.advance(1)

    def reported(index: int) -> None:
        item = {
            "wg_id": desk.wg,
            "epoch": 1,
            "tag": watched[index][0],
            "state": "conflict",
            "conflict_key": KEY,
            "notice": NOTICE,
        }
        response = checkpoints.client().post(TARGET, json={"items": [item]}, extensions=NOT_CONTRACT)
        _ok(response)
        assert response.json()["items"][0].get("wake") == "started", response.text

    found = measured(desk.hub, monkeypatch, ended, reported)
    scheduler_signals.wait()  # the last call's placement counts the occupancy as well (`central_images.check`)
    central_images.check()
    held("POST /v1/device/pr-watch (a conflict starts a new main session)", central_images, found)
