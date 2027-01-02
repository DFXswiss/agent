"""ADR-1191 for `GET /v1/device/pull` at a volume like production's: every single pull within the maximum at the hub.

Production measured the pull at almost 70 statements per request and over 100 ms for nearly every one of them, most
pulls of the platform devices finding nothing new. The estate here: one device that reads `SCOPES` scopes (the org
scope and `SCOPES - 1` workgroups, about what a platform device reads), every scope but one empty workgroup holding
`PER_SCOPE` stored events beyond the scene's own (copies of a stored event of the scope, `SEED`), so the event table
holds about a million rows. Measured, `RUNS` warm pulls in the runner's form (cursors, no `kinds`) per case, each single
request by the hub's own timer (`agent_hub.http.timing`, the line `hub.request ... ms= ... statements=`, ADR-1191
section 2): a pull that finds nothing new and a pull with `NEWS` new events in each of two scopes; each case with the
pull as it is and, for the comparison, with the reads per scope from before the change (`pull_before`). Every pull as it
is must hold the bound. Besides, the pull of a runner that names the kinds of its consumers and asks for the heads,
`BACKLOG` events behind in two scopes: once where none of them is of its kinds (nothing is returned, whatever their
number), and once where all are (full pages). The figures and the statements of one request of each case are printed
(`pytest -s`).

Before the first timed request the seeded tables are vacuumed and analyzed and the server is quieted
(`tests.platform.hub.quiet`). Marked `timing` like the other volume tests of the hub.
"""

from __future__ import annotations

import logging
import re
import statistics
from collections import Counter
from uuid import UUID

import pytest

from agent_hub.device import pull
from agent_hub.events.notify import HINTED_KINDS
from agent_hub.http import maximum, timing
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.device.test_pull_statements import Estate, pull_before
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet

pytestmark = pytest.mark.timing

SCOPES = 20
PER_SCOPE = 50_000
RUNS = 100
NEWS = 20
BACKLOG = 40_000
BOUND_MS = maximum.of_ms("GET /v1/device/pull")
HUB_LINE = re.compile(
    r"hub\.request method=GET route=/v1/device/pull kind=plain status=200 ms=([0-9.]+) max_ms=[0-9.]+ budget=\w+"
    r" statements=(\d+) db_ms=([0-9.]+)"
)
"""The hub's line of one pull (`agent_hub.http.timing.RequestClock`)."""
OWNER = "GET /v1/device/pull"
SEED = """
INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id, author_id, author_kind,
  kind, ref, epoch, ts, lh, header_text, ct, sig, size, origin_device_id, origin_seq, received_at)
SELECT t.scope_id, h.seq + g, md5(t.scope_id::text || '-' || g)::uuid, t.scope, t.org_id, t.wg_id, t.task_id,
  t.session_id, t.author_id, t.author_kind, t.kind, t.ref, t.epoch, t.ts, t.lh, t.header_text, t.ct, t.sig, t.size,
  NULL, NULL, t.received_at
FROM hub.scope_head h
  JOIN LATERAL (SELECT * FROM hub.event e WHERE e.scope_id = h.scope_id
    AND e.kind NOT IN ('browser.action', 'settings.skills') ORDER BY e.scope_seq DESC LIMIT 1) t ON true
  CROSS JOIN generate_series(1, %(per_scope)s) g
WHERE h.scope_id = ANY(%(scopes)s)
"""
HEADS = """
UPDATE hub.scope_head h SET seq = e.seq FROM (SELECT scope_id, max(scope_seq) AS seq FROM hub.event
  WHERE scope_id = ANY(%(scopes)s) GROUP BY scope_id) e WHERE e.scope_id = h.scope_id
"""


@pytest.fixture
def estate(world: World, fleet: Fleet, migrated_db: HubDatabase) -> Estate:
    """The device with its `SCOPES` scopes and the seeded events (module docstring); the bulk insert runs as marked
    fixture setup (`tests/platform/hub/statement_budget.py`): the test's own SQL, not hub work."""
    found = Estate(world, fleet, extra_wgs=SCOPES - 2)
    scopes = [UUID(found.found.scene.org), UUID(found.found.scene.wg), *(UUID(wg) for wg in found.extra)]
    with statement_budget.fixture_setup("estate"), world.hub.pool.connection() as connection:
        connection.autocommit = True
        connection.execute(SEED, {"per_scope": PER_SCOPE, "scopes": scopes})
        connection.execute(HEADS, {"scopes": scopes})
    quiet(migrated_db, "hub.event", "hub.scope_head")
    return found


@pytest.fixture
def stored_kinds(estate: Estate) -> frozenset[str]:
    """The kinds of the seeded events (the test's own read of the volume, marked like the bulk insert)."""
    with statement_budget.fixture_setup("stored_kinds"):
        rows = estate.world.rows(
            "SELECT DISTINCT e.kind FROM hub.scope_head h JOIN hub.event e ON e.scope_id = h.scope_id"
            " AND e.scope_seq > h.seq - 100"
        )
    return frozenset(str(row[0]) for row in rows)


def _cursors(estate: Estate, news: int) -> list[str]:
    """The runner's cursors of the device, one per scope it reads (0 for the scope without events): every scope at its
    head, the first two that have events `news` behind."""
    scopes = sorted([estate.found.scene.org, estate.found.scene.wg, *estate.extra])
    rows = estate.world.rows("SELECT scope_id, seq FROM hub.scope_head WHERE scope_id = ANY(%s::uuid[])", scopes)
    heads = {str(row[0]): int(row[1]) for row in rows}
    behind = [scope for scope in scopes if heads.get(scope, 0) > news][:2] if news else []
    return [f"{scope}:{heads.get(scope, 0) - (news if scope in behind else 0)}" for scope in scopes]


def _shapes() -> Counter[str]:
    return Counter(
        {item.shape.text: item.count for item in timing.TIMINGS.snapshot().statements if item.owner == OWNER}
    )


def _case(
    estate: Estate,
    fleet: Fleet,
    caplog: pytest.LogCaptureFixture,
    name: str,
    news: int,
    *,
    kinds: frozenset[str] | None = None,
    found_events: tuple[int, bool] | None = None,
) -> list[tuple[float, int, float]]:
    client = fleet.client(estate.device)
    params: dict[str, object] = {"cursor": _cursors(estate, news)}
    if kinds is not None:
        params |= {"kinds": ",".join(sorted(kinds)), "heads": "true"}
    answer = client.get("/v1/device/pull", params=params).json()  # warm, and the read log's window
    if found_events is None:
        assert (len(answer["events"]), answer["more"]) == (2 * news, False)
    else:
        most, more = found_events
        assert answer["more"] is more
        assert (0 < len(answer["events"]) <= most) if most else answer["events"] == []
        assert len(answer["heads"]) == SCOPES
    caplog.clear()
    before = _shapes()
    client.get("/v1/device/pull", params=params)
    listed = _shapes() - before
    for _ in range(RUNS - 1):
        assert client.get("/v1/device/pull", params=params).status_code == 200
    found = [
        (float(m.group(1)), int(m.group(2)), float(m.group(3)))
        for record in caplog.records
        if (m := HUB_LINE.search(record.getMessage())) is not None
    ]
    assert len(found) == RUNS
    ordered = sorted(item[0] for item in found)
    over = sum(item[0] > BOUND_MS for item in found)
    print(
        f"\n{OWNER} {name}: scopes={SCOPES} events={(SCOPES - 1) * PER_SCOPE} runs={RUNS}"
        f" statements={found[0][1]} p50_ms={statistics.median(ordered):.2f} max_ms={ordered[-1]:.2f}"
        f" db_ms_max={max(item[2] for item in found):.2f} over_maximum={over}"
    )
    for text, count in sorted(listed.items(), key=lambda item: -item[1]):
        print(f"  {count} x {text[:110]}")
    return found


def test_every_pull_holds_the_bound_at_volume(
    estate: Estate,
    stored_kinds: frozenset[str],
    fleet: Fleet,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    # the comparison first: `scripts/measure_response_time.py` enters the newest answer, which must be the pull as it is
    with monkeypatch.context() as patched:
        patched.setattr(pull, "pull_page", pull_before)
        for name, news in (("nothing new", 0), ("news", NEWS)):
            _case(estate, fleet, caplog, f"{name} (reads per scope, before)", news)
    now = {name: _case(estate, fleet, caplog, name, news) for name, news in (("nothing new", 0), ("news", NEWS))}
    others, theirs = HINTED_KINDS - stored_kinds, HINTED_KINDS | stored_kinds
    for name, kinds, expected in (
        ("backlog of other kinds", others, (0, False)),
        ("backlog of its kinds", theirs, (200, True)),
    ):
        now[name] = _case(estate, fleet, caplog, name, BACKLOG, kinds=kinds, found_events=expected)
    for name, found in now.items():
        assert max(item[0] for item in found) <= BOUND_MS, name
