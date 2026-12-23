"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 2 and 6, ML-05): `POST /v1/device/pr-watch` that reports a
conflict of a pull request whose task's main session failed, so the watch starts a new main session
(`agent_hub.contexts.watch`, which counts the occupancy in `load.decide`), at a volume like production's with the switch
`central_images` off and on (`tests/platform/hub/scheduler/occupancy_calls.py`). The call is the open violation V17:
recorded, before and after, the bound decides nothing."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.crypto import context
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import WK, Checkpoints
from tests.platform.hub.contexts.test_pr_links import post, sealed
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.images.occupancy_switch import Switched, central_images  # noqa: F401 - its fixture
from tests.platform.hub.orgs.support import World
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.scheduler.occupancy_calls import failed_session, measured, report, scene
from tests.platform.hub.scheduler.test_runner_version_timing import TRIES, _ok

KEY = "B" * 42 + "Q"
NOTICE = "D" * 400


@pytest.mark.timing
@pytest.mark.timeout(900)
@without_auto_fix  # the conflict watch as ADR-608 specifies it (`tests/platform/hub/contexts/test_pr_watch.py`)
def test_a_conflict_that_starts_a_session_of_a_failed_task_is_recorded(
    world: World,
    *,
    fleet: Fleet,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,  # noqa: F811 - the fixture of `occupancy_switch`
) -> None:
    desk = scene(world, owner, migrated_db)
    checkpoints = Checkpoints(Outbox(desk, fleet))
    watched: list[tuple[str, str]] = []
    for index in range(TRIES):  # a task with a working session on the device and a device link of its pull request
        tag = context.pr_link_tag(context.pr_link_key(WK), "example-org/example-repo", 1000 + index)
        task, session = checkpoints.outbox.session()
        linked = post(checkpoints, session, tag=tag, sealed=sealed(task, f"device:{session}", tag=tag))
        assert linked[0] == 200, linked
        watched.append((tag, session))
    central_images.seed(migrated_db)

    def ended(index: int) -> None:  # the task's main session failed for a cause the platform restarts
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
        response = checkpoints.client().post("/v1/device/pr-watch", json={"items": [item]})
        _ok(response)
        assert response.json()["items"][0].get("wake") == "started", response.text

    found = measured(desk, monkeypatch, ended, reported)
    report("POST /v1/device/pr-watch (a conflict starts a new main session)", central_images, found)
    central_images.check()
