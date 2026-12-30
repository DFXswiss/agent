"""U-HUB-repos (timing, rule E-87, ADR-1191 section 6): the two writes of the watched list that the removal of the
device reader changed (`POST /v1/orgs/{org}/repo-watches`, `POST /v1/orgs/{org}/repo-watches/{id}/remove`, which no
longer ask for the reader of the organization) answer within the maximum each at a volume like production's: an
organization with 40 active entries beside 20 000 removed ones (a removal is a mark, E-66) and 2 000 further devices
that announced the removed reader's feature."""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest

from agent_hub.http import maximum
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet

from .test_repos import SEALED, watches_path

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
ACTIVE = 40
REMOVED = 20_000
DEVICES = 2_000
SEEDED = ("hub.repo_watch", "hub.device", "hub.principal")
"""The tables `_estate` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""

_WATCHES = """
INSERT INTO hub.repo_watch (id, org_id, wg_id, epoch, sealed, added_by, added_at, removed_by, removed_at)
SELECT gen_random_uuid(), %(org)s, %(wg)s, 1, %(sealed)s, %(admin)s, %(t0)s - i * interval '1 minute',
  CASE WHEN i > %(active)s THEN %(admin)s::uuid END, CASE WHEN i > %(active)s THEN %(t0)s END
FROM generate_series(1, %(count)s) i
"""
_DEVICES = """
WITH made AS (
  INSERT INTO hub.principal (id, kind, created_at)
  SELECT gen_random_uuid(), 'device', %(t0)s FROM generate_series(1, %(count)s) RETURNING id
)
INSERT INTO hub.device (id, kind, kem_pub, sig_pub, state, enrolled_at, agent_version, os, arch, capacity, updated_at,
  features)
SELECT id, 'platform', sha256(('k' || id::text)::bytea), sha256(('s' || id::text)::bytea), 'active', %(t0)s, '0.1.0',
  'macos', 'arm64', '{}'::jsonb, %(t0)s, ARRAY['central.repo_overview'] FROM made
"""


def _estate(desk: Desk) -> None:
    scene, t0 = desk.scene, desk.hub.clock()
    values = {
        "org": scene.org,
        "wg": scene.wg,
        "admin": scene.admin.id,
        "sealed": SEALED,
        "t0": t0,
        "active": ACTIVE,
        "count": ACTIVE + REMOVED,
    }
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(_WATCHES, values)
        connection.execute(_DEVICES, {"t0": t0, "count": DEVICES})
        connection.execute("ANALYZE hub.repo_watch, hub.device, hub.principal")


def _timed(call: Callable[[], object]) -> float:
    started = time.perf_counter()
    call()
    return time.perf_counter() - started


@pytest.mark.timing
def test_the_watched_list_writes_answer_within_the_maximum_at_production_volume(
    desk: Desk, migrated_db: HubDatabase
) -> None:
    _estate(desk)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    admin = desk.scene.admin.browser
    added, removed = 0.0, 0.0
    for _ in range(TRIES):
        watch = new_id()
        body = {"id": watch, "wg_id": desk.scene.wg, "epoch": 1, "sealed": SEALED}
        added = max(added, _timed(lambda: _ok(admin.post(watches_path(desk), json=body))))  # noqa: B023
        target = f"{watches_path(desk)}/{watch}/remove"
        removed = max(removed, _timed(lambda: _ok(admin.post(target, json={}))))  # noqa: B023
    figures = {
        "POST /v1/orgs/{org}/repo-watches": added,
        "POST /v1/orgs/{org}/repo-watches/{id}/remove": removed,
    }
    print("\n".join(f"E-87 {name}: {seconds * 1000:.1f} ms" for name, seconds in figures.items()))
    assert all(seconds < BOUND for seconds in figures.values()), figures


def _ok(response: object) -> None:
    assert getattr(response, "status_code", None) == 200, getattr(response, "text", response)
