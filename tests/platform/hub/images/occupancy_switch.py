"""The switch `central_images` in the timing scenes of the calls that count the occupancy (ADR-1191 section 6, ML-05).

While the switch is on, `agent_hub.scheduler.occupancy.counts` runs one statement more, `occupancy.IMAGE_BUILDS`, and
adds the live image builds to the work units. Every call that counts the occupancy has its own timing scene with the
switch off and on (`central_images`, a fixture of two runs): on, with `seed`'s image builds - one live build on
every device and `ENDED` ended ones, the rows a long use leaves -, and `Switched.check` asserts that the hub executed
`IMAGE_BUILDS` (counted from its own statement timing, `agent_hub.http.timing.TIMINGS`) exactly once per call of
`occupancy.counts` that counted devices (switch on) or never (switch off), and likewise `diskroom.IMAGE_MEMORY_SQL`
once per call of `diskroom.image_memory` that asked devices - the read of the image RAM under the lock of a move judged
by a plan made before it (`room.pick`, `balance.consider`; `Switched.moves`, which the move scenes of
`tests/platform/hub/capacity/test_work_start_timing.py` and `test_rebalance_lock_timing.py` assert to be above 0) - or
never. The calls are counted at the function itself
(the fixture wraps it), not by the statement `occupancy.COUNTS`: a scene's own benchmark of that raw statement (as
`test_run_placement_timing.py` measures it before and after its change) is no call of `occupancy.counts` and counts
nothing. The scenes are marked `timing`, so every test run skips them (ADR-3753). Every run tests in
`tests/platform/hub/images/test_images_placement.py` (its section "the occupancy") that one count runs `IMAGE_BUILDS`
once with the switch on and never with it off, and that nothing else in the hub runs that statement. Figures of some of
the scenes stand in the entries V23, V48 and M54 of docs/platform/hub-call-inventory. The `conftest.py` of each scene's
directory registers the fixture (its `__all__`), so a scene takes it as a parameter and imports only `Switched`. The
twelve request paths that reach `occupancy.counts` and the scenes that take the fixture, each asserting every call
within the maximum off and on:

- `POST /v1/tasks` and `POST /v1/tasks/{task}/prompts`: `tests/platform/hub/scheduler/test_placement_routes_timing.py`;
- `POST /v1/device/work-start`: `test_work_start_timing.py`, `test_run_placement_timing.py` (the calls of placed runs),
  `test_work_start_placed_timing.py` (the paths of a placed work VM) and `test_work_start_beside_timing.py` (the wait
  beside an open grant) of `tests/platform/hub/capacity`;
- `POST /v1/device/ci-placements/room`: `tests/platform/hub/ciplace/test_routes_timing.py` (also the job's steps);
- `POST /v1/device/operations` with a `subagent.request`: `tests/platform/hub/models/test_review_child_timing.py`;
- `POST /v1/device/outbox` with a `session_transition`:
  `tests/platform/hub/models/test_review2_fallback_refusal_timing.py`;
- `POST /v1/me/telegram/test`: `tests/platform/hub/monitorops/test_notices_restarts_timing.py`;
- `PUT /v1/tasks/{task}/placement` and `PUT /v1/tasks/{task}/model`: `test_occupancy_task_placement_timing.py` and
  `test_occupancy_task_model_timing.py` of `tests/platform/hub/scheduler`;
- `PUT /v1/me/credentials/{kind}` and `PUT /v1/device/credentials/{owner}/{kind}`: `test_occupancy_my_login_timing.py`,
  `test_occupancy_device_login_timing.py` (switch off) and `test_occupancy_my_login_on_timing.py`,
  `test_occupancy_device_login_on_timing.py` (switch on) of `tests/platform/hub/credentials`, on the estate of V48's
  and M54's own measurements (`occupancy_logins.py` there);
- `POST /v1/device/pr-watch`: `test_occupancy_pr_watch_timing.py` (switch off) and
  `test_occupancy_pr_watch_on_timing.py` (switch on) of `tests/platform/hub/contexts`, on the volume of V17's own
  measurements (`occupancy_pr_watch.py` there); the shared parts of those five in
  `tests/platform/hub/scheduler/occupancy_calls.py`.

The jobs that reach it are no calls (ADR-1191 section 3): `scheduler.reschedule` and the scheduler's signal thread,
`capacity.rebalance`, `ciplace.place`, `centralbuilds.loop`, `images.loop`, `failover.watchdog`, `sessions.overflow`,
`monitor.sweep`, `openpulls.sweep`, `coordinator.sweep` and `autofix.sweep`.

That each of the twelve request paths still calls `occupancy.counts` is tested in every run: a test of the path without
a time measurement sends its request inside `counts_the_occupancy`, in `tests/platform/hub`:

- `scheduler/test_after_answer.py`: `POST /v1/tasks`, `POST /v1/tasks/{task}/prompts`, `PUT /v1/tasks/{task}/placement`
  and `PUT /v1/me/credentials/{kind}`;
- `tasks/test_model.py`: `PUT /v1/tasks/{task}/model`;
- `capacity/test_work_start.py`: `POST /v1/device/work-start`;
- `ciplace/test_routes.py`: `POST /v1/device/ci-placements/room`;
- `models/test_review_child.py`: `POST /v1/device/operations` with a `subagent.request` and `POST /v1/device/outbox`
  with a `session_transition`;
- `monitorops/test_orchestrator.py`: `POST /v1/me/telegram/test`;
- `credentials/test_device.py`: `PUT /v1/device/credentials/{owner}/{kind}`;
- `contexts/test_pr_watch.py`: `POST /v1/device/pr-watch`.
"""

from __future__ import annotations

import functools
import threading
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest

from agent_hub.http import timing
from agent_hub.scheduler import diskroom, occupancy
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


def _runs(statement: str) -> int:
    """How often the hub ran `statement` so far, by any owner (its own statement timing, `timing.TIMINGS`)."""
    digest = timing.shape_of(statement).digest
    return sum(item.count for item in timing.TIMINGS.snapshot().statements if item.shape.digest == digest)


def _image_runs() -> int:
    """How often the hub ran `occupancy.IMAGE_BUILDS` so far (only `occupancy.counts` runs it)."""
    return _runs(occupancy.IMAGE_BUILDS)


def _memory_runs() -> int:
    """How often the hub ran `diskroom.IMAGE_MEMORY_SQL` so far (only `diskroom.image_memory` runs it, for the moves
    of `room.pick` and `balance.consider` under the placement lock)."""
    return _runs(diskroom.IMAGE_MEMORY_SQL)


@dataclass
class Calls:
    """The calls of `occupancy.counts` that counted devices (it runs its statements only then), from every thread."""

    count: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self) -> None:
        """One call more."""
        with self.lock:
            self.count += 1


def _counting(calls: Calls) -> Callable[..., dict[str, int]]:
    """`occupancy.counts` as it is, each call of it that counts devices added to `calls`."""
    counts = occupancy.counts

    @functools.wraps(counts)
    def counted(connection: Any, device_ids: Sequence[str], **options: bool) -> dict[str, int]:
        if device_ids:
            calls.add()
        return counts(connection, device_ids, **options)

    return counted


@contextmanager
def counts_the_occupancy() -> Iterator[None]:
    """The request sent inside the block reaches `occupancy.counts` and counts devices, itself or in the work it leaves
    for the scheduler's worker right after its answer (ADR-2431). The worker is drained first, so nothing left from
    before the block counts, and again at its end; a test that holds the worker holds it inside the block."""
    scheduler_signals.wait()
    calls = Calls()
    with pytest.MonkeyPatch.context() as patches:
        patches.setattr(occupancy, "counts", _counting(calls))
        yield
        scheduler_signals.wait()
    assert calls.count > 0, "the request counts the occupancy"


@dataclass
class Switched:
    """The switch `central_images` of one run of a scene, as `occupancy.counts` sees it."""

    on: bool
    hub: HubHarness
    calls: Calls
    memory: Calls = field(default_factory=Calls)
    """The calls of `diskroom.image_memory` that asked devices (the moves' read of the image RAM under the lock)."""
    before: tuple[int, int] = (0, 0)
    memory_before: tuple[int, int] = (0, 0)

    def _now(self) -> tuple[int, int]:
        """The runs of `IMAGE_BUILDS` and the calls of `occupancy.counts` so far."""
        return _image_runs(), self.calls.count

    def _memory_now(self) -> tuple[int, int]:
        """The runs of `diskroom.IMAGE_MEMORY_SQL` and the calls of `diskroom.image_memory` so far."""
        return _memory_runs(), self.memory.count

    def moves(self) -> int:
        """The calls of `diskroom.image_memory` that asked devices since `seed`: the moves judged under the lock."""
        return self.memory.count - self.memory_before[1]

    def seed(self, migrated_db: HubDatabase) -> None:
        """The image builds of the module docstring, only while the switch is on; then the counts start from here."""
        if self.on:
            with seeding(self.hub.pool) as connection:
                connection.execute(SEED, {"now": self.hub.clock(), "ended": ENDED})
                connection.execute("ANALYZE hub.vm_image_build")
            quiet(migrated_db, "hub.vm_image_build")
        self.before = self._now()
        self.memory_before = self._memory_now()

    def check(self) -> tuple[int, int]:
        """The runs of `IMAGE_BUILDS` and the calls of `occupancy.counts` since `seed`: on, one `IMAGE_BUILDS` per
        call; off, none. Likewise one `diskroom.IMAGE_MEMORY_SQL` per call of `diskroom.image_memory` that asked
        devices (a move judged under the lock) while on, none while off. The scheduler's signal thread is drained
        first, so no call it began is counted half."""
        scheduler_signals.wait()
        image, calls = (now - then for now, then in zip(self._now(), self.before, strict=True))
        memory, moves = (now - then for now, then in zip(self._memory_now(), self.memory_before, strict=True))
        print(
            f"central_images {'on' if self.on else 'off'}: IMAGE_BUILDS {image}, occupancy.counts calls {calls},"
            f" IMAGE_MEMORY_SQL {memory}, image_memory calls {moves}"
        )
        assert calls > 0, "the scene counts the occupancy"
        assert image == (calls if self.on else 0), (image, calls)
        assert memory == (moves if self.on else 0), (memory, moves)
        return image, calls


@pytest.fixture(params=[False, True], ids=["central_images-off", "central_images-on"])
def central_images(request: pytest.FixtureRequest, hub: HubHarness) -> Iterator[Switched]:
    """The switch `central_images` off or on for `occupancy.counts` (`occupancy.bind`, as the app binds it), restored
    after the test; `occupancy.counts` and `diskroom.image_memory` wrapped so their calls are counted (module
    docstring). The wrappers are set and restored by a `pytest.MonkeyPatch` of the fixture's own, not the test's
    `monkeypatch`: a scene that undoes its own patches midway (`monkeypatch.undo()` in
    `tests/platform/hub/capacity/test_work_start_timing.py`) would remove them too, and the calls after it would run
    their statements uncounted."""
    kept: Any = dict(occupancy._bound)
    occupancy._bound["central_images"] = bool(request.param)
    calls = Calls()
    memory = Calls()
    read = diskroom.image_memory

    @functools.wraps(read)
    def reread(connection: Any, devices: Iterable[str]) -> dict[str, tuple[int, int]] | None:
        asked = list(devices)
        if asked:
            memory.add()
        return read(connection, asked)

    patches = pytest.MonkeyPatch()  # the fixture's own, which no `undo()` of the test reaches
    patches.setattr(occupancy, "counts", _counting(calls))
    patches.setattr(diskroom, "image_memory", reread)
    try:
        yield Switched(bool(request.param), hub, calls, memory)
    finally:
        patches.undo()
        occupancy._bound.update(kept)
