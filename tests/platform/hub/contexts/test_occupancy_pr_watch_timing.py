"""U-HUB-contexts (timing, rule E-87, ADR-1191 sections 1, 2 and 6, ML-05): `POST /v1/device/pr-watch` that reports a
conflict of a pull request whose task's main session failed, so the watch starts a new main session
(`agent_hub.contexts.watch`, which counts the occupancy in `load.decide`), over the volume of the route's own
measurements (V17, `tests/platform/hub/automerge/reasons_timing.py`: the core pull requests' seed of 50 repositories
with 1,000 pull requests each, about 303,000 task links with their involvement rows, the 6,000 links of the workgroup
with their states) and the scheduler's candidate population (`occupancy_calls.candidates`), with the switch
`central_images` off and on, every single call within 100 ms (`tests/platform/hub/scheduler/occupancy_calls.py`). The
estate is the fixture `watch_estate`, set up before the test's call. V17 is no exemption: a call over the bound fails
with the switch off as well, a finding about the existing call."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.crypto import context
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.automerge.reasons_timing import SEEDED as WATCH_SEEDED
from tests.platform.hub.automerge.reasons_timing import prepare
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints
from tests.platform.hub.contexts.test_pr_links import post, sealed
from tests.platform.hub.contexts.test_pr_watch import TARGET
from tests.platform.hub.images.occupancy_switch import Switched, central_images  # noqa: F401 - its fixture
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


@pytest.mark.timing
@pytest.mark.timeout(1200)
@without_auto_fix  # the conflict watch as ADR-608 specifies it (`tests/platform/hub/contexts/test_pr_watch.py`)
def test_a_conflict_that_starts_a_session_of_a_failed_task_answers_within_100_ms(
    checkpoints: Checkpoints,
    *,
    watch_estate: list[tuple[str, str]],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,  # noqa: F811 - the fixture of `occupancy_switch`
) -> None:
    desk, watched = checkpoints.outbox.desk, watch_estate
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
        response = checkpoints.client().post(TARGET, json={"items": [item]}, extensions=NOT_CONTRACT)
        _ok(response)
        assert response.json()["items"][0].get("wake") == "started", response.text

    found = measured(desk.hub, monkeypatch, ended, reported)
    central_images.check()
    held("POST /v1/device/pr-watch (a conflict starts a new main session)", central_images, found)
