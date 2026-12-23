"""The switch `central_images` in the timing scenes of the calls that count the occupancy (ADR-1191 section 6, ML-05).

While the switch is on, `agent_hub.scheduler.occupancy.counts` runs one statement more, `occupancy.IMAGE_BUILDS`, and
adds the live image builds to the work units. Every call that counts the occupancy is measured in its own timing scene
with the switch off and on (`central_images`, a fixture of two runs): on, with `seed`'s image builds - one live build on
every device and `ENDED` ended ones, the rows a long use leaves -, and `Switched.check` asserts that the run executed
`IMAGE_BUILDS` exactly once per `COUNTS` (switch on) or never (switch off), counted from the hub's own statement timing
(`agent_hub.http.timing.TIMINGS`). The twelve request paths that reach `occupancy.counts` and the scenes that import
the fixture for them:

- `POST /v1/tasks` and `POST /v1/tasks/{task}/prompts`: `tests/platform/hub/scheduler/test_placement_routes_timing.py`;
- `POST /v1/device/work-start`: `test_work_start_timing.py`, `test_run_placement_timing.py` (the calls of placed runs)
  and `test_work_start_placed_timing.py` (the paths of a placed work VM) of `tests/platform/hub/capacity`;
- `POST /v1/device/ci-placements/room`: `tests/platform/hub/ciplace/test_routes_timing.py` (also the job's steps);
- `POST /v1/device/operations` with a `subagent.request`: `tests/platform/hub/models/test_review_child_timing.py`;
- `POST /v1/device/outbox` with a `session_transition`: `tests/platform/hub/models/test_review2_fallback_timing.py`;
- `POST /v1/me/telegram/test`: `tests/platform/hub/monitorops/test_notices_timing.py`;
- `PUT /v1/tasks/{task}/placement`, `PUT /v1/tasks/{task}/model`, `PUT /v1/me/credentials/{kind}`,
  `PUT /v1/device/credentials/{owner}/{kind}` and `POST /v1/device/pr-watch`: one `test_occupancy_*_timing.py` each
  in `tests/platform/hub/scheduler`, on the estate of `occupancy_calls.py` there.

The jobs that reach it are no calls (ADR-1191 section 3): `scheduler.reschedule` and the scheduler's signal thread,
`capacity.rebalance`, `ciplace.place`, `centralbuilds.loop`, `images.loop`, `failover.watchdog`, `sessions.overflow`,
`monitor.sweep`, `openpulls.sweep`, `coordinator.sweep` and `autofix.sweep`.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from agent_hub.http import timing
from agent_hub.scheduler import occupancy
from tests.platform.hub.conftest import HubDatabase, HubHarness
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import V7
from tests.platform.hub.seeding import seeding

ENDED = 200_000
"""Ended image builds of the seed: far more than years of releases."""
SEED = f"""
WITH d AS (SELECT array_agg(id ORDER BY id) AS a FROM hub.device)
INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state, reason,
  device_id, executor_id, placements, ordinal, created_at, placed_at, ended_at)
SELECT {V7}, 'golden', substr(md5('image' || n) || md5('i' || n), 1, 40), {V7}, 4, 3600, 17179869184,
  CASE WHEN n <= cardinality(d.a) THEN 'placed' ELSE 'failed' END,
  CASE WHEN n <= cardinality(d.a) THEN NULL ELSE 'exit' END, d.a[1 + n %% cardinality(d.a)], d.a[1], 1, n,
  %(now)s - interval '1 hour', %(now)s - interval '1 hour',
  CASE WHEN n <= cardinality(d.a) THEN NULL ELSE %(now)s - interval '30 minutes' END
FROM d, generate_series(1, cardinality(d.a) + %(ended)s) n
"""
"""One live build on every device and `ENDED` ended ones (every ID of version 7, as the contracts take them)."""


def _runs() -> tuple[int, int]:
    """How often the hub ran `occupancy.IMAGE_BUILDS` and `occupancy.COUNTS` so far, by any owner."""
    image, counts = timing.shape_of(occupancy.IMAGE_BUILDS).digest, timing.shape_of(occupancy.COUNTS).digest
    found = {image: 0, counts: 0}
    for item in timing.TIMINGS.snapshot().statements:
        if item.shape.digest in found:
            found[item.shape.digest] += item.count
    return found[image], found[counts]


@dataclass
class Switched:
    """The switch `central_images` of one run of a scene, as `occupancy.counts` sees it."""

    on: bool
    hub: HubHarness
    before: tuple[int, int] = (0, 0)

    def seed(self, migrated_db: HubDatabase) -> None:
        """The image builds of the module docstring, only while the switch is on; then the counts start from here."""
        if self.on:
            with seeding(self.hub.pool) as connection:
                connection.execute(SEED, {"now": self.hub.clock(), "ended": ENDED})
                connection.execute("ANALYZE hub.vm_image_build")
            quiet(migrated_db, "hub.vm_image_build")
        self.before = _runs()

    def check(self) -> tuple[int, int]:
        """The runs of `IMAGE_BUILDS` and `COUNTS` since `seed`: on, one `IMAGE_BUILDS` per `COUNTS`; off, none."""
        image, counts = (now - then for now, then in zip(_runs(), self.before, strict=True))
        print(f"central_images {'on' if self.on else 'off'}: IMAGE_BUILDS {image}, COUNTS {counts}")
        assert counts > 0, "the scene counts the occupancy"
        assert image == (counts if self.on else 0), (image, counts)
        return image, counts


@pytest.fixture(params=[False, True], ids=["central_images-off", "central_images-on"])
def central_images(request: pytest.FixtureRequest, hub: HubHarness) -> Iterator[Switched]:
    """The switch `central_images` off or on for `occupancy.counts` (`occupancy.bind`, as the app binds it), restored
    after the test."""
    kept: Any = dict(occupancy._bound)
    occupancy._bound["central_images"] = bool(request.param)
    try:
        yield Switched(bool(request.param), hub)
    finally:
        occupancy._bound.update(kept)
