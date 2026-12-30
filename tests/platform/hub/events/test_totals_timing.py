"""U-HUB-events (timing, rule E-87, ADR-1191 sections 2 and 6): the lists that name their total answer within the
maximum on every single call at a volume like production's: `GET /v1/orgs/{org}/invites` (also filtered),
`GET /v1/platform/invites` (every invitation, and a user's own ones), `GET /v1/workgroups/{wg}/logs`, the searches of
these two (`POST <list>/search`),
`GET /v1/workgroups/{wg}/agent-profiles`, `GET /v1/me/audit` and the history of a merge request in
`GET /v1/orgs/{org}/audit`.

The account audit is measured for four users over an audit of `AUDITED` rows: one whose few rows are the oldest of the
chain (the list once walked every newer row of everyone to find them), one with a fifth of all rows, one whose rows are
just more than a total counts and lie thinly over the whole audit, and one without a row; also in a window that ends
before the newest `PAST` rows. One row in 500 waited for its place in the chain, so its time is up to ten days older
than its neighbours' (`agent_hub.audit.readwait`).

The history has more rows than the hub reads for its total (`HISTORY_SCAN`), scattered over the whole audit, half of
them in a workgroup only the founder reads; `reader` reads the other half, still more rows than are read for a total.
Where the rows read do not settle the total, none is named. The history's statement is also timed cold, as its very
first execution, before any other statement read these rows, and may read no row it only counts from the table: how long
a read of the disk takes is the machine's, how many there are is the statement's.

The calls are measured at the hub (`HubTime`); the time at the client
holds the harness's own check of every answer and is printed only."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit import query as audit_query
from agent_hub.crypto.encoding import format_time
from agent_hub.events.tally import TOTAL_MAX
from agent_hub.http import limits, maximum
from tests.platform.hub import statement_budget
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import Actor, OrgDraft, World, new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import V7, HubTime, _at_hub

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
INVITED = 50_000
"""Invitations of each of the two organizations, and as many of the platform, one a minute."""
RARE = 20
"""The device invitations of the organization that invited none since: its oldest."""
QUERIED = 50_000
AUDITED = 1_000_000
FEW = 100
"""Rows of the user with few, the oldest of the audit."""
HISTORY = "a merge request"
"""The target of the history's rows, one in 90 of the audit after the oldest ones."""
PAST = 850_000
"""Rows of the audit newer than the end of the window far in the past, one a second."""
MORE = TOTAL_MAX + 1
"""The total of a list with more rows than it counts."""
SEEDED = ("hub.invite", "hub.log_query", "hub.audit", "hub.agent")

_BYTES = "decode(md5(concat(%(scope)s::text, %(org)s::text, i)), 'hex')"
_CODE = f"translate(rtrim(encode({_BYTES}, 'base64'), '='), '+/', '-_')"
_INVITES = f"""
INSERT INTO hub.invite (id, scope, kind, org_id, log_seq, created_by, created_at, expires_at, revoked_at)
SELECT {_CODE}, %(scope)s::text, CASE WHEN {{device}} THEN 'device' ELSE 'user' END, %(org)s::uuid,
  CASE WHEN %(scope)s::text = 'org' THEN 1 END, CASE WHEN i %% 2 = 0 THEN %(first)s ELSE %(second)s END::uuid,
  %(now)s - i * interval '1 minute', %(now)s - i * interval '1 minute' + interval '3 days',
  CASE WHEN i %% 5 = 0 THEN %(now)s END
FROM generate_series(1, %(count)s) i
"""
_QUERIES = f"""
INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id, logql,
  range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)
SELECT {V7}, 1, %(org)s::uuid, %(wg)s::uuid, {V7}, {V7}, %(user)s::uuid, {V7}, repeat('x', 300),
  %(now)s - interval '1 hour', %(now)s, 100, 'backward', 'ok', 3, %(now)s - i * interval '1 minute', %(now)s
FROM generate_series(1, %(count)s) i
"""
_AUDIT = """
WITH head AS (SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1)
INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, target_kind, target_id, agent_id,
  detail, prev_hash, hash)
SELECT head.seq + i,
  %(now)s - (%(count)s - i + CASE WHEN i %% 500 = 3 THEN i::bigint * 7919 %% 864000 ELSE 0 END) * interval '1 second',
  CASE WHEN i <= %(few)s THEN %(sparse)s WHEN i %% 10 = 0 THEN %(heavy)s WHEN i %% 90 = 7 THEN %(medium)s
    ELSE %(other)s END::uuid, 'user',
  CASE WHEN i > %(few)s AND i %% 90 = 13 THEN 'pr.merge_request' ELSE 'read.org.audit' END, 'ok',
  CASE WHEN i > %(few)s AND i %% 10 <> 0 AND i %% 90 <> 7 THEN %(org)s::uuid END,
  CASE WHEN i > %(few)s AND i %% 180 = 13 THEN %(wg)s WHEN i > %(few)s AND i %% 180 = 103 THEN %(hidden)s END::uuid,
  CASE WHEN i > %(few)s AND i %% 90 = 13 THEN 'merge_request' END,
  CASE WHEN i > %(few)s AND i %% 90 = 13 THEN %(history)s END,
  CASE WHEN i > %(few)s AND i %% 10 = 1 THEN %(agent)s::uuid END, '{}'::jsonb,
  CASE WHEN i = 1 THEN head.hash ELSE encode(sha256(convert_to((head.seq + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((head.seq + i)::text, 'UTF8')), 'hex')
FROM head, generate_series(1, %(count)s) i
"""


class Estate:
    """The organization of `founder`, who holds the platform role; `heavy`, `medium` and `sparse` own rows of the
    audit."""

    def __init__(self, world: World, owner: psycopg.Connection[Any]) -> None:
        self.world = world
        self.draft: OrgDraft = world.public_org()
        self.founder = self.draft.founder
        self.heavy, self.medium, self.sparse, self.nobody = (world.user() for _ in range(4))
        self.reader = world.user()
        world.join(self.draft, self.reader)  # a member reads the default workgroup
        agent = stored_agent(world.hub, UUID(self.heavy.id)).agent_id
        now, org = world.hub.clock(), self.draft.id
        owner.execute(
            "INSERT INTO hub.platform_role (user_id, role, granted_seq) VALUES (%s, 'inviter', 1)", (self.founder.id,)
        )
        owner.execute("INSERT INTO hub.platform_policy (name, \"on\", seq) VALUES ('open_platform_invites', true, 1)")
        shared = {"now": now, "first": self.founder.id, "second": self.heavy.id, "count": INVITED}
        owner.execute(_INVITES.format(device="i %% 2 = 0"), {**shared, "scope": "org", "org": org})
        # an organization that invited devices only long ago: the oldest of its invitations
        self.settled: OrgDraft = world.public_org(self.founder)
        owner.execute(
            _INVITES.format(device="i > %(count)s - %(rare)s"),
            {**shared, "scope": "org", "org": self.settled.id, "rare": RARE},
        )
        owner.execute(_INVITES.format(device="false"), {**shared, "scope": "platform", "org": None})
        owner.execute(
            _QUERIES,
            {"org": org, "wg": self.draft.default_wg, "user": self.founder.id, "now": now, "count": QUERIED},
        )
        owner.execute(
            _AUDIT,
            {
                "now": now,
                "count": AUDITED,
                "few": FEW,
                "sparse": self.sparse.id,
                "heavy": self.heavy.id,
                "medium": self.medium.id,
                "other": self.founder.id,
                "org": org,
                "wg": self.draft.default_wg,
                "hidden": new_id(),
                "history": HISTORY,
                "agent": agent,
            },
        )


@pytest.fixture
def estate(world: World, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> Estate:
    """The seeded lists; their bulk inserts are the test's own SQL (`tests/platform/hub/statement_budget.py`)."""
    # the test measures the routes, not the rate limits of one client; before the first request, which fills its bucket
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    with statement_budget.fixture_setup("estate"):
        found = Estate(world, owner)
    return found


Measure = Callable[..., Any]
"""`measure` of the test: one list asked for again and again, its last answer."""


def _invitations(estate: Estate, measure: Measure) -> None:
    org = f"/v1/orgs/{estate.draft.id}/invites"
    first = measure(estate.founder, org, "invites", 10, MORE, limit="10")
    measure(estate.founder, org, "invites", 200, MORE, limit="200", before=first["next_before"])
    # three days of one invitation a minute, a fifth of them revoked; half are of devices
    standing = 3 * 24 * 60 - 1 - (3 * 24 * 60 - 1) // 5
    measure(estate.founder, org, "invites", 10, standing, limit="10", state="open")
    measure(estate.founder, org, "invites", 200, standing, limit="200", state="current")
    measure(estate.founder, org, "invites", 1000, None)
    # one kind in every state: a kind of half the invitations, one of a few old ones, and one of nearly all
    first = measure(estate.founder, org, "invites", 10, MORE, limit="10", kind="device")
    measure(estate.founder, org, "invites", 200, MORE, limit="200", kind="device", before=first["next_before"])
    settled = f"/v1/orgs/{estate.settled.id}/invites"
    first = measure(estate.founder, settled, "invites", 10, RARE, limit="10", kind="device")
    measure(
        estate.founder, settled, "invites", RARE - 10, RARE, limit="200", kind="device", before=first["next_before"]
    )
    measure(estate.founder, settled, "invites", RARE, None, kind="device")
    measure(estate.founder, settled, "invites", 10, MORE, limit="10", kind="user")
    platform = "/v1/platform/invites"
    first = measure(estate.founder, platform, "invites", 10, MORE, limit="10")
    measure(estate.founder, platform, "invites", 200, MORE, limit="200", before=first["next_before"])
    measure(estate.heavy, platform, "invites", 10, MORE, limit="10")
    measure(estate.nobody, platform, "invites", 0, 0, limit="10")
    # the oldest first, and a search no invitation fits: a full window without a row and without a total (LISTS-VIEWS)
    for actor in (estate.founder, estate.heavy):
        first = measure(actor, platform, "invites", 200, MORE, limit="200", sort="oldest")
        measure(actor, platform, "invites", 200, MORE, limit="200", sort="oldest", before=first["next_before"])
        for sort in ("newest", "oldest"):
            first = measure(actor, platform, "invites", 0, None, limit="200", sort=sort, q="no such ID")
            measure(
                actor, platform, "invites", 0, None, limit="200", sort=sort, q="no such ID", before=first["next_before"]
            )


def _logs_and_profiles(estate: Estate, measure: Measure) -> None:
    wg = estate.draft.default_wg
    logs = f"/v1/workgroups/{wg}/logs"
    first = measure(estate.founder, logs, "queries", 10, MORE, limit="10")
    measure(estate.founder, logs, "queries", 200, MORE, limit="200", before=first["next_before"])
    # LISTS-VIEWS: the oldest first, every row a hit, and none
    first = measure(estate.founder, logs, "queries", 200, MORE, limit="200", sort="oldest")
    measure(estate.founder, logs, "queries", 200, MORE, limit="200", sort="oldest", before=first["next_before"])
    for sort in ("newest", "oldest"):
        for count, asked in ((200, {"q": "XX", "outcome": "ok"}), (0, {"q": "error"}), (0, {"outcome": "running"})):
            first = measure(estate.founder, logs, "queries", count, None, limit="200", sort=sort, **asked)
            behind = first["next_before"]
            measure(estate.founder, logs, "queries", count, None, limit="200", sort=sort, before=behind, **asked)
    profiles = f"/v1/workgroups/{wg}/agent-profiles"
    whole = len(estate.founder.browser.get(profiles).json()["profiles"])
    measure(estate.founder, profiles, "profiles", min(10, whole), whole, limit="10")


def _account_audit(estate: Estate, measure: Measure) -> None:
    audit = "/v1/me/audit"
    until = {"to": "2026-11-21T11:59:59.000Z"}  # before the reads this test itself writes to the audit
    first = measure(estate.heavy, audit, "rows", 10, MORE, limit="10", **until)
    measure(estate.heavy, audit, "rows", 200, MORE, limit="200", before=first["next_before"], **until)
    past = {"to": format_time(estate.world.hub.clock() - timedelta(seconds=PAST))}
    first = measure(estate.heavy, audit, "rows", 10, MORE, limit="10", **past)
    measure(estate.heavy, audit, "rows", 200, MORE, limit="200", before=first["next_before"], **past)
    first = measure(estate.medium, audit, "rows", 10, MORE, limit="10", **until)
    measure(estate.medium, audit, "rows", 200, MORE, limit="200", before=first["next_before"], **until)
    older = estate.world.rows(
        "SELECT count(*) FROM hub.audit WHERE actor_id = %s AND org_id IS NULL AND at < %s::timestamptz"
        " + interval '1 millisecond'",
        UUID(estate.medium.id),
        past["to"],
    )[0][0]
    first = measure(estate.medium, audit, "rows", 10, older, limit="10", **past)
    measure(estate.medium, audit, "rows", 200, older, limit="200", before=first["next_before"], **past)
    first = measure(estate.sparse, audit, "rows", 10, FEW, limit="10", **until)
    measure(estate.sparse, audit, "rows", FEW - 10, FEW, limit="200", before=first["next_before"], **until)
    measure(estate.sparse, audit, "rows", 50, None, **until)
    measure(estate.nobody, audit, "rows", 0, 0, limit="10", **until)
    # without a window, as the client asks first; the reads this test writes are then the newest rows of these users
    for user in (estate.heavy, estate.medium):
        first = measure(user, audit, "rows", 10, MORE, limit="10")
        measure(user, audit, "rows", 200, MORE, limit="200", before=first["next_before"])
        measure(user, audit, "rows", 50, None)
    # the oldest first (LISTS-VIEWS), over every time and in the window that ends far in the past
    for user, counted in ((estate.heavy, MORE), (estate.medium, older)):
        for window, total in (({}, MORE), (past, counted)):
            first = measure(user, audit, "rows", 200, total, limit="200", sort="oldest", **window)
            behind = first["next_before"]
            measure(user, audit, "rows", 200, total, limit="200", sort="oldest", before=behind, **window)


def _history(estate: Estate, measure: Measure) -> None:
    path = f"/v1/orgs/{estate.draft.id}/audit"
    asked = {"action": audit_query.HISTORY, "target": HISTORY}
    many = audit_query.HISTORY_MAX + 1
    first = measure(estate.founder, path, "rows", 10, many, limit="10", **asked)
    measure(estate.founder, path, "rows", 200, many, limit="200", before=first["next_before"], **asked)
    first = measure(estate.reader, path, "rows", 10, many, limit="10", **asked)
    # how many steps over rows this far apart a member's page takes is a matter of its time (`agent_hub.audit.walk`)
    second = measure(estate.reader, path, "rows", None, many, limit="200", before=first["next_before"], **asked)
    assert second["rows"]
    measure(estate.founder, path, "rows", 10, many, limit="10", wg=estate.draft.default_wg, **asked)
    since = {"from": format_time(estate.world.hub.clock() - timedelta(seconds=50_000))}
    measure(estate.reader, path, "rows", 10, None, limit="10", **asked, **since)
    # of a workgroup the reader does not read only own actions count, and there are none
    measure(estate.reader, path, "rows", 0, 0, limit="10", wg=new_id(), **asked)


def _cold_history(estate: Estate) -> float:
    """The seconds of an admin's statement of the history as its very first execution (module docstring); it counts from
    `audit_merge_history` without a row of the table."""
    org, filters = UUID(estate.draft.id), {"action": audit_query.HISTORY, "target": HISTORY}
    window, before = audit_query.target_window_statement(
        org,
        filters=filters,
        cursor=None,
        clauses=["org_id = %s", audit_query.HIDDEN],
        params=[org],
        limit=10,
    )
    count = audit_query.history_count(org, filters=filters, window=audit_query.Window())
    statement = audit_query.with_total(window, count[0])
    with estate.world.hub.pool.connection() as connection:
        started = time.perf_counter()
        lines = connection.execute(f"EXPLAIN (ANALYZE, BUFFERS) {statement}", [*before, *count[1]]).fetchall()
        took = time.perf_counter() - started
    plan = "\n".join(str(line[0]) for line in lines)
    print(f"the first execution of the history's statement: {took * 1000:.1f} ms\n{plan}")
    assert "Index Only Scan using audit_merge_history on audit" in plan, plan
    assert "Heap Fetches: 0" in plan, plan
    return took


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_lists_with_a_total_answer_within_the_maximum_at_production_volume(
    estate: Estate, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    quiet(migrated_db, *SEEDED)
    app = estate.world.hub.app
    assert app.middleware_stack is not None
    hub_time = HubTime(app.middleware_stack)
    monkeypatch.setattr(app, "middleware_stack", hub_time)
    figures = {"the history of a merge request, cold": _cold_history(estate)}

    def measure(actor: Actor, path: str, rows: str, count: int | None, total: int | None, **query: str) -> Any:
        """`count`: the rows of the page, None where its time decides how many it holds. With `q` it is the search of
        the list, whose text goes in the body (LISTS-VIEWS)."""
        answers: list[Any] = []
        method = "POST" if "q" in query else "GET"

        def call() -> None:
            if method == "POST":
                response = actor.browser.post(f"{path}/search", json={**query, "limit": int(query["limit"])})
            else:
                response = actor.browser.get(path, params=query)
            assert response.status_code == 200, response.text
            answers.append(response.json())

        ask: Callable[[], None] = call
        hub, client = _at_hub(hub_time, ask)
        shown = {name: value if name != "before" else "..." for name, value in query.items()}
        name = f"{method} {path} {shown} ({count} rows, total {total})"
        figures[name] = max(hub)
        print(f"{name}: at the hub {max(hub) * 1000:.1f} ms, at the client {max(client) * 1000:.1f} ms")
        assert all(answer.get("total") == total for answer in answers), name
        assert count is None or all(len(answer[rows]) == count for answer in answers), name
        return answers[-1]

    _invitations(estate, measure)
    _logs_and_profiles(estate, measure)
    _account_audit(estate, measure)
    _history(estate, measure)
    over = {name: f"{seconds * 1000:.1f} ms" for name, seconds in figures.items() if seconds > BOUND}
    assert over == {}, f"over the maximum: {over}"
