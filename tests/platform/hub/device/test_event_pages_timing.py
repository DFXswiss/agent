"""ADR-1191 for `GET /v1/scopes/{scope_id}/events` and the pages of `GET /v1/device/pull` at a volume like production's:
every single request within the maximum at the hub, and so every statement behind it.

The volume (`SEED`): `ROWS` events of one workgroup scope beyond the scene's own, copies of one stored event with their
own position, kind, task, session, `ref` and content. `FOREIGN` other scopes receive as many at the same time, so the
rows of a scope lie between those of others, as in production, and never side by side. One task and one session hold a
fifth of the scope's events, the others are spread over many; most events are of the kinds a running session writes, and
one in a hundred is a title, an operation's parameters or a whiteboard entry, so the kinds a view asks for lie far
apart; one in fifty has a content of `LARGE` bytes.

Measured by the hub's own timer (`agent_hub.http.timing`, the line `hub.request ... ms=`, section 2): each case is read
page by page as its reader does until `limit` events are held or the scope ends, `RUNS` times, so the connections of the
pool also run the plans PostgreSQL keeps after some executions. No request may pass the bound; a request holds its
statements (`db_ms`), so none of those does either.

The newest events of production lie on pages no VACUUM has seen yet (`hub.event` is vacuumed after 10,000 inserts),
and there a search that an index answers alone reads the table for every entry.
`test_rows_no_vacuum_has_seen_hold_the_bound` seeds that (`FRESH_SEED`): no VACUUM at all, and the layout that costs a
page most. Every `PERIOD` positions a stretch holds nothing a read serves (`ci.check`, `browser.action` and rows a
cleanup removed, longer than a window of `agent_hub.events.read`), so the page searches by kind, and before and behind
it lie at least 51 events of each of some 50 kinds, spread evenly, each on a page of its own.
"""

from __future__ import annotations

import logging
import re
import statistics
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.device.pull import WG_KINDS
from agent_hub.events import read, watched
from agent_hub.http import maximum, timing
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase, uuid7
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet

pytestmark = pytest.mark.timing

ROWS = 310_000  # so each of the three rare kinds has more than the 1,000 events a read of `READS` asks for
FOREIGN = 2
LARGE = 60_000
RUNS = 20
BOUND_MS = maximum.DEFAULT_MS
NEWEST = 9_999_999_999_999_999
TASK, SESSION = str(uuid7()), str(uuid7())  # the device pull takes no other version
HUB_LINE = re.compile(
    r"hub\.request method=GET route=(/v1/scopes/\{scope_id\}/events|/v1/device/pull) kind=plain status=200 ms=([0-9.]+)"
    r" max_ms=[0-9.]+ budget=\w+ statements=(\d+) db_ms=([0-9.]+)"
)
SEED = """
INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id, author_id, author_kind,
  kind, ref, epoch, ts, lh, header_text, ct, sig, size, origin_device_id, origin_seq, received_at)
SELECT p.scope_id, h.seq + g, gen_random_uuid(), t.scope, t.org_id, p.scope_id,
  CASE WHEN g %% 5 = 0 AND p.scope_id = h.scope_id THEN %(task)s::uuid
    ELSE md5(p.scope_id || 't' || g / 200)::uuid END,
  CASE WHEN g %% 5 = 0 AND p.scope_id = h.scope_id THEN %(session)s::uuid
    ELSE md5(p.scope_id || 's' || g / 100)::uuid END,
  t.author_id, t.author_kind,
  CASE WHEN g %% 100 = 0 THEN (ARRAY['task.meta', 'operation.params', 'whiteboard.entry'])[1 + (g / 100) %% 3]
    ELSE (ARRAY['session.tool', 'session.hook', 'session.output', 'session.file', 'workvm.run', 'prompt'])[1 + g %% 6]
    END,
  CASE WHEN g %% 100 = 0 THEN md5('r' || g)::uuid::text ELSE '' END,
  t.epoch, t.ts, t.lh, t.header_text, c.ct, t.sig, octet_length(c.ct), NULL, NULL, t.received_at
FROM hub.scope_head h
  JOIN LATERAL (SELECT * FROM hub.event e WHERE e.scope_id = h.scope_id ORDER BY e.scope_seq DESC LIMIT 1) t ON true
  CROSS JOIN (SELECT n AS g, s.scope_id FROM generate_series(1, %(rows)s) AS n
    CROSS JOIN unnest(%(scope)s || %(foreign)s::uuid[]) AS s(scope_id) ORDER BY n) p
  CROSS JOIN LATERAL (SELECT decode(repeat(md5(g::text),
    CASE WHEN g %% 50 = 5 THEN %(large)s / 16 ELSE 10 + g %% 60 END), 'hex') AS ct) c
WHERE h.scope_id = %(scope)s
"""
HEAD = "UPDATE hub.scope_head SET seq = seq + %(rows)s WHERE scope_id = %(scope)s"
FRESH_ROWS, PERIOD = 30_000, 5_000
CHECKS, WATCHED, REMOVED, SERVED = 2_000, 2_300, 2_600, 2_900
"""Where in each period `ci.check`, `browser.action` and the removed rows begin and the served events go on."""
EVERY = sorted(read.KINDS - watched.KINDS)
FRESH_SEED = """
INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id, author_id, author_kind,
  kind, ref, epoch, ts, lh, header_text, ct, sig, size, origin_device_id, origin_seq, received_at)
SELECT s.scope_id, h.seq + g, gen_random_uuid(), t.scope, t.org_id, s.scope_id,
  CASE WHEN s.scope_id = h.scope_id THEN %(task)s::uuid ELSE s.scope_id END,
  CASE WHEN s.scope_id = h.scope_id THEN %(session)s::uuid ELSE s.scope_id END, t.author_id, t.author_kind,
  CASE WHEN g %% %(period)s >= %(checks)s AND g %% %(period)s < %(watched)s THEN 'ci.check'
    WHEN g %% %(period)s >= %(watched)s AND g %% %(period)s < %(served)s THEN 'browser.action'
    ELSE (%(kinds)s::text[])[1 + g %% cardinality(%(kinds)s::text[])] END,
  '', t.epoch, t.ts, t.lh, t.header_text, c.ct, t.sig, octet_length(c.ct), NULL, NULL, t.received_at
FROM hub.scope_head h
  JOIN LATERAL (SELECT * FROM hub.event e WHERE e.scope_id = h.scope_id ORDER BY e.scope_seq DESC LIMIT 1) t ON true
  CROSS JOIN generate_series(1, %(rows)s) AS g CROSS JOIN unnest(%(scope)s || %(foreign)s::uuid[]) AS s(scope_id)
  CROSS JOIN LATERAL (SELECT decode(repeat(md5(g::text), 30 + g %% 60), 'hex') AS ct) c
WHERE h.scope_id = %(scope)s ORDER BY g
"""
REMOVE = """
DELETE FROM hub.event WHERE scope_id = %(scope)s AND kind = 'browser.action' AND scope_seq > %(base)s
  AND (scope_seq - %(base)s) %% %(period)s >= %(removed)s
"""
TABLE = "SELECT relallvisible, reltuples FROM pg_catalog.pg_class WHERE oid = 'hub.event'::regclass"


def _table(admin: psycopg.Connection[Any]) -> tuple[int, int]:
    """The pages of `hub.event` a VACUUM marked all-visible, and its rows at the last ANALYZE."""
    row = admin.execute(TABLE).fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


@pytest.fixture
def scene(world: World, migrated_db: HubDatabase) -> Scene:
    """The scene with its volume (module docstring); the bulk insert runs as marked fixture setup
    (`tests/platform/hub/statement_budget.py`): the test's own SQL, not hub work."""
    found = org_device_scene(world)
    assert found.post(found.writer, found.wg_event(found.writer)).status_code == 200
    foreign = [uuid4() for _ in range(FOREIGN)]
    given: dict[str, Any] = {"rows": ROWS, "large": LARGE, "scope": UUID(found.wg), "foreign": foreign}
    given |= {"task": TASK, "session": SESSION}
    with statement_budget.fixture_setup("scene"), world.hub.pool.connection() as connection, connection.transaction():
        connection.execute(SEED, given)
        connection.execute(HEAD, given)
    quiet(migrated_db, "hub.event", "hub.scope_head")
    return found


def _walk(client: Any, scope: str, query: dict[str, Any]) -> tuple[int, int]:
    """The pages of the events route until `limit` events are held or none is left; the events and the requests."""
    way, following = ("before", "next_before") if "before" in query else ("after", "next_after")
    left, place, requests = int(query["limit"]), query[way], 0
    while left > 0 and place is not None:
        params = {**query, "limit": str(left), way: str(place)}
        response = client.get(f"/v1/scopes/{scope}/events", params=params, extensions={"contract": False})
        assert response.status_code == 200, (query, response.text)
        answer = response.json()
        assert answer["events"], (query, requests)
        assert answer.get("short", False) == (answer[following] is not None and len(answer["events"]) < left)
        left, place, requests = left - len(answer["events"]), answer[following], requests + 1
    return int(query["limit"]) - left, requests


def _pull(client: Any, scope: str, query: dict[str, Any]) -> tuple[int, int]:
    """Five pages of the device pull, or fewer when nothing is left."""
    place, more, held, requests = int(query["after"]), True, 0, 0
    rest = {name: value for name, value in query.items() if name != "after"}
    while more and requests < 5:
        params = {**rest, "cursor": f"{scope}:{place}"}
        response = client.get("/v1/device/pull", params=params, extensions={"contract": False})
        assert response.status_code == 200, (query, response.text)
        answer = response.json()
        assert answer["events"], (query, requests)
        more, place = answer["more"], answer["events"][-1]["scope_seq"]
        held, requests = held + len(answer["events"]), requests + 1
    return held, requests


CHAT = "prompt,session.output,session.tool,session.hook,session.file,workvm.run,operation.params"
READS: dict[str, dict[str, Any]] = {
    "titles of the scope": {"kinds": "task.meta", "before": NEWEST, "limit": 1000},
    "whiteboard of the scope": {"kinds": "whiteboard.entry,whiteboard.edit", "before": NEWEST, "limit": 1000},
    "titles of the long task": {"kinds": "task.meta", "task": TASK, "before": NEWEST, "limit": 1000},
    "operations of the long task": {
        "kinds": "operation.params,operation.result",
        "task": TASK,
        "before": NEWEST,
        "limit": 1000,
    },
    "chat of the long task": {"kinds": CHAT, "task": TASK, "before": NEWEST, "limit": 200},
    "chat of the long session": {"kinds": CHAT, "session": SESSION, "before": NEWEST, "limit": 200},
    "every kind, forwards": {"after": 100, "limit": 1000},
    "every kind, backwards": {"before": NEWEST, "limit": 1000},
}
PULLS: dict[str, dict[str, Any]] = {
    "the runner's pull, 20 new events": {"after": ROWS - 20, "limit": 200},
    "the runner's pull, far behind": {"after": 100, "limit": 200},
    "the runner's pull, large pages": {"after": ROWS // 2, "limit": 1000},
    "the begin's kinds": {"after": 0, "kinds": "task.meta,whiteboard.entry", "limit": 1000},
    "one task": {"after": 0, "kinds": "prompt,session.output", "task": TASK, "limit": 200},
}


def _judged(
    name: str, walk: Any, client: Any, scope: str, queries: list[dict[str, Any]], *, caplog: pytest.LogCaptureFixture
) -> list[float]:
    """Reads each of `queries` with `walk` and prints the figures of its requests at the hub; those over the bound."""
    caplog.clear()
    asked = [walk(client, scope, query) for query in queries]
    found = [
        (float(m.group(2)), int(m.group(3)), float(m.group(4)))
        for record in caplog.records
        if (m := HUB_LINE.search(record.getMessage())) is not None
    ]
    assert len(found) == sum(requests for _held, requests in asked)
    assert walk is _pull or min(held for held, _requests in asked) == queries[0]["limit"], name
    ordered = sorted(item[0] for item in found)
    print(
        f"\n{name}: requests={len(found)} pages={max(item[1] for item in asked)}"
        f" events={max(item[0] for item in asked)} statements_max={max(item[1] for item in found)}"
        f" p50_ms={statistics.median(ordered):.2f} max_ms={ordered[-1]:.2f}"
        f" db_ms_max={max(item[2] for item in found):.2f} over_maximum={sum(ms > BOUND_MS for ms in ordered)}"
    )
    return [ms for ms in ordered if ms > BOUND_MS]


def test_every_page_holds_the_bound_at_volume(scene: Scene, fleet: Fleet, caplog: pytest.LogCaptureFixture) -> None:
    assert set(CHAT.split(",")) <= WG_KINDS
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    browser, device = scene.reader.browser, fleet.client(scene.device)
    over: dict[str, list[float]] = {}
    for walk, client, cases in ((_walk, browser, READS), (_pull, device, PULLS)):
        for name, query in cases.items():
            over[name] = _judged(name, walk, client, scene.wg, [query] * RUNS, caplog=caplog)
    assert not {name: found for name, found in over.items() if found}


@pytest.fixture
def fresh(world: World, migrated_db: HubDatabase) -> Iterator[tuple[Scene, int]]:
    """The scene with `FRESH_SEED` and the position it begins behind. Never `quiet`, whose VACUUM would set the
    visibility map this is about: autovacuum is off for the table instead, and `ANALYZE` and `CHECKPOINT` keep the
    seed's own work out of the measurement."""
    found = org_device_scene(world)
    assert found.post(found.writer, found.wg_event(found.writer)).status_code == 200
    given: dict[str, Any] = {"rows": FRESH_ROWS, "scope": UUID(found.wg), "foreign": [uuid4(), uuid4()], "kinds": EVERY}
    given |= {"task": TASK, "session": SESSION, "period": PERIOD, "checks": CHECKS, "watched": WATCHED}
    given |= {"removed": REMOVED, "served": SERVED}
    with migrated_db.admin() as admin:
        admin.execute("ALTER TABLE hub.event SET (autovacuum_enabled = false)")
        row = admin.execute("SELECT seq FROM hub.scope_head WHERE scope_id = %(scope)s", given).fetchone()
        assert row is not None
        base = int(row[0])
        with admin.transaction():
            admin.execute(FRESH_SEED, given)
            admin.execute(HEAD, given)
        with admin.transaction():
            admin.execute("SET LOCAL hub.prune = 'browser.action'")
            removed = admin.execute(REMOVE, {**given, "base": base}).rowcount
        assert removed == (SERVED - REMOVED) * FRESH_ROWS // PERIOD
        admin.execute("ANALYZE hub.event")
        admin.execute("CHECKPOINT")
        yield found, base
        assert _table(admin)[0] == 0  # no VACUUM came between
        admin.execute("ALTER TABLE hub.event RESET (autovacuum_enabled)")


FRESH_READS: dict[str, dict[str, Any]] = {
    "every kind, forwards": {"after": WATCHED - 1, "limit": 200},
    "every kind, backwards": {"before": SERVED, "limit": 200},
    "every kind but the mass ones": {
        "kinds": ",".join(sorted(set(EVERY) - read.MASS_KINDS - {"ci.check"})),
        "after": CHECKS - 1,
        "limit": 1000,
    },
    "every kind of the task": {"task": TASK, "after": WATCHED - 1, "limit": 200},
    "every kind of the session": {"session": SESSION, "before": SERVED, "limit": 200},
}
FRESH_PULLS: dict[str, dict[str, Any]] = {"the runner's pull": {"after": CHECKS - 1, "limit": 200}}
"""Each begins at the edge of a stretch, as the position within a period."""


def test_rows_no_vacuum_has_seen_hold_the_bound(
    fresh: tuple[Scene, int], fleet: Fleet, migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    """Every request that meets a stretch without a match on rows no VACUUM has seen (module docstring), `RUNS` per
    case, each beginning at another stretch than the one before."""
    scene, base = fresh
    assert len(EVERY) * (read.SEGMENT_EVENTS + 1) <= CHECKS + PERIOD - SERVED  # enough of each kind between stretches
    assert min(WATCHED - CHECKS, SERVED - WATCHED) > read.WINDOW
    with migrated_db.admin() as admin:
        visible, rows = _table(admin)
    assert visible == 0
    assert rows > FRESH_ROWS
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    browser, device = scene.reader.browser, fleet.client(scene.device)
    over: dict[str, list[float]] = {}
    for walk, client, cases in ((_walk, browser, FRESH_READS), (_pull, device, FRESH_PULLS)):
        for name, query in cases.items():
            way = "before" if "before" in query else "after"
            starts = [base + run % (FRESH_ROWS // PERIOD - 1) * PERIOD + query[way] for run in range(RUNS)]
            if way == "before":
                starts = [start + PERIOD for start in starts]  # a whole period lies below
            queries = [{**query, way: start} for start in starts]
            over[name] = _judged(name, walk, client, scene.wg, queries, caplog=caplog)
    assert not {name: found for name, found in over.items() if found}
