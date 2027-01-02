"""U-HUB-models (timing, ADR-1191 sections 2 and 6, ADR-5092): the statements of the jobs `models.lists` and
`models.lists_named` and whole passes of both are measured in every single call at a volume, and the plans of the
statements are read.

- The sweep `models.lists`: its statement `lists.DUE` while only the pairs without a row are due and while every row
  is asked for, and whole passes of `lists.PAIRS` pairs while every row is asked for; row `WORK models.lists`.
- The named job `models.lists_named`: its statement `lists.NAMED` with nothing named (the pass a timer or a kept change
  of a person begins), with a person, an access key and the large organization named; `lists.NEXT_DUE`; the search of
  the organizations that show a record of a named organization or of its members (`hub.access_candidate` by
  `owner_id`); and the passes after an entry of the large organization's log until the last of its rows is stored;
  row `WORK models.lists_named`.
- Both jobs: `lists.FAILED`, by which a job stores that the computation of a pair failed, as an insert of a row that
  carries the failure alone and as an update of the row a pair has; a figure of both rows.
- Both jobs while each leaves out as many pairs as it may (`lists.MOST_LEFT_OUT`) and `LEFT_ROWS` times as many rows
  say that a computation failed: `lists.DUE` with every row asked for and `lists.NAMED`, each as the jobs call it
  and once more planned for any values, as a prepared statement of a connection of the pool is; figures of the row
  of each job.

Each row takes the slowest of its figures: every statement called on its own, and the slowest statement the hub's own
measure saw in the passes, which holds what the computation of a pair reads as well. The rows of the response times
alone judge the figures (ADR-3753); the time of a whole pass is printed and judged by nothing, because a pass is work
outside a request.

The volume is an estimate, not a reading of production: `ORGS` organizations, half of them private with one person,
the others with three people and a device, so `PEOPLE_ROWS` pairs with a stored row each, every tenth with a time it
names; the large organization of `MEMBERS` people who are each in three organizations (it, a second one and a private
one), none of them with a stored row; `OWNED` prepared candidates of records the large organization or one of its
members owns, shown in `SHOWN` organizations, among `CANDIDATES` of other owners; `KEPT` kept changes of people, long
ago, and `PENDING` rows of sessions in `hub.access_pending`.

**What the plans say.** `lists.NEXT_DUE` reads the earliest time by the partial index `org_model_list_due`, and the
search of the showing organizations reads `hub.access_candidate` by `access_candidate_owner` and the members of a named
organization by the primary key of `hub.org_member` (migration `20270101235528_model_list_indexes`): none of them reads
a table by a sequential scan. A person's kept changes are read by `access_pending_personal`, once for every member,
by the call of `lists.NAMED` without a name alone.
`lists.DUE` and `lists.NAMED` themselves read every active human member of every organization and every stored row in
each call (`WALKED`): a member without a row is found only by comparing both tables, and the conditions of
`lists.NAMED` are alternatives over both. Their time grows with the members of the hub; their figures are the subject
of the two rows.

The rows are written by the database's superuser with `session_replication_role = replica` (history, not writes of the
hub), as `tests/platform/hub/operations/test_task_state_timing.py` seeds its rows."""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.http import timing
from agent_hub.models import listnames, lists
from agent_hub.subscriptions.usagedays import NO_DISK_WAIT
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured as figure
from tests.platform.hub.models.support import Keys
from tests.platform.hub.quiet import quiet

SWEEP_WORK = "models.lists"
NAMED_WORK = "models.lists_named"
"""The rows `WORK <name>` of the response times (`measured-work.csv`): each takes the slowest of its figures. They are
the names of the two jobs, written out because `tests/platform/test_response_times.py` reads them in this file."""
assert (SWEEP_WORK, NAMED_WORK) == (lists.NAME, lists.NAMED_NAME)
TRIES = 20
ORGS = 20_000
"""Organizations beside the scene's: every second one private with one person, the others with three and a device."""
PEOPLE_ROWS = ORGS * 2
"""The pairs of those organizations, each with a stored row."""
MEMBERS = 300
"""People of the large organization, each also in a second organization and in a private one."""
OWNED = 1_000
"""Prepared candidates of records the large organization (every second one) or one of its members owns."""
SHOWN = 20
"""The organizations that show those records, of three people each."""
CANDIDATES = 30_000
"""Prepared candidates of records of other owners."""
KEPT = 20_000
"""Kept changes of people (occasion `owner`), decided a day ago."""
PENDING = 100_000
"""Rows of sessions in `hub.access_pending`, decided a day ago."""
AGE_SECONDS = 10
"""How old every stored row is: younger than `lists.EVERY`, so only a name or a question for every row makes it due."""
SWEEPS = 3
"""Whole passes of the sweep that are measured while every row is asked for."""
SEEDED = ("hub.org", "hub.org_member", "hub.org_model_list", "hub.access_candidate", "hub.access_pending")
INDEXED = ("Seq Scan on org_model_list", "Seq Scan on access_candidate", "Seq Scan on org_member")
"""What the plans of `lists.NEXT_DUE` and of the search of the showing organizations never hold."""
WALKED = ("Seq Scan on org_member m", "Seq Scan on org_model_list l")
"""What the plans of `lists.DUE` and `lists.NAMED` hold at this volume (module docstring): printed, asserted nowhere."""
SHOWING = lists._NAMED_WITH + "SELECT id FROM named"
"""The search of the organizations a named one stands for, as `lists.NAMED` begins."""

_ORGS = (
    "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
    " SELECT md5('org-' || n)::uuid, n %% 2 = 0, md5('wg-' || n)::uuid, md5('user-' || n || '-1')::uuid, %(now)s, 0,"
    " 'h' FROM generate_series(1, %(orgs)s) AS n"
)
_PEOPLE = (
    "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
    " SELECT md5('org-' || n)::uuid, md5('user-' || n || '-' || k)::uuid, 'user',"
    " CASE WHEN k = 1 THEN 'admin' ELSE 'member' END, 0"
    " FROM generate_series(1, %(orgs)s) AS n, generate_series(1, 3) AS k WHERE n %% 2 = 1 OR k = 1"
)
_DEVICES = (
    "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
    " SELECT md5('org-' || n)::uuid, md5('device-' || n)::uuid, 'device', 'device', 0"
    " FROM generate_series(1, %(orgs)s, 2) AS n"
)
_LARGE = (
    "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
    " SELECT md5(name)::uuid, false, md5('wg-' || name)::uuid, md5('member-1')::uuid, %(now)s, 0, 'h'"
    " FROM (VALUES ('large'), ('second')) AS v(name)"
    " UNION ALL SELECT md5('own-' || n)::uuid, true, md5('wg-own-' || n)::uuid, md5('member-' || n)::uuid, %(now)s, 0,"
    " 'h' FROM generate_series(1, %(members)s) AS n"
)
_MEMBERS = (
    "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
    " SELECT v.org, md5('member-' || n)::uuid, 'user', 'member', 0 FROM generate_series(1, %(members)s) AS n,"
    " LATERAL (VALUES (md5('large')::uuid), (md5('second')::uuid), (md5('own-' || n)::uuid)) AS v(org)"
)
_STORED = (
    "INSERT INTO hub.org_model_list (org_id, user_id, listed, due_at, computed_at, access_keys, joined_seq)"
    " SELECT m.org_id, m.principal_id, %(listed)s, CASE WHEN m.place %% 10 = 0 THEN"
    " %(now)s + make_interval(mins => m.place::int) END, %(now)s - make_interval(secs => %(age)s),"
    " jsonb_build_array('own:' || m.principal_id, md5('record-' || m.org_id)), m.joined_seq"
    " FROM (SELECT org_id, principal_id, joined_seq, row_number() OVER (ORDER BY org_id, principal_id) AS place"
    " FROM hub.org_member WHERE kind = 'user' AND org_id IN"
    " (SELECT md5('org-' || n)::uuid FROM generate_series(1, %(orgs)s) AS n)) AS m"
)
_CANDIDATE = (
    "INSERT INTO hub.access_candidate (org_id, platform, credential_id, owner_id, named, pooled, record_version,"
    " record_updated_at, use_set_at, verdict, author_key, mac, key_id, built_at)"
)
_OWNED = (
    _CANDIDATE + " SELECT md5('org-' || 1 + 2 * (i %% %(shown)s))::uuid, false, md5('owned-' || i)::uuid,"
    " CASE WHEN i %% 2 = 0 THEN md5('large')::uuid ELSE md5('member-' || 1 + i %% %(members)s)::uuid END,"
    " true, false, 1, %(now)s, %(now)s, 'verified', '\\x00', sha256('m'), 'key-1', %(now)s"
    " FROM generate_series(1, %(owned)s) AS i"
)
_OTHERS = (
    _CANDIDATE + " SELECT md5('org-' || 2 * %(shown)s + 1 + 2 * (i %% 9000))::uuid, false, md5('other-' || i)::uuid,"
    " md5('user-' || 2 * %(shown)s + 1 + 2 * (i %% 9000) || '-1')::uuid,"
    " true, false, 1, %(now)s, %(now)s, 'verified', '\\x00', sha256('m'), 'key-1', %(now)s"
    " FROM generate_series(1, %(candidates)s) AS i"
)
_KEPT = (
    "INSERT INTO hub.access_pending (occasion, subject, trigger, user_id, requested_at, decided_at)"
    " SELECT 'owner', md5('user-' || n || '-1')::uuid::text, 'settings', md5('user-' || n || '-1')::uuid,"
    " %(now)s - interval '1 day', %(now)s - interval '1 day' FROM generate_series(1, %(kept)s) AS n"
)
_PENDING = (
    "INSERT INTO hub.access_pending (occasion, subject, trigger, user_id, requested_at, decided_at)"
    " SELECT 'session', md5('session-' || n)::uuid::text, 'usage', md5('user-' || 1 + n %% %(kept)s || '-1')::uuid,"
    " %(now)s - interval '1 day', %(now)s - interval '1 day' FROM generate_series(1, %(pending)s) AS n"
)
LARGE_ROWS = (
    "SELECT count(*) FILTER (WHERE l.computed_at = %s), count(*) FROM hub.org_member m"
    " LEFT JOIN hub.org_model_list l ON l.org_id = m.org_id AND l.user_id = m.principal_id"
    " WHERE m.kind = 'user' AND m.principal_id IN (SELECT a.principal_id FROM hub.org_member a WHERE a.org_id = %s)"
)
"""How many rows of the large organization's members, in whatever organization, were computed at a time, and how many
pairs there are."""
STRAY = (
    "SELECT l.org_id, l.user_id FROM hub.org_model_list l WHERE l.computed_at = %s AND l.user_id NOT IN"
    " (SELECT a.principal_id FROM hub.org_member a WHERE a.org_id = %s) AND NOT (l.org_id = ANY(%s::uuid[]))"
    " ORDER BY 1, 2"
)
"""The rows computed at a time that are neither of a member of the large organization nor of an organization that
shows its records."""
LEFT_ROWS = 3
"""How many times `lists.MOST_LEFT_OUT` rows say that a computation failed while the jobs leave out as many pairs as
they may (`_left_out`)."""
CHUNK = 1_000
"""The rows one statement of `_FAIL` changes."""
_FAIL = (
    "UPDATE hub.org_model_list l SET failed_at = %(now)s - make_interval(secs => s.place::int)"
    " FROM (SELECT org_id, user_id, row_number() OVER (ORDER BY org_id, user_id) AS place FROM hub.org_model_list"
    " WHERE org_id IN (SELECT md5('org-' || n)::uuid FROM generate_series(1, %(orgs)s) AS n)) s"
    " WHERE s.org_id = l.org_id AND s.user_id = l.user_id AND s.place > %(first)s AND s.place <= %(last)s"
)
"""A failed computation on the rows of the seed from place `first` to `last`, each a second before the one before."""
_FAILED_LAST = (
    "SELECT org_id, user_id FROM hub.org_model_list WHERE failed_at IS NOT NULL"
    " ORDER BY failed_at DESC, org_id, user_id LIMIT %s"
)
"""The pairs whose computation failed last."""


def _id(name: str) -> UUID:
    """The ID the seed gives `name` (`md5(name)::uuid`)."""
    return UUID(hashlib.md5(name.encode(), usedforsecurity=False).hexdigest())


LARGE = _id("large")


@pytest.fixture(autouse=True)
def nothing_asked(keys: Keys) -> Iterator[None]:
    """What the signals named lives in the process: the test neither takes over nor leaves any of it, and what the
    writes of the scene (`keys`) named is taken before the test's call, as a job of the running hub has taken it."""
    listnames.ASKED.take(), listnames.ASKED.take_everyone()
    yield
    listnames.ASKED.take(), listnames.ASKED.take_everyone()


def _seed(keys: Keys, database: HubDatabase) -> None:
    """The volume of the module docstring beside the scene. Every stored row holds the list as the job computes it for
    the scene's writer, so a row is as wide as a real one."""
    now = keys.hub.clock()
    writer = keys.bill.scene.writer
    with keys.hub.pool.connection() as connection, connection.transaction():
        listed = lists.compute(connection, UUID(keys.org), UUID(writer.id), lists.shared_at(keys.hub, now))
    assert listed["models"]
    values = {
        "now": now,
        "orgs": ORGS,
        "members": MEMBERS,
        "owned": OWNED,
        "shown": SHOWN,
        "candidates": CANDIDATES,
        "kept": KEPT,
        "pending": PENDING,
        "age": AGE_SECONDS,
        "listed": Jsonb(listed),
    }
    with database.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        for statement in (_ORGS, _PEOPLE, _DEVICES, _LARGE, _MEMBERS, _STORED, _OWNED, _OTHERS, _KEPT, _PENDING):
            admin.execute(statement, values)
        # what the scene itself kept is long ago: only a change of the test makes a row due
        admin.execute("UPDATE hub.access_pending SET requested_at = requested_at - interval '1 hour'")


@pytest.fixture
def volume(keys: Keys, migrated_db: HubDatabase) -> None:
    """`_seed` before the test's call as marked fixture setup (`tests/platform/hub/statement_budget.py`): its bulk
    inserts are the test's own SQL; then the seed's vacuum, analyze and checkpoint (`quiet`)."""
    with statement_budget.fixture_setup("model_lists_volume"):
        _seed(keys, migrated_db)
    quiet(migrated_db, *SEEDED)


def _slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call, no percentile)."""
    slowest = 0.0
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        slowest = max(slowest, time.perf_counter() - started)
    return slowest


def _plan(connection: psycopg.Connection[Any], query: str, values: Any) -> str:
    return "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN (ANALYZE) {query}", values).fetchall())


def _generic_plan(connection: psycopg.Connection[Any], query: str) -> str:
    """The plan of `query` for any values, as a prepared statement of a connection of the pool gets it: its named
    values are numbered parameters there, and none of them is a constant of the plan (`EXPLAIN (GENERIC_PLAN)`)."""
    names: list[str] = []

    def numbered(match: re.Match[str]) -> str:
        if match.group(1) not in names:
            names.append(match.group(1))
        return f"${names.index(match.group(1)) + 1}"

    statement = re.sub(r"%\((\w+)\)s", numbered, query)
    return "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN (GENERIC_PLAN) {statement}").fetchall())


def _rows(connection: psycopg.Connection[Any], query: str, values: Any) -> list[tuple[Any, ...]]:
    return connection.execute(query, values).fetchall()


def _due(now: datetime, *, everyone: bool) -> dict[str, Any]:
    """The values of `lists.DUE` as `lists.Pass._due` names them: nothing asked, or every row older than `now`."""
    asked = now if everyone else None
    return {"before": now - lists.EVERY, "everyone": asked, **lists.left_out([]), "count": lists.PAIRS}


def _named(now: datetime, **names: list[Any]) -> dict[str, Any]:
    """The values of `lists.NAMED` as `lists.Named._rows` names them: the names given as a batch taken at `now`, or
    without a name the urgent pairs."""
    return {
        "now": now,
        "urgent": not names,
        "asked": now if names else None,
        "orgs": names.get("orgs", []),
        "users": names.get("users", []),
        "keys": names.get("keys", []),
        "devices": names.get("devices", []),
        "margin": lists.MARGIN,
        **lists.left_out([]),
        "count": lists.PAIRS,
    }


def _passes(keys: Keys, job: lists.Pass | lists.Named, name: str, most: int) -> tuple[list[float], int]:
    """Passes of `job` under its name in the hub's own measure, until one stores nothing or `most` are done: the
    seconds of each and the rows stored. The pause after a pair is left out of the time and added by the caller."""
    seconds: list[float] = []
    stored = 0
    for _ in range(most):
        with timing.attributed(name):
            begun = time.perf_counter()
            found = job(keys.hub, sleep=lambda _seconds: None)
            taken = time.perf_counter() - begun
        if not found:
            break
        seconds.append(taken)
        stored += found
    return seconds, stored


def _slowest_statement(figures: timing.Timings, name: str) -> Any:
    """The slowest statement the hub's own measure kept for the job `name`."""
    return max((kept for kept in figures.snapshot().statements if kept.owner.endswith(name)), key=lambda k: k.largest)


Values = dict[str, dict[str, Any]]
"""The values of a statement by the name of what they ask for."""


def _read_plans(connection: psycopg.Connection[Any], now: datetime, due: Values, named: Values) -> None:
    """Prints the plan of every statement and asserts what the module docstring says of them."""
    plans = {
        **{f"DUE, {name}": _plan(connection, lists.DUE, values) for name, values in due.items()},
        **{f"NAMED, {name}": _plan(connection, lists.NAMED, values) for name, values in named.items()},
        "NEXT_DUE": _plan(connection, lists.NEXT_DUE, (now,)),
        "the showing organizations": _plan(connection, SHOWING, named["the large organization"]),
    }
    for name, plan in plans.items():
        print(f"\nplan of {name}:\n{plan}")
    # the earliest time a row names, and the organizations that show a record of the large one or of its members
    for name in ("NEXT_DUE", "the showing organizations"):
        assert not [scan for scan in INDEXED if scan in plans[name]], plans[name]
    assert "org_model_list_due" in plans["NEXT_DUE"], plans["NEXT_DUE"]
    assert "access_candidate_owner" in plans["the showing organizations"], plans["the showing organizations"]
    # the members of a named organization are read by the primary key of `hub.org_member`, in that search and
    # where `lists.NAMED` takes their rows in whatever organization (`a`), never by a scan of the memberships
    assert "org_member_pkey" in plans["the showing organizations"], plans["the showing organizations"]
    for name, plan in plans.items():
        if name.startswith("NAMED"):
            assert "org_member_pkey" in plan, plan
            assert not [alias for alias in ("a", "d", "w") if f"Seq Scan on org_member {alias}" in plan], plan
            # the prepared candidates and a person's kept changes are never walked
            assert "Seq Scan on access_candidate" not in plan, plan
            assert "Seq Scan on access_pending" not in plan, plan
            if name == "NAMED, nothing named":  # only the urgent pairs read the kept changes
                assert "access_pending_personal" in plan, plan


def _found(connection: psycopg.Connection[Any], now: datetime, due: Values, named: Values) -> None:
    """What the statements find: a pair without a row comes first, then the rows that are asked for."""
    assert _rows(connection, lists.DUE, due["only the pairs without a row"])[0][3] == 0
    assert len(_rows(connection, lists.DUE, due["every row asked for"])) == lists.PAIRS
    assert len(_rows(connection, SHOWING, named["the large organization"])) == 1 + SHOWN
    assert _rows(connection, lists.NAMED, named["nothing named"]) == []
    assert len(_rows(connection, lists.NAMED, named["a person"])) == 3
    assert len(_rows(connection, lists.NAMED, named["an access key"])) == 1
    assert len(_rows(connection, lists.NAMED, named["the large organization"])) == lists.PAIRS
    [(next_due,)] = _rows(connection, lists.NEXT_DUE, (now,))
    assert next_due is not None
    assert next_due > now


def _timed(
    connection: psycopg.Connection[Any], now: datetime, due: Values, named: Values
) -> tuple[dict[str, float], dict[str, float]]:
    """The slowest single call of every statement: those of the sweep and those of the named job."""
    sweep = {f"DUE, {name}": _slowest(partial(_rows, connection, lists.DUE, values)) for name, values in due.items()}
    of_named = {
        f"NAMED, {name}": _slowest(partial(_rows, connection, lists.NAMED, values)) for name, values in named.items()
    }
    of_named["NEXT_DUE"] = _slowest(partial(_rows, connection, lists.NEXT_DUE, (now,)))
    showing = partial(_rows, connection, SHOWING, named["the large organization"])
    of_named["the showing organizations"] = _slowest(showing)
    return sweep, of_named


def _followed(keys: Keys, now: datetime) -> tuple[list[float], int]:
    """An entry of the large organization's log: the passes of the named job until the last row of its members is
    stored, and the rows stored. They are the rows of its members in whatever organization and those of the people of
    the organizations that show its records, and no other row."""
    pairs = 3 * MEMBERS
    assert keys.rows(LARGE_ROWS, now, LARGE) == [(0, pairs)]
    job = lists.Named()
    lists.on_moved("access.candidate_rows", {"org": str(LARGE)})
    followed, stored = _passes(keys, job, NAMED_WORK, most=pairs)
    assert keys.rows(LARGE_ROWS, now, LARGE) == [(pairs, pairs)]
    shown = [_id(f"org-{1 + 2 * place}") for place in range(SHOWN)]
    assert keys.rows(STRAY, now, LARGE, shown) == []
    assert stored == pairs + 3 * SHOWN
    assert job.names == listnames.Names()  # the job got through everything that was named
    return followed, stored


def _failures(keys: Keys, at: datetime) -> dict[str, float]:
    """The slowest single call of `lists.FAILED` as a job stores a failure (`lists.Owed.mark`, a transaction of its
    own): for a pair without a row, which inserts a row that carries the failure alone, and for a pair with a row,
    which updates it. Every call takes a pair of its own, so each of the first inserts and each of the second changes
    a row."""
    without = iter([(_id(f"org-{place}"), _id(f"nobody-{place}")) for place in range(1, TRIES + 1)])
    with_row = iter([(_id(f"org-{place}"), _id(f"user-{place}-1")) for place in range(1, TRIES + 1)])

    def fail(pairs: Iterator[tuple[UUID, UUID]]) -> None:
        org, user = next(pairs)
        with keys.hub.pool.connection() as connection, connection.transaction():
            connection.execute(NO_DISK_WAIT)
            assert connection.execute(lists.FAILED, {"org": org, "user": user, "now": at}).rowcount == 1

    rows = "SELECT count(*), count(computed_at) FROM hub.org_model_list WHERE failed_at = %s"
    found = {"FAILED, a pair without a row": _slowest(partial(fail, without))}
    assert keys.rows(rows, at) == [(TRIES, 0)]
    found["FAILED, a pair with a row"] = _slowest(partial(fail, with_row))
    assert keys.rows(rows, at) == [(2 * TRIES, TRIES)]
    return found


def _left_out(keys: Keys, database: HubDatabase, now: datetime) -> tuple[dict[str, float], dict[str, float]]:
    """The slowest single call of `lists.DUE` and `lists.NAMED` while a job leaves out as many pairs as it may
    (`lists.MOST_LEFT_OUT`) and `LEFT_ROWS` times as many rows say that a computation failed, every row asked for:
    the figures of the sweep and those of the named job. Each is called as the jobs call it, on a connection of the
    hub's pool, and once more planned for any values (`plan_cache_mode`), as a prepared statement of such a
    connection is: the pairs that are left out are then no constants of the plan."""
    rows = LEFT_ROWS * lists.MOST_LEFT_OUT
    with database.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        for first in range(0, rows, CHUNK):
            admin.execute(_FAIL, {"now": now, "orgs": ORGS, "first": first, "last": min(first + CHUNK, rows)})
    quiet(database, "hub.org_model_list")
    sweep: dict[str, float] = {}
    of_named: dict[str, float] = {}
    with keys.hub.pool.connection() as connection:
        connection.autocommit = True
        pairs = [(org, user) for org, user in _rows(connection, _FAILED_LAST, (lists.MOST_LEFT_OUT,))]
        assert len(pairs) == lists.MOST_LEFT_OUT
        left = lists.left_out(pairs)
        due = {**_due(now, everyone=True), **left}
        named = {
            "nothing named": {**_named(now), **left},
            "the large organization": {**_named(now, orgs=[LARGE]), **left},
        }
        found = _rows(connection, lists.DUE, due)
        # no pair that is left out is due; the failed pairs beyond them and the rows that stand take their turns
        assert not {row[:2] for row in found} & set(pairs)
        assert {row[4] for row in found} >= {1, lists.STANDS}
        # planned for any values, each statement looks a member up in the set of the pairs that are left out: a
        # comparison with each of them in turn would stay below the maximum at this number of pairs and not above it
        for query in (lists.DUE, lists.NAMED):
            plan = _generic_plan(connection, query)
            assert "hashed SubPlan" in plan, plan
            assert "<> ALL" not in plan, plan
        try:
            for planned in ("", ", planned for any values"):
                if planned:
                    connection.execute("SET plan_cache_mode = force_generic_plan")
                name = f"DUE, every row asked for and {lists.MOST_LEFT_OUT} pairs left out{planned}"
                sweep[name] = _slowest(partial(_rows, connection, lists.DUE, due))
                print(f"\nplan of {name}:\n{_plan(connection, lists.DUE, due)}")
                for what, values in named.items():
                    name = f"NAMED, {what} and {lists.MOST_LEFT_OUT} pairs left out{planned}"
                    of_named[name] = _slowest(partial(_rows, connection, lists.NAMED, values))
        finally:
            connection.execute("RESET plan_cache_mode")
    return sweep, of_named


@pytest.mark.timeout(1800)
def test_every_list_stays_answered_while_the_sweep_works_through_the_volume_with_its_pauses(
    keys: Keys, volume: None
) -> None:
    """The sweep over the volume for twice the time a row is answered by its age alone, on a clock that counts what
    the job really spends: the pause after each pair and the measured work of each pass. It gets through a part of
    the pairs only, so most rows grow older than that time - and every one of them is still answered, because the
    jobs lived all the while (ADR-5092, decision 14). Then the sweep goes on through the full cycle, until it computed
    every row once, and every list stays there. No time is judged here: the test asserts what is answered.
    Red before: a row was answered by its age alone, and most lists of the volume were empty without any event."""
    hub = keys.hub
    job = lists.Pass()
    began = hub.clock()
    window = 2 * lists.STALE
    stored = paused = 0.0

    def pause(seconds: float) -> None:
        nonlocal paused
        paused += seconds
        hub.clock.advance(seconds)

    while hub.clock() - began < window:
        started = time.perf_counter()
        found = job(hub, sleep=pause)
        hub.clock.advance(time.perf_counter() - started)
        assert found == lists.PAIRS  # every row is asked for after a start, and a pass takes as many as it may
        stored += found
    now = hub.clock()
    # the pauses alone bound what one worker gets through: far fewer pairs than there are
    assert paused == pytest.approx(stored * lists.PAUSE_SECONDS)
    assert stored <= window.total_seconds() / lists.PAUSE_SECONDS < PEOPLE_ROWS / 2
    ages = (
        "SELECT count(*), count(*) FILTER (WHERE l.computed_at <= %(fresh)s),"
        " count(*) FILTER (WHERE " + lists.ANSWERED.format(row="l") + ") FROM hub.org_model_list l"
    )
    oldest = "SELECT org_id, user_id, computed_at FROM hub.org_model_list ORDER BY computed_at LIMIT 1"
    with hub.pool.connection() as connection, connection.transaction():
        [(rows, old, answered)] = connection.execute(ages, {"fresh": now - lists.STALE}).fetchall()
        [(org, user, computed)] = connection.execute(oldest).fetchall()
        served = lists.served(connection, org, user, now)
    print(
        f"\n{SWEEP_WORK}: {int(stored)} of {rows} rows computed in {(now - began).total_seconds():.0f} s on the job's"
        f" clock, {paused:.0f} s of them pauses; {old} rows are older than {lists.STALE}, {answered} are answered"
    )
    assert rows >= PEOPLE_ROWS
    assert old > rows / 2  # most rows are older than a row is answered by its age
    assert answered == rows  # and every list is there
    assert computed < began
    assert (served["computed_at"], bool(served["models"])) == (format_time(computed), True)
    # the full cycle: the sweep goes on until it computed every row once, and at every hundredth pass and at its end
    # every list is there
    passes = 0
    while computed < began:
        started = time.perf_counter()
        found = job(hub, sleep=pause)
        hub.clock.advance(time.perf_counter() - started)
        assert found > 0
        stored += found
        passes += 1
        with hub.pool.connection() as connection, connection.transaction():
            [(org, user, computed)] = connection.execute(oldest).fetchall()
            if passes % 100 == 0 or computed >= began:
                [(rows, old, answered)] = connection.execute(ages, {"fresh": hub.clock() - lists.STALE}).fetchall()
                assert answered == rows
    cycle = (hub.clock() - began).total_seconds()
    print(f"{SWEEP_WORK}: the full cycle of {rows} rows took {cycle:.0f} s on the job's clock, {paused:.0f} s pauses")
    assert stored >= rows
    assert paused == pytest.approx(stored * lists.PAUSE_SECONDS)
    assert cycle >= paused > 4 * lists.STALE.total_seconds()  # a cycle is several times the age a row was answered by


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_the_statements_and_the_passes_of_the_jobs_of_the_model_lists_at_volume(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, volume: None, migrated_db: HubDatabase
) -> None:
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    now = keys.hub.clock()
    member = _id("member-1")
    named = {
        "nothing named": _named(now),
        "a person": _named(now, users=[member]),
        "an access key": _named(now, keys=[f"own:{_id('user-1-1')}"]),
        "the large organization": _named(now, orgs=[LARGE]),
    }
    due = {"only the pairs without a row": _due(now, everyone=False), "every row asked for": _due(now, everyone=True)}
    with keys.hub.pool.connection() as connection:
        connection.autocommit = True
        _read_plans(connection, now, due, named)
        _found(connection, now, due, named)
        sweep, of_named = _timed(connection, now, due, named)
    # a pair of the seed is computed as a real one is: its failure would only be a log line of the job
    shared = lists.shared_at(keys.hub, now)
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert lists.compute(connection, LARGE, member, shared)["models"]

    followed, stored = _followed(keys, now)
    pauses = stored * lists.PAUSE_SECONDS

    # the sweep while every row is asked for: the pairs of the scene without a row first, then the oldest rows
    keys.hub.clock.advance(1)
    swept, kept = _passes(keys, lists.Pass(), SWEEP_WORK, most=SWEEPS)
    assert kept == SWEEPS * lists.PAIRS
    print(
        f"\n{NAMED_WORK}: {stored} rows in {len(followed)} passes after an entry of the log of an organization of"
        f" {MEMBERS} people in three organizations each; ms per pass {[round(value * 1000) for value in followed]};"
        f" the last row follows after {sum(followed):.1f} s of work and {pauses:.1f} s of the job's pauses"
        f"\n{SWEEP_WORK}: ms per pass of {lists.PAIRS} pairs {[round(value * 1000) for value in swept]}"
    )
    # a failure either job stores, for a pair without a row and for one with a row: a statement of both jobs
    failures = _failures(keys, keys.hub.clock() + timedelta(hours=1))
    # the statements of both jobs while each leaves out as many pairs as it may
    left_sweep, left_named = _left_out(keys, migrated_db, keys.hub.clock())
    # the rows `WORK models.…` take the slowest figure each; no test judges them
    for work, found in ((SWEEP_WORK, sweep | failures | left_sweep), (NAMED_WORK, of_named | failures | left_named)):
        shown = {name: round(seconds * 1000, 1) for name, seconds in found.items()}
        print(f"{work}: ms of each statement {shown}")
        for name, seconds in found.items():
            figure(work, seconds, name)
    for work in (SWEEP_WORK, NAMED_WORK):
        slowest = _slowest_statement(figures, work)
        figure(work, slowest.largest, f"in its passes: {slowest.shape.text[:120]}")
