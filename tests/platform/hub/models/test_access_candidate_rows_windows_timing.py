"""U-HUB-models (timing, rule E-87, ADR-1963 section 2): the windows before the prepared candidate rows are built, at
1,000 candidates of one organization (one and ten owners, the estate of `test_access_candidate_rows_timing.py`).

**After a write** (option (b), decided by the coordinator on 2026-12-22): a membership log entry, a new epoch of an
owner's `CK`, a rotation of an owner's records and a platform log entry commit at their former cost and announce the
lists they moved; the notification worker builds them right after the answer. The window lasts from the commit until
the worker is done; a decision inside it judges the moved candidates in the request. Both are measured and printed;
the first decision after the worker must answer within 100 ms (`BOUND`) and judge no verdict.

**After a restart:** what no write can build - the lists after a rotation of the hub's key (every MAC fails) and an
organization without a list. The job `access.candidate_rows` builds them right after the hub's start; the time it
takes after a restart and the first decision inside that window, which judges every candidate in the request, are
measured and printed - over 100 ms at this volume, a known violation recorded in the hub call inventory (V7), so they
decide no verdict here. The first decision after the job must answer within 100 ms and judge no verdict."""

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
from tests.platform.hub.orgs.support import PlatformLog, insert_platform_entries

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


@pytest.mark.usefixtures("estate")
def test_the_window_between_a_write_and_its_rebuild_after_the_answer_is_measured(
    keys: Keys, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Option (b) of ADR-1963 section 2: each write commits at its former cost and announces the lists it moved; the
    notification worker builds them right after the answer (`candidate_rows.after_answer`, run here on the test's
    thread as the worker runs it). Measured per write: the write's transaction (`write`), a decision inside the
    window - after the commit, before the worker ran (`inside`, a known violation of V7 when over 100 ms) -, the
    worker's rebuild (`window`: from the commit to the worker done) and the first decision after it, which must answer
    within 100 ms and judge no verdict."""
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    desk = _desk(keys)
    desk.online(keys.device, ROOM)
    desk.set_capacity(keys.device, ROOM)
    judged = Judged(monkeypatch)

    def create() -> None:
        assert desk.create(keys.bill.scene.writer).status_code == 200

    owner, now = _owner(keys), keys.hub.clock
    scene = keys.bill.scene
    log = PlatformLog()
    log.add("root", pub=b64u_encode(log.root.public_key().public_bytes_raw()))
    log.add("org_operator_subscriptions", org=keys.org, granted=False)
    insert_platform_entries(keys.hub.pool, log.entries, now())
    assert _build(keys) == 2
    create()

    def membership(_connection: object) -> None:
        scene.world.join(scene.draft, scene.world.user())  # two appends, each committed in its own transaction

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

    def platform_entry(connection: object) -> None:
        log.add("org_operator_subscriptions", org=keys.org, granted=True)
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
    lines, over = [], []
    for name, (work, ids) in writes.items():
        if name == "membership log entry":
            began = time.perf_counter()
            membership(None)
            spent = (time.perf_counter() - began) * 1000
        else:
            spent = _write(keys, work)
        inside = _decision(keys, caplog, create)
        began = time.perf_counter()
        assert candidate_rows.after_answer(ids, keys.hub) >= 1
        window = (time.perf_counter() - began) * 1000
        judged.verdicts = judged.releases = 0
        after = _decision(keys, caplog, create)
        assert (judged.verdicts, judged.releases) == (0, 0), name
        lines.append(
            f"E-87 write {name}: {spent:.1f} ms; a decision inside the window {inside:.1f} ms; the worker's rebuild"
            f" (the window) {window:.1f} ms; the first decision after it {after:.1f} ms"
        )
        if after >= BOUND * 1000:
            over.append(f"{name}: {after:.1f} ms")
    assert _stored(keys) == CANDIDATES
    print("\n" + "\n".join(lines))
    assert over == [], f"a first decision after the worker at 100 ms or more: {over}"
