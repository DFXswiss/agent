"""The switch `central_images` in the timing scenes of the calls that count the occupancy (ADR-1191 section 6, ML-05).

While the switch is on, `agent_hub.scheduler.occupancy.counts` runs one statement more, `occupancy.IMAGE_BUILDS`, and
adds the live image builds to the work units. Every call that counts the occupancy has its own timing scene with the
switch off and on (`central_images`, a fixture of two runs): on, with `seed`'s image builds - one live build on
every device and `ENDED` ended ones, the rows a long use leaves -, and `Switched.check` asserts that the hub executed
`IMAGE_BUILDS` (counted from its own statement timing, `agent_hub.http.timing.TIMINGS`) exactly once per call of
`occupancy.counts` that counted devices (switch on) or never (switch off). The calls are counted at the function itself
(the fixture wraps it), not by the statement `occupancy.COUNTS`: a scene's own benchmark of that raw statement (as
`test_run_placement_timing.py` measures it before and after its change) is no call of `occupancy.counts` and counts
nothing. The scenes are marked `timing` and run only in the heavy suite platform-runner, which the owner decided is not
started: none has run, so their values are not measured. The `conftest.py` of each scene's directory registers the
fixture (its `__all__`), so a scene takes it as a parameter and imports only `Switched`. The twelve request paths that
reach `occupancy.counts` and the scenes that take the fixture, each asserting every call within 100 ms off and on:

- `POST /v1/tasks` and `POST /v1/tasks/{task}/prompts`: `tests/platform/hub/scheduler/test_placement_routes_timing.py`;
- `POST /v1/device/work-start`: `test_work_start_timing.py`, `test_run_placement_timing.py` (the calls of placed runs)
  and `test_work_start_placed_timing.py` (the paths of a placed work VM) of `tests/platform/hub/capacity`;
- `POST /v1/device/ci-placements/room`: `tests/platform/hub/ciplace/test_routes_timing.py` (also the job's steps);
- `POST /v1/device/operations` with a `subagent.request`: `tests/platform/hub/models/test_review_child_timing.py`;
- `POST /v1/device/outbox` with a `session_transition`: `tests/platform/hub/models/test_review2_fallback_timing.py`;
- `POST /v1/me/telegram/test`: `tests/platform/hub/monitorops/test_notices_timing.py`;
- `PUT /v1/tasks/{task}/placement` and `PUT /v1/tasks/{task}/model`: `test_occupancy_task_placement_timing.py` and
  `test_occupancy_task_model_timing.py` of `tests/platform/hub/scheduler`;
- `PUT /v1/me/credentials/{kind}` and `PUT /v1/device/credentials/{owner}/{kind}`: `test_occupancy_my_login_timing.py`,
  `test_occupancy_device_login_timing.py` (switch off) and `test_occupancy_my_login_on_timing.py`,
  `test_occupancy_device_login_on_timing.py` (switch on) of `tests/platform/hub/credentials`, on the estate of V48's
  and M54's own measurements (`occupancy_logins.py` there);
- `POST /v1/device/pr-watch`: `tests/platform/hub/contexts/test_occupancy_pr_watch_timing.py`, on the volume of V17's
  own measurements; the shared parts of those five in `tests/platform/hub/scheduler/occupancy_calls.py`.

The jobs that reach it are no calls (ADR-1191 section 3): `scheduler.reschedule` and the scheduler's signal thread,
`capacity.rebalance`, `ciplace.place`, `centralbuilds.loop`, `images.loop`, `failover.watchdog`, `sessions.overflow`,
`monitor.sweep`, `openpulls.sweep`, `coordinator.sweep` and `autofix.sweep`.
"""

from __future__ import annotations

import functools
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

from agent_hub.http import timing
from agent_hub.scheduler import occupancy
from agent_hub.scheduler import signals as scheduler_signals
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


def _image_runs() -> int:
    """How often the hub ran `occupancy.IMAGE_BUILDS` so far, by any owner (only `occupancy.counts` runs it)."""
    image = timing.shape_of(occupancy.IMAGE_BUILDS).digest
    return sum(item.count for item in timing.TIMINGS.snapshot().statements if item.shape.digest == image)


@dataclass
class Calls:
    """The calls of `occupancy.counts` that counted devices (it runs its statements only then), from every thread."""

    count: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self) -> None:
        """One call more."""
        with self.lock:
            self.count += 1


@dataclass
class Switched:
    """The switch `central_images` of one run of a scene, as `occupancy.counts` sees it."""

    on: bool
    hub: HubHarness
    calls: Calls
    before: tuple[int, int] = (0, 0)

    def _now(self) -> tuple[int, int]:
        """The runs of `IMAGE_BUILDS` and the calls of `occupancy.counts` so far."""
        return _image_runs(), self.calls.count

    def seed(self, migrated_db: HubDatabase) -> None:
        """The image builds of the module docstring, only while the switch is on; then the counts start from here."""
        if self.on:
            with seeding(self.hub.pool) as connection:
                connection.execute(SEED, {"now": self.hub.clock(), "ended": ENDED})
                connection.execute("ANALYZE hub.vm_image_build")
            quiet(migrated_db, "hub.vm_image_build")
        self.before = self._now()

    def check(self) -> tuple[int, int]:
        """The runs of `IMAGE_BUILDS` and the calls of `occupancy.counts` since `seed`: on, one `IMAGE_BUILDS` per
        call; off, none. The scheduler's signal thread is drained first, so no call it began is counted half."""
        scheduler_signals.wait()
        image, calls = (now - then for now, then in zip(self._now(), self.before, strict=True))
        print(f"central_images {'on' if self.on else 'off'}: IMAGE_BUILDS {image}, occupancy.counts calls {calls}")
        assert calls > 0, "the scene counts the occupancy"
        assert image == (calls if self.on else 0), (image, calls)
        return image, calls


@pytest.fixture(params=[False, True], ids=["central_images-off", "central_images-on"])
def central_images(
    request: pytest.FixtureRequest, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Switched]:
    """The switch `central_images` off or on for `occupancy.counts` (`occupancy.bind`, as the app binds it), restored
    after the test; `occupancy.counts` wrapped so its calls are counted (module docstring)."""
    kept: Any = dict(occupancy._bound)
    occupancy._bound["central_images"] = bool(request.param)
    calls = Calls()
    counts = occupancy.counts

    @functools.wraps(counts)
    def counted(connection: Any, device_ids: Sequence[str], **options: bool) -> dict[str, int]:
        if device_ids:
            calls.add()
        return counts(connection, device_ids, **options)

    monkeypatch.setattr(occupancy, "counts", counted)
    try:
        yield Switched(bool(request.param), hub, calls)
    finally:
        occupancy._bound.update(kept)
