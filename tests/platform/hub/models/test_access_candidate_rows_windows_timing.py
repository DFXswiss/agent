"""U-HUB-models (timing, rule E-87, ADR-1963 section 2): the windows before the prepared candidate rows are built, at
1,000 candidates of one organization (one and ten owners, the estate of `test_access_candidate_rows_timing.py`).

**After a write** (option (b), decided by the coordinator on 2026-12-22): a membership log entry, a new epoch of an
owner's `CK`, a rotation of an owner's records and a platform log entry commit at their former cost and announce the
lists they moved; the notification worker builds them right after the answer. The window lasts from the commit until
the worker is done; a decision inside it judges the moved candidates in the request. Both are measured and printed; the
decision inside the window and the first one after the worker must answer within the maximum (`BOUND`), and the latter
judges no verdict.

**After a restart:** what no write can build - the lists after a rotation of the hub's key (every MAC fails) and an
organization without a list. The job `access.candidate_rows` builds them right after the hub's start; the time it
takes after a restart and the first decision inside that window, which judges every candidate in the request, are
measured and printed. Both decisions, inside the window and the first after the job, must answer within the maximum, and
the latter judges no verdict. Until 2026-12-30 those inside a window decided nothing here: they were over the former
bound of 100 ms, at most 280 ms (V7 of the hub call inventory).

The bound is judged only by a measuring run (ADR-3753). Everything else - the request inside the window builds the rows
itself, the first decision after the job or the worker judges no verdict - is judged in every test run as well, over
`FEW` candidates (`small`)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import b64u_encode, canonical
from agent_hub.db.pool import transaction
from agent_hub.http import timing
from agent_hub.log.entries import entry_hash
from agent_hub.models import candidate_rows
from agent_hub.notifications import signals as worker
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import settings
from tests.platform.hub.models import test_access_candidate_rows_timing as rows_timing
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
from tests.platform.hub.orgs.support import PlatformLog, insert_platform_entries

__all__ = ["bound", "estate"]

FEW = 6
"""The candidates of the tests that judge no time (`small`)."""


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    """The estate of the test with `FEW` candidates, not quieted, as nothing is measured; requested ahead of the estate
    (`usefixtures`)."""
    monkeypatch.setattr(rows_timing, "quiet", lambda *_: None)
    monkeypatch.setattr(rows_timing, "CANDIDATES", FEW)
    monkeypatch.setitem(globals(), "CANDIDATES", FEW)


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


def _before_the_job(
    keys: Keys, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, window: str
) -> float:
    """After a restart whose stored rows do not hold (`window`), the first decision builds them all in its request;
    after the job the first decision judges no verdict and reads no release. The milliseconds of the slower one."""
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
    with transaction(keys.hub.pool) as connection:
        assert platform_state(connection, keys.hub.config.platform_root_key) is None
    return max(decision, after)


@pytest.mark.timing
@pytest.mark.timeout(1200)
@pytest.mark.usefixtures("estate")
@pytest.mark.parametrize("window", ["hub key rotated", "no list"])
def test_the_window_before_the_job_after_a_restart_is_measured(
    keys: Keys, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, window: str
) -> None:
    assert _before_the_job(keys, caplog, monkeypatch, window) < BOUND * 1000


@pytest.mark.parametrize("estate", [2], indirect=True, ids=["two owners"])
@pytest.mark.usefixtures("small", "estate")
@pytest.mark.parametrize("window", ["hub key rotated", "no list"])
def test_a_request_before_the_job_builds_the_rows_and_none_after_it_judges_a_verdict(
    keys: Keys, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, window: str
) -> None:
    """`_before_the_job` in every test run."""
    _before_the_job(keys, caplog, monkeypatch, window)


def _write_kinds(
    keys: Keys, owner: str, log: PlatformLog
) -> tuple[
    dict[str, tuple[Callable[[object], object], dict[str, object]]], Callable[[str, Callable[[object], object]], float]
]:
    """The four write kinds of the window test, each with the IDs its route announces, and the measure of one write
    (its transaction to the commit)."""
    now, scene = keys.hub.clock, keys.bill.scene
    roles = iter(["admin", "member", "admin", "member"])

    def membership(_connection: object) -> None:
        scene.draft.add("role", scene.admin, subject=scene.reader.id, role=next(roles))
        scene.draft.append(scene.admin)  # one append, committed in its own transaction

    def epoch(connection: object) -> None:
        connection.execute(  # type: ignore[attr-defined]
            "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at)"
            " SELECT 'cred', %s, max(epoch) + 1, %s FROM hub.scope_epoch WHERE scope = 'cred' AND scope_id = %s",
            (owner, now(), owner),
        )

    def rotation(connection: object) -> None:
        epoch(connection)
        connection.execute(  # type: ignore[attr-defined]
            "UPDATE hub.credential SET version = version + 1, updated_at = %s WHERE owner_id = %s", (now(), owner)
        )

    granted = iter([True, False])

    def platform_entry(connection: object) -> None:
        log.add("org_operator_subscriptions", org=keys.org, granted=next(granted))
        entry = log.entries[-1]
        connection.execute(  # type: ignore[attr-defined]
            "INSERT INTO hub.platform_entry (seq, entry_text, entry_hash, type, subject_id, received_at)"
            " VALUES (%s, %s, %s, %s, NULL, %s)",
            (len(log.entries) - 1, canonical(entry).decode("ascii"), entry_hash(entry), entry["body"]["type"], now()),
        )

    writes: dict[str, tuple[Callable[[object], object], dict[str, object]]] = {
        "membership log entry": (membership, {"org": UUID(keys.org)}),
        "new epoch": (epoch, {"owner": UUID(owner)}),
        "owner key rotation": (rotation, {"owner": UUID(owner)}),
        "platform log entry": (platform_entry, {"platform": 1}),
    }

    def committed(name: str, work: Callable[[object], object]) -> float:
        if name == "membership log entry":
            began = time.perf_counter()
            membership(None)
            return (time.perf_counter() - began) * 1000
        return _write(keys, work)

    return writes, committed


class Held:
    """A notification worker that keeps what is queued without running it: the window before the worker ran."""

    def __init__(self) -> None:
        self.work: list[Callable[[object], None]] = []

    def queue(self, work: Callable[[object], None]) -> None:
        self.work.append(work)


def _after_a_write(keys: Keys, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> dict[str, float]:
    """Option (b) of ADR-1963 section 2: each write commits at its former cost and announces the lists it moved
    (`candidate_rows.moved`, as its route does after the commit); the real notification worker builds them in both
    modes (`candidate_rows.after_answer`). Per write kind, two writes of that kind:

    - the first measures a decision inside the window: the worker holds the announced work (`Held`), so the decision
      meets the moved rows and judges them in the request (`inside`); then the held work runs, outside any measure;
    - the second measures the window itself: from the write's commit until the real worker has built both modes
      (`window`, the announcement, the worker's queue and its rebuild), with no decision before it; then the first
      decision after the worker, which judges no verdict and reads no release.

    The milliseconds of the slower of the two decisions per write kind."""
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    desk = _desk(keys)
    desk.online(keys.device, ROOM)
    desk.set_capacity(keys.device, ROOM)
    judged = Judged(monkeypatch)

    def create() -> None:
        assert desk.create(keys.bill.scene.writer).status_code == 200

    owner, now = _owner(keys), keys.hub.clock
    log = PlatformLog()
    log.add("root", pub=b64u_encode(log.root.public_key().public_bytes_raw()))
    log.add("org_operator_subscriptions", org=keys.org, granted=False)
    insert_platform_entries(keys.hub.pool, log.entries, now())
    assert _build(keys) == 2
    create()
    writes, committed = _write_kinds(keys, owner, log)
    lines: list[str] = []
    figures: dict[str, float] = {}
    worker.bind(keys.hub)
    try:
        for name, (work, ids) in writes.items():
            # the first write: a decision inside the window, the worker holding the announced work
            held = Held()
            monkeypatch.setattr(candidate_rows, "worker", held)
            spent = committed(name, work)
            candidate_rows.moved(**ids)  # type: ignore[arg-type]
            inside = _decision(keys, caplog, create)
            for queued in held.work:
                queued(keys.hub)
            # the second write: the window from its commit until the real worker has built both modes
            monkeypatch.setattr(candidate_rows, "worker", worker)
            spent_again = committed(name, work)
            began = time.perf_counter()
            candidate_rows.moved(**ids)  # type: ignore[arg-type]
            worker.wait()
            window = (time.perf_counter() - began) * 1000
            judged.verdicts = judged.releases = 0
            after = _decision(keys, caplog, create)
            assert (judged.verdicts, judged.releases) == (0, 0), name
            lines.append(
                f"E-87 write {name}: {spent:.1f} / {spent_again:.1f} ms; a decision inside the window {inside:.1f} ms;"
                f" the window (commit to the real worker done, both modes) {window:.1f} ms; the first decision after it"
                f" {after:.1f} ms"
            )
            figures[name] = max(inside, after)
    finally:  # the worker outlives the test: the next one starts without this scene's hub
        worker.wait()
        worker.bind(None)
    assert _stored(keys) == CANDIDATES
    print("\n" + "\n".join(lines))
    return figures


@pytest.mark.timing
@pytest.mark.timeout(1200)
@pytest.mark.usefixtures("estate")
def test_the_window_between_a_write_and_its_rebuild_after_the_answer_is_measured(
    keys: Keys, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    over = {name: ms for name, ms in _after_a_write(keys, caplog, monkeypatch).items() if ms >= BOUND * 1000}
    assert over == {}, f"a decision inside the window or the first after the worker at the maximum or more: {over}"


@pytest.mark.parametrize("estate", [2], indirect=True, ids=["two owners"])
@pytest.mark.usefixtures("small", "estate")
def test_after_a_write_the_worker_builds_the_lists_and_the_next_decision_judges_no_verdict(
    keys: Keys, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_after_a_write` in every test run. Three of the four kinds of write can fail it: a platform log entry moves only
    the lists of the mode with the verified platform state, and the scene's device is one of the organization, whose
    decision reads the list without it."""
    _after_a_write(keys, caplog, monkeypatch)
