"""MIG-01 for migration `20261229142415_owner_head_write_repairs` (ADR-695, addendum of 2026-12-29): on the schema
before it, real PostgreSQL. A merge request that waited in GitHub's merge queue when `20261229120000_owner_head_writes`
was applied may rest on a merge owner's exemption no column recorded; the repair marks each such request still waiting
`owner_exempt`, so its next look asks the owner's authority again (`agent_hub.merging.executor._owner_gone`) and a
revocation takes it out of the queue (Review 2 of #4172 at 1735f402, finding 4). A request enqueued after that
migration keeps what its own assessment wrote, and an ended or not enqueued one stays false.

MIG-01 for migration `20261229174114_owner_head_live_requests` as well: the same mark for a request of the merge queue
that the executor holds `running` at the migration (Review 2 of #4403 at 4eea3ae2, finding 1), whether or not the repair
before ran first, so the lease's end puts it back to `queued` with the mark and its next look asks the authority."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from agent_hub.merging import executor
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "20261229142415_owner_head_write_repairs"
LIVE = "20261229174114_owner_head_live_requests"
REQUEST = (
    "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
    " idempotency_key, state, reason, merge_sha, created_at, updated_at, ended_at, enqueued_at, looked_at)"
    " VALUES (%s, %s, %s, 'owner/core', %s, 'main', %s, 'hub', 'auto_merge', %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


def _migrate(hub_db: HubDatabase, tmp_path: Path, *, through: bool, name: str = NAME) -> tuple[str, int]:
    """`agent-hub migrate` with the migrations before `name`, or (`through`) up to and with it."""
    directory = tmp_path / f"{'through' if through else 'previous'}-{name}"
    directory.mkdir()
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.stem < name or (through and path.stem == name):
            shutil.copy(path, directory / path.name)
    return run_migrate(hub_db.migrate_env(), directory=directory)


def test_a_request_in_the_merge_queue_before_the_record_is_asked_again_at_its_next_look(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    """Red without the repair: the request enqueued before `20261229120000_owner_head_writes` kept the column's default
    false, so `_owner_gone` never asked the owner's authority again while GitHub's merge queue held it."""
    assert _migrate(hub_db, tmp_path, through=False)[1] == 0
    org, wg = uuid7(), uuid7()
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        [(applied,)] = owner.execute(
            "SELECT applied_at FROM hub.schema_version WHERE version = 20261229120000"
        ).fetchall()
        before, after = applied - timedelta(hours=1), applied + timedelta(hours=1)
        rows: dict[str, UUID] = {}
        cases: list[tuple[str, str, str | None, datetime | None]] = [
            ("enqueued before", "queued", "enqueued", before),
            ("enqueued after", "queued", "enqueued", after),
            ("waiting", "queued", None, None),
            ("merged", "merged", None, None),
        ]
        for number, (name, state, reason, enqueued) in enumerate(cases, start=1):
            rows[name] = uuid7()
            merged = state == "merged"
            at = datetime(2026, 12, 29, 9, 0, tzinfo=UTC)
            owner.execute(
                REQUEST,
                (
                    rows[name],
                    org,
                    wg,
                    number,
                    "a" * 40,
                    f"key-{number}-repairs",
                    state,
                    reason,
                    "b" * 40 if merged else None,
                    at,
                    at,
                    at if merged else None,
                    enqueued,
                    enqueued,
                ),
            )
    assert _migrate(hub_db, tmp_path, through=True)[1] == 0
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        found = dict(owner.execute("SELECT id, owner_exempt FROM hub.merge_request").fetchall())
    assert found == {
        rows["enqueued before"]: True,
        rows["enqueued after"]: False,
        rows["waiting"]: False,
        rows["merged"]: False,
    }


LIVE_REQUEST = (
    "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
    " idempotency_key, state, reason, merge_sha, created_at, updated_at, ended_at, enqueued_at, looked_at,"
    " lease_until, claim_id, owner_exempt)"
    " VALUES (%(id)s, %(org)s, %(wg)s, 'owner/core', %(number)s, 'main', %(head)s, 'hub', 'auto_merge', %(key)s,"
    " %(state)s, %(reason)s, %(merge)s, %(at)s, %(at)s, %(ended)s, %(enqueued)s, %(enqueued)s, %(lease)s,"
    " %(claim)s, %(exempt)s)"
)
LEASE = datetime(2026, 12, 29, 9, 2, tzinfo=UTC)
"""The lease of every claimed request of `test_a_claimed_request_of_the_merge_queue_keeps_the_owner_check`."""
Case = tuple[str, str, str | None, bool, bool]
LIVE_CASES: list[Case] = [
    # name, state, enqueued (before or after `20261229120000_owner_head_writes`), mark before, mark after
    ("claimed, enqueued before", "running", "before", False, True),
    ("waiting, enqueued before", "queued", "before", False, True),
    ("marked already", "queued", "before", True, True),
    ("claimed, enqueued after", "running", "after", False, False),
    ("claimed, not enqueued", "running", None, False, False),
    ("merged, enqueued before", "merged", "before", False, False),
]


def _live_request(owner: Any, number: int, case: Case, applied: datetime) -> UUID:
    """One request of `LIVE_CASES`, each of its own organization, so every claimed one holds its own base."""
    _name, state, enqueued, exempt, _after = case
    at, merged = datetime(2026, 12, 29, 9, 0, tzinfo=UTC), state == "merged"
    shift = {"before": -timedelta(hours=1), "after": timedelta(hours=1)}
    found = uuid7()
    owner.execute(
        LIVE_REQUEST,
        {
            "id": found,
            "org": uuid7(),
            "wg": uuid7(),
            "number": number,
            "head": "a" * 40,
            "key": f"key-{number}-live",
            "state": state,
            "reason": "enqueued" if enqueued else None,
            "merge": "b" * 40 if merged else None,
            "at": at,
            "ended": at if merged else None,
            "enqueued": None if enqueued is None else applied + shift[enqueued],
            "lease": LEASE if state == "running" else None,
            "claim": uuid7() if state == "running" else None,
            "exempt": exempt,
        },
    )
    return found


@pytest.mark.parametrize("repaired", [True, False], ids=["after the repair before", "with the repair before"])
def test_a_claimed_request_of_the_merge_queue_keeps_the_owner_check(
    hub_db: HubDatabase, tmp_path: Path, *, repaired: bool
) -> None:
    """Red without `20261229174114_owner_head_live_requests`: a request of the merge queue enqueued before the record
    and claimed (`running`, `executor._take`) when the repair before ran kept the default false; a crash, then the
    lease's end (`executor._EXPIRED`) put it back to `queued` in the merge queue unmarked, and its looks never asked
    the owner's authority again (`executor._owner_gone`). `repaired`: the rows exist only after the repair before ran,
    else before it, so both run in one migration."""
    assert _migrate(hub_db, tmp_path, through=False, name=LIVE if repaired else NAME)[1] == 0
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        [(applied,)] = owner.execute(
            "SELECT applied_at FROM hub.schema_version WHERE version = 20261229120000"
        ).fetchall()
        rows = {case[0]: _live_request(owner, n, case, applied) for n, case in enumerate(LIVE_CASES, start=1)}
    assert _migrate(hub_db, tmp_path, through=True, name=LIVE)[1] == 0
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        found = dict(owner.execute("SELECT id, owner_exempt FROM hub.merge_request").fetchall())
    assert found == {rows[name]: after for name, *_rest, after in LIVE_CASES}
    assert run_migrate(hub_db.migrate_env())[1] == 0  # every later migration: the executor's statements meet theirs
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        # the crash's claims end: back to `queued`, the request of the merge queue still in it and marked
        recovered = {
            row[executor.ID]: row
            for row in owner.execute(executor._EXPIRED, {"now": LEASE + timedelta(seconds=1)}).fetchall()
        }
        claimed = recovered[rows["claimed, enqueued before"]]
        assert (claimed[executor.STATE], claimed[executor.REASON]) == ("queued", "enqueued")
        assert claimed[executor.ENQUEUED_AT] is not None
        # its look asks the owner's authority, which holds no pull request the hub does not keep: out of the queue
        assert executor._owner_gone(owner, claimed, None, LEASE, []) is True
        # a request its own assessment enqueued without the exemption is never asked
        assert executor._owner_gone(owner, recovered[rows["claimed, enqueued after"]], None, LEASE, []) is False
        assert set(recovered) == {rows[name] for name, state, *_rest in LIVE_CASES if state == "running"}
