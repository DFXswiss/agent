"""U-HUB-audit (list, timing; ADR-1191, V49.PR3723 of docs/platform/hub-call-inventory): every single request of
`GET /v1/orgs/{org}/audit` and of the other reads of the commands `audit` and `org skills show` answers within the
maximum at the hub, and so does every statement the hub runs for them. The combinations of an admin's filter `target`
are measured in `tests/platform/hub/merging/test_merge_managers_timing.py`, a member's lists with it here.

**Volume** (`audit_rows`): `ROWS` audit rows, `PRODUCTION_ROWS` with `AGENT_HUB_AUDIT_TIMING_VOLUME=production`, in 75
days. The newest 3 percent belong to one other organization, a tenth of the rest to 200 others and everything else to
the measured one, so a read that walks the whole audit passes the others first. Its actions are dense (ten of them),
rare (`session.skills`, three rows in 40,000 of the oldest third), old (`org.merge_freeze`, only among the oldest 2
percent) or absent. Half of its rows are written by the sessions of `TASKS` tasks, one after the other, on behalf of 40
people; a tenth is people's own actions on these tasks. One row in 5,000 waited for its place in the chain and keeps its
old `at` (`agent_hub.audit.readwait`). The rows of a task name it as their target, the others the organization, but for
the history of one merge request (`MERGE`): one row in 2,000 in the default workgroup and one in 500 in the hidden one,
so far more rows a member may not read than the hub reads for a total. One row in 20 lies in one of the `CROWD`
workgroups a third member reads, half of these in one task and with it as their target, so each workgroup has at the
production volume more rows of that task than a total looks at. The organization's scope holds `EVENTS` events, one in
5,000 of them a `settings.skills`; one task has a title.

**Requests** (`CASES`): each case is read page by page until `limit` rows are held or the list ends, `RUNS` times and at
most `PAGES` pages each: what the four commands ask for, each filter alone, combinations that match nothing, old and new
time windows, as an admin, as a member with rows of its own, as a member of the default workgroup alone and as one of
`CROWD` workgroups more. The time is the hub's, from the request to the last byte of its answer (`HubTime`); the
statements are the hub's own figures (`agent_hub.http.timing.TIMINGS`). Every one is judged, with no percentile and no
second try.

**Rights changed between two pages** (`CHANGES`): the first page of a list of a member of `CROWD` workgroups and one
more searches a part of them alone, one workgroup is given or withdrawn, and the list is read on; the same when a
member of 101 falls to 100, from where on one statement opens all ranges. That first page has no time left from its
start (`walk.PAGE_SECONDS` 0), so it always ends there; the pages behind it have the time of every page. Each change
is taken back after its list.

**A slow request** is named at the end of the run, also of one that fails before (`Slow.text`): its case and time, the
time in its statements, in `COMMIT` and outside of both, its slowest statements, and what each of its connections waited
for from its first statement to the end of its last (`tests/platform/hub/server_waits.py`).

The indexes the list needs are built at the full volume by the statements of their migrations (`MIGRATIONS`), whose
time is printed, and then every row is counted (`agent_hub.audit.counts`), as the hub's job has done; the other indexes
of the audit are built after the seed as well, which is faster than keeping them during it.
"""

from __future__ import annotations

import contextlib
import functools
import os
import sys
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from types import FrameType
from typing import Any, NamedTuple

import psycopg
import pytest

import agent_hub
from agent_hub.audit import walk
from agent_hub.crypto.encoding import format_time
from agent_hub.http import limits, maximum, timing
from tests.platform.hub import server_waits, statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every request and every statement, each single one."""
ROWS, PRODUCTION_ROWS = 2_000_000, 12_500_000
PRODUCTION = os.environ.get("AGENT_HUB_AUDIT_TIMING_VOLUME") == "production"
TASKS, EVENTS, CROWD = 2_000, 200_000, 1_000
RUNS, PAGES = 5, 12
FOLDED = 1_000_000
"""The audit rows one statement counts after the seed."""
COUNTS = ("hub.audit_count_open", "hub.audit_count_closed", "hub.audit_prefix_count", "hub.audit_count_cursor")
"""The tables of the counts, filled after the seed as well: autovacuum is through with them before the first request."""
SKILLS = "settings.skills"
ENDLESS = {"from": "1970-01-01T00:00:00.000Z", "to": "2999-12-31T00:00:00.000Z"}
"""A window far longer than the audit: only the days of the organization's rows are looked at."""
MIGRATIONS = (
    "20261228123116_audit_org_reads",
    "20261228173254_audit_readable_ranges",
    "20261228204042_audit_target_ranges",
    "20270101220502_audit_scope_ranges",
    "20270101220503_audit_target_merged",
)
"""The migrations that build the indexes of the list; a later one replaces what an earlier one built."""
MERGE = "01930001-00ee-7000-8000-000000000000"
"""The merge request with a history."""
CROWDED = "01930001-00cd-7000-8000-000000000000"
"""The task whose rows lie in `CROWD` workgroups."""
FEW = walk.RANGES
"""The workgroups of `CROWD` a fourth member reads beside the default one: one more than one statement opens."""
_GIVEN = (
    "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%(hidden)s, %(user)s, 'read', 0)",
    "DELETE FROM hub.wg_access WHERE wg_id = %(hidden)s AND user_id = %(user)s",
)
_FIRST_OF_CROWD = "wg_id = '01930000-00cc-7000-8000-000000000000' AND user_id = %(user)s"
_WITHDRAWN = (
    f"UPDATE hub.wg_access SET revoked_seq = 99 WHERE {_FIRST_OF_CROWD} AND revoked_seq IS NULL",
    f"UPDATE hub.wg_access SET revoked_seq = NULL WHERE {_FIRST_OF_CROWD} AND revoked_seq = 99",
)
CHANGES = {
    "a thousand workgroups, one given": ("many", _GIVEN),
    "a thousand workgroups, one withdrawn": ("many", _WITHDRAWN),
    "101 workgroups, one withdrawn": ("few", _WITHDRAWN),
}
"""The changes of a right between two pages: the member of `Volume`, the statement and the one that takes it back."""


def _id(kind: str, number: str) -> str:
    """The SQL of the ID of the thing `number` of a kind (four hex digits)."""
    return f"('0193' || lpad(to_hex({number}), 4, '0') || '-{kind}-7000-8000-000000000000')::uuid"


_TASK, _SESSION = _id("00dd", "(i / 700) %% %(tasks)s"), _id("00aa", "(i / 700) %% %(tasks)s")
_OTHER = "CASE WHEN i > %(count)s * 0.97 THEN 999 WHEN i %% 10 = 9 THEN i %% 200 END"
_MERGED = "(i %% 2000 = 7 OR i %% 500 = 16)"
_AUDIT = f"""
WITH head AS (SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1)
INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, session_id, target_kind,
  target_id, on_behalf_of, detail, prev_hash, hash)
SELECT head.seq + i, date_trunc('milliseconds', %(now)s - (%(count)s - i
    + CASE WHEN i %% 5000 = 3 THEN i::bigint * 7919 %% (%(count)s / 8) ELSE 0 END) * %(step)s * interval '1 second'),
  CASE WHEN i %% 10 < 5 THEN {_SESSION} WHEN i %% 100 IN (65, 75, 85) THEN %(own)s::uuid
    WHEN i %% 100 < 60 THEN %(admin)s::uuid ELSE {_id("0001", "i %% 40")} END,
  CASE WHEN i %% 10 < 5 THEN 'main_agent' ELSE 'user' END,
  CASE WHEN i < %(count)s / 3 AND i %% 40000 IN (5, 10001, 20065) THEN 'session.skills'
    WHEN i < %(count)s / 50 AND i %% 1000 = 6 THEN 'org.merge_freeze' WHEN {_MERGED} THEN 'pr.merge_request'
    WHEN i %% 400 = 18 THEN 'pr.merge_request'
    ELSE (ARRAY['read.org.tasks', 'read.task', 'operation.accepted', 'operation.succeeded', 'read.org.audit',
      'event.append', 'session.working', 'session.idle', 'read.scope.events', 'request.write'])[1 + (i / 3) %% 10] END,
  'ok', coalesce({_id("0b0b", _OTHER)}, %(org)s::uuid),
  CASE WHEN {_OTHER} IS NOT NULL THEN NULL WHEN i %% 20 = 18 THEN {_id("00cc", "(i / 40) %% %(crowd)s")}
    WHEN i %% 10 = 8 THEN NULL WHEN i %% 10 < 5 AND i / 700 %% 2 = 0 OR i %% 10 = 7
    THEN %(shown)s::uuid ELSE %(hidden)s::uuid END,
  CASE WHEN i %% 10 < 6 THEN {_TASK} WHEN i %% 40 = 18 THEN %(crowded)s::uuid END,
  CASE WHEN i %% 10 < 5 THEN {_SESSION} END, 'task',
  CASE WHEN {_MERGED} THEN %(merge)s WHEN i %% 10 < 6 THEN ({_TASK})::text
    WHEN i %% 40 = 18 THEN %(crowded)s::text ELSE %(org)s::text END,
  CASE WHEN i %% 10 < 5 THEN {_id("0001", "(i / 700) %% 40")} END, '{{"method": "GET", "route": "/v1/orgs"}}'::jsonb,
  CASE WHEN i = 1 THEN head.hash ELSE encode(sha256(convert_to((head.seq + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((head.seq + i)::text, 'UTF8')), 'hex')
FROM head, generate_series(1, %(count)s) i
"""
_WORK = f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT {_id("00dd", "i")}, %(org)s, CASE WHEN i %% 2 = 0 THEN %(shown)s ELSE %(hidden)s END::uuid, %(admin)s, 'working',
  %(now)s, %(now)s, %(now)s FROM generate_series(0, %(tasks)s - 1) i;
INSERT INTO hub.wg (id, org_id, is_default, created_seq)
SELECT {_id("00cc", "i")}, %(org)s, false, 0 FROM generate_series(0, %(crowd)s - 1) i;
INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq)
SELECT {_id("00cc", "i")}, %(many)s, 'read', 0 FROM generate_series(0, %(crowd)s - 1) i;
INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq)
SELECT {_id("00cc", "i")}, %(few)s, 'read', 0 FROM generate_series(0, {FEW} - 1) i;
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)
SELECT {_id("00aa", "i")}, {_id("00dd", "i")}, %(org)s, CASE WHEN i %% 2 = 0 THEN %(shown)s ELSE %(hidden)s END::uuid,
  %(admin)s, %(device)s, 0, 'working', %(now)s FROM generate_series(0, %(tasks)s - 1) i
"""
_EVENTS = f"""
WITH added AS (INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, author_id, author_kind,
    kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at)
  SELECT s.id, coalesce((SELECT seq FROM hub.scope_head WHERE scope_id = s.id), 0) + i, gen_random_uuid(), s.scope,
    %(org)s, s.wg, s.task, %(admin)s, 'user', CASE WHEN i %% 5000 = 7 THEN s.rare ELSE 'member.profile' END, '', 1,
    %(now)s, 0, '{{}}', decode(repeat(md5(i::text), 20), 'hex'), decode(repeat('00', 64), 'hex'), 320, %(now)s
  FROM (VALUES ('org', %(org)s::uuid, NULL::uuid, NULL::uuid, '{SKILLS}'),
      ('wg', %(shown)s::uuid, %(shown)s::uuid, %(task)s::uuid, 'task.meta')) AS s (scope, id, wg, task, rare),
    generate_series(1, %(events)s) i RETURNING scope_id, scope, scope_seq)
INSERT INTO hub.scope_head (scope_id, scope, seq) SELECT scope_id, scope, max(scope_seq) FROM added GROUP BY 1, 2
ON CONFLICT (scope_id) DO UPDATE SET seq = excluded.seq
"""


def audit_rows() -> int:
    """The audit rows of this run (module docstring)."""
    return PRODUCTION_ROWS if PRODUCTION else ROWS


class Volume:
    """The seeded hub: `own` is a member of the default workgroup with 3 percent of the rows, `reader` one without,
    `many` one of `CROWD` workgroups more and `few` one of `FEW` of these."""

    def __init__(self, watch: Watch, owner: psycopg.Connection[Any]) -> None:
        self.watch, self.reader = watch, watch.member
        self.own, self.many, self.few = watch.world.user(), watch.world.user(), watch.world.user()
        for member in (self.own, self.many, self.few):
            watch.world.join(watch.mine, member)
        self.task = "01930002-00dd-7000-8000-000000000000"
        self.hidden_task = "01930003-00dd-7000-8000-000000000000"
        count = audit_rows()
        values = {
            "now": watch.now(),
            "count": count,
            "step": 75 * 86400 / count,
            "tasks": TASKS,
            "events": EVENTS,
            "org": watch.mine.id,
            "shown": watch.mine.default_wg,
            "hidden": watch.hidden,
            "admin": watch.admin.id,
            "own": self.own.id,
            "device": watch.own.id,
            "task": self.task,
            "merge": MERGE,
            "crowd": CROWD,
            "crowded": CROWDED,
            "many": self.many.id,
            "few": self.few.id,
        }
        began = time.perf_counter()
        for statement in (*_WORK.split(";"), _EVENTS):
            owner.execute(statement, values)
        indexes = _dropped(owner)
        owner.execute(_AUDIT, values)
        print(f"\nseed: {count} audit rows in {time.perf_counter() - began:.0f} s")
        built = _statements()
        for name, definition in indexes.items():
            if name not in built:
                owner.execute(definition)
        for name, statement in built.items():
            began = time.perf_counter()
            owner.execute(statement)
            took = time.perf_counter() - began
            size = owner.execute("SELECT pg_catalog.pg_relation_size(%s::regclass)", (f"hub.{name}",)).fetchone()
            assert size is not None
            print(f"index {name}: built in {took:.1f} s, {size[0] / 1024 / 1024:.0f} MiB")
        began = time.perf_counter()
        while owner.execute("SELECT hub.audit_count_fold(%s) = %s", (FOLDED, FOLDED)).fetchone() == (True,):
            pass  # in parts as the hub's job: the sort of all rows at once needs gigabytes of the disk
        print(f"counts: folded in {time.perf_counter() - began:.0f} s")


def _dropped(owner: psycopg.Connection[Any]) -> dict[str, str]:
    """Drops every index of the audit but its primary key; the statement that builds each again, by its name."""
    found = owner.execute(
        "SELECT indexname, indexdef FROM pg_catalog.pg_indexes"
        " WHERE schemaname = 'hub' AND tablename = 'audit' AND indexname <> 'audit_pkey'"
    ).fetchall()
    for name, _definition in found:
        owner.execute(f"DROP INDEX hub.{name}")
    return {str(name): str(definition) for name, definition in found}


def _statements() -> dict[str, str]:
    """The `CREATE INDEX` statements of the migrations by the name of their index: of each the newest, and none of an
    index a later statement drops for good."""
    built: dict[str, str] = {}
    for migration in MIGRATIONS:
        file = Path(agent_hub.__file__).parent / f"db/migrations/{migration}.sql"
        text = "\n".join(line for line in file.read_text().splitlines() if not line.startswith("--"))
        for part in (part.strip() for part in text.split(";")):
            if part.startswith("DROP INDEX"):
                built.pop(part.rsplit(".", 1)[1], None)
            elif part.startswith("CREATE INDEX"):
                built[part.split()[3]] = part
    return built


@pytest.fixture
def volume(watch: Watch, owner: psycopg.Connection[Any]) -> Volume:
    """The volume; its bulk inserts are the test's own SQL (`tests/platform/hub/statement_budget.py`)."""
    with statement_budget.fixture_setup("volume"):
        return Volume(watch, owner)


Case = tuple[Actor, dict[str, str]]


def cases(volume: Volume) -> dict[str, Case]:
    """The audit lists of the module docstring: who asks, and the parameters."""
    watch = volume.watch
    admin, own, reader, now = watch.admin, volume.own, volume.reader, watch.now()

    def window(days: float, length: timedelta) -> dict[str, str]:
        start = now - timedelta(days=days)
        return {"from": format_time(start), "to": format_time(start + length)}

    old, late = window(60, timedelta(days=1)), window(4, timedelta(hours=2))
    wide = window(74, timedelta(days=60))
    skills, freeze, absent = ({"action": name} for name in ("session.skills", "org.merge_freeze", "wg.archive"))
    shown, hidden = {"wg": watch.mine.default_wg}, {"wg": watch.hidden}
    behalf = {"on_behalf_of": "01930005-0001-7000-8000-000000000000"}
    session = {"session": "01930002-00aa-7000-8000-000000000000"}
    mine = {"actor": own.id}
    history = {"action": "pr.merge_request", "target": MERGE}
    whole = {"target": watch.mine.id}
    task, target = {"task": CROWDED}, {"target": CROWDED}
    crowded = {
        "the newest row": {"limit": "1"},
        "every row": {"limit": "200"},
        "an action": {"action": "event.append", "limit": "200"},
        "a group of many": {"action": "read", "limit": "200"},
        "an absent action": {**absent, "limit": "50"},
        "a workgroup": {"wg": "01930005-00cc-7000-8000-000000000000", "limit": "200"},
        "a task": {**task, "limit": "200"},
        "a task, the newest row": {**task, "limit": "1"},
        "a task, an absent action": {**task, **absent, "limit": "50"},
        "a task with its total": {**task, "total": "true", "limit": "50"},
        "a task with its total, an absent action": {**task, **absent, "total": "true"},
        "a task the member cannot read with its total": {"task": volume.hidden_task, "total": "true"},
        "an old day": {**old, "limit": "200"},
        "an old day of a task": {**old, **task, "limit": "200"},
        "two late hours of an old action": {**late, **freeze, "limit": "50"},
        "every year": {**ENDLESS, "limit": "200"},
        "a target": {**target, "limit": "200"},
        "a target, an absent action": {**target, **absent, "limit": "50"},
        "a target, an old day": {**target, **old, "limit": "200"},
        "the organization as target": {**whole, "limit": "200"},
        "an unknown target": {"target": new_id(), "limit": "50"},
        "a history with its total": {"action": "pr.merge_request", **target, "limit": "10"},
        "a history of an old day with its total": {"action": "pr.merge_request", **target, **old, "limit": "50"},
    }
    return {
        "audit --limit 1": (admin, {"limit": "1"}),
        "audit --limit 100": (admin, {"limit": "100"}),
        "audit --action session.skills --limit 8": (admin, {**skills, "limit": "8"}),
        "audit --action session.skills --wg": (admin, {**skills, **shown, "limit": "100"}),
        "audit --task": (admin, {"task": volume.task, "limit": "100"}),
        "org skills show": (admin, {**skills, "limit": "20"}),
        "org skills show --wg": (admin, {**skills, **shown, "limit": "20"}),
        "an old action": (admin, {**freeze, "limit": "200"}),
        "an absent action": (admin, {**absent, "limit": "50"}),
        "a group": (admin, {"action": "session", "limit": "200"}),
        "a group of many": (admin, {"action": "read", "limit": "200"}),
        "a workgroup": (admin, {**hidden, "limit": "200"}),
        "an unknown workgroup": (admin, {"wg": new_id(), "limit": "200"}),
        "a session": (admin, {**session, "limit": "200"}),
        "a session, an absent action": (admin, {**session, **absent, "limit": "50"}),
        "a person": (admin, {**mine, "limit": "200"}),
        "a person, an absent action": (admin, {**mine, **absent, "limit": "50"}),
        "a person, an old action": (admin, {"actor": watch.admin.id, **freeze, "limit": "50"}),
        "on behalf of": (admin, {**behalf, "limit": "200"}),
        "on behalf of, an action without a row": (admin, {**behalf, "action": "event.append", "limit": "200"}),
        "an old day": (admin, {**old, "limit": "200"}),
        "an old day of an old action": (admin, {**old, **freeze, "limit": "200"}),
        "an old day of a workgroup": (admin, {**old, **shown, "limit": "200"}),
        "an old day of a person": (admin, {**old, **mine, "limit": "200"}),
        "two old months of a task": (admin, {**wide, "task": volume.task, "limit": "200"}),
        "two late hours": (admin, {**late, "limit": "200"}),
        "two late hours of an old action": (admin, {**late, **freeze, "limit": "50"}),
        "a task with its total": (admin, {"task": volume.task, "total": "true", "limit": "50"}),
        "a task with its total, an absent action": (admin, {"task": volume.task, **absent, "total": "true"}),
        "every year": (admin, {**ENDLESS, "limit": "200"}),
        "every year of an old action": (admin, {**ENDLESS, **freeze, "limit": "50"}),
        "a member": (own, {"limit": "200"}),
        "a member, a rare action": (own, {**skills, "limit": "50"}),
        "a member, an old action": (own, {**freeze, "limit": "50"}),
        "a member, a workgroup the member cannot read": (own, {**hidden, "limit": "200"}),
        "a member, a task": (own, {"task": volume.task, "limit": "200"}),
        "a member, a task the member cannot read": (own, {"task": volume.hidden_task, "limit": "50"}),
        "a member, a task with its total": (own, {"task": volume.task, "total": "true", "limit": "50"}),
        "a member, that task with its total": (own, {"task": volume.hidden_task, "total": "true", "limit": "50"}),
        "a member, an old day": (own, {**old, "limit": "200"}),
        "a member, an old day of a workgroup": (own, {**old, **shown, "limit": "200"}),
        "a member, two late hours of an old action": (own, {**late, **freeze, "limit": "50"}),
        "a member, two old months of an absent action": (own, {**wide, **absent, "limit": "50"}),
        "a member, own actions of an old day": (own, {**old, **mine, "limit": "200"}),
        "a member, every year": (own, {**ENDLESS, "limit": "200"}),
        "a member without rows, an old day": (reader, {**old, "limit": "200"}),
        "a member without rows": (reader, {"limit": "200"}),
        "a member without rows, a group": (reader, {"action": "session", "limit": "200"}),
        "a member without rows, that task with its total": (reader, {"task": volume.hidden_task, "total": "true"}),
        "a history with its total": (admin, {**history, "limit": "10"}),
        "a member, a history with its total": (own, {**history, "limit": "10"}),
        "a member, a history of a workgroup with its total": (own, {**history, **shown, "limit": "200"}),
        "a member, a history of an old day with its total": (own, {**history, **old, "limit": "50"}),
        "a member, a history the member cannot read": (own, {**history, **hidden, "limit": "50"}),
        "a member, the organization as target": (own, {**whole, "limit": "200"}),
        "a member, the organization as target, an absent action": (own, {**whole, **absent, "limit": "50"}),
        "a member, the organization as target, an old day": (own, {**whole, **old, "limit": "200"}),
        "a member, a task as target": (own, {"target": volume.task, "limit": "200"}),
        "a member, a task the member cannot read as target": (own, {"target": volume.hidden_task, "limit": "50"}),
        "a member without rows, a history with its total": (reader, {**history, "limit": "200"}),
        "a member, an unknown target": (own, {"target": new_id(), "limit": "50"}),
        **{f"a thousand workgroups, {name}": (volume.many, asked) for name, asked in crowded.items()},
    }


class Statement(NamedTuple):
    """One statement of the hub: whose it was, the start of its text, its time, its end (`time.perf_counter`) and its
    connection where that can be read."""

    owner: str
    text: str
    seconds: float
    ended: float
    connection: psycopg.Connection[Any] | None = None


class Slow(NamedTuple):
    """A request that breaks the bound, with its statements and the waits of each of its connections."""

    name: str
    seconds: float
    spent: tuple[Statement, ...]
    waits: tuple[server_waits.Marked | None, ...]

    def text(self) -> str:
        """Why it is slow (module docstring). Statements of other work of the hub meanwhile are listed with their owner
        and count to none of the sums."""
        mine = [item for item in self.spent if item.owner.startswith("GET ")]
        commits = sum(item.seconds for item in mine if item.text == "COMMIT")
        inside = sum(item.seconds for item in mine) - commits
        why = [f"the request took {self.seconds * 1000:.1f} ms"] if self.seconds > BOUND else []
        why += [f"a statement took {item.seconds * 1000:.1f} ms" for item in self.spent if item.seconds > BOUND]
        lines = [
            f"slow {self.name}: over {BOUND * 1000:.0f} ms, since {' and '.join(why)}",
            f"  request {self.seconds * 1000:.1f} ms: {inside * 1000:.1f} in statements,"
            f" {commits * 1000:.1f} in COMMIT, {(self.seconds - inside - commits) * 1000:.1f} outside;"
            f" {len(mine)} statements",
        ]
        slowest = sorted(self.spent, key=lambda item: -item.seconds)[:8]
        lines += [f"  statement {item.seconds * 1000:.1f} ms {item.owner} {item.text}" for item in slowest]
        lines += [f"  waits {'not known' if found is None else found.text()}" for found in self.waits]
        return "\n".join(lines)


def _connection(frame: FrameType | None) -> psycopg.Connection[Any] | None:
    """The connection of the statement whose figures are added in `frame` (`statement_budget.waited`)."""
    caller = statement_budget.timed_by(frame)
    timed = None if caller is None else caller.f_locals.get("self")
    found = getattr(timed, "_conn", None) if isinstance(timed, timing.TimedCursor) else timed
    return found if isinstance(found, psycopg.Connection) else None


def _waits(spent: tuple[Statement, ...]) -> tuple[server_waits.Marked | None, ...]:
    """Per connection what it waited for from its first statement to the end of its last."""
    spans = dict[int, tuple[psycopg.Connection[Any], float, float]]()
    for item in spent:
        if item.connection is not None:
            begun = item.ended - item.seconds
            _same, first, last = spans.get(id(item.connection), (item.connection, begun, item.ended))
            spans[id(item.connection)] = item.connection, min(first, begun), max(last, item.ended)
    return tuple(server_waits.of(connection, last - first, last) for connection, first, last in spans.values())


@contextlib.contextmanager
def _changed(owner: psycopg.Connection[Any], change: tuple[str, str], values: dict[str, str]) -> Iterator[None]:
    """A right given or withdrawn (`CHANGES`) while the block runs, one row each way."""
    assert owner.execute(change[0], values).rowcount == 1
    try:
        yield
    finally:
        assert owner.execute(change[1], values).rowcount == 1


class Bench:
    """Asks and keeps the time of every request at the hub."""

    def __init__(self, watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
        app = watch.hub.app
        assert app.middleware_stack is not None
        self.hub_time = HubTime(app.middleware_stack)
        monkeypatch.setattr(app, "middleware_stack", self.hub_time)
        for kind in limits.PER_MINUTE:  # the requests are measured, not the rate limits of one client
            monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
        self.over: dict[str, list[float]] = {}
        self.slow: list[Slow] = []
        """Every request over the bound, or with a statement over it."""
        self.spent: list[Statement] = []
        """The statements since the last request began, whose figures explain a slow one."""
        self.asked: list[tuple[float, tuple[Statement, ...]]] = []
        """The time and the statements of each request of the running case."""
        counted = timing.TIMINGS.statement

        def statement(owner: str, shape: timing.Shape, seconds: float, *limit: float) -> None:
            ended = time.perf_counter()
            self.spent.append(Statement(owner, shape.text[:60], seconds, ended, _connection(sys._getframe(1))))
            counted(owner, shape, seconds, *limit)

        monkeypatch.setattr(timing.TIMINGS, "statement", statement)

    def _get(self, name: str, actor: Actor, path: str, asked: dict[str, str]) -> dict[str, Any]:
        """One request of the case `name` and its answer."""
        self.spent.clear()
        response = actor.browser.get(path, params=asked, extensions={"contract": False})
        seconds, spent = self.hub_time.seconds[-1], tuple(self.spent)
        self.asked.append((seconds, spent))
        if max(seconds, *(item.seconds for item in spent), 0.0) > BOUND:
            self.slow.append(Slow(name, seconds, spent, _waits(spent)))
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        return body

    def _read(self, name: str, actor: Actor, path: str, query: dict[str, str]) -> tuple[int, int]:
        """The pages of a list until `limit` rows are held, the list ends or `PAGES` are read; how many of both."""
        events = path.endswith("/events")
        rows, following, way = ("events", "next_after", "after") if events else ("rows", "next_before", "before")
        held, pages, asked = 0, 0, dict(query)
        while pages < PAGES:
            body, pages = self._get(name, actor, path, asked), pages + 1
            held += len(body[rows])
            if body[following] is None or held >= int(query.get("limit", "50")):
                break
            asked[way] = str(body[following])
            asked.pop("total", None)  # goes with the first page alone
        return held, pages

    def _told(self, name: str, held: int, pages: int) -> None:
        """Prints the slowest request of the case and keeps those over the bound."""
        slowest, spent = max(self.asked, key=lambda item: item[0])
        print(f"ms {name}: slowest {slowest * 1000:.1f} of {len(self.asked)} requests; {held} rows in {pages} pages")
        if slowest > BOUND / 2:
            parts = [(round(item.seconds * 1000, 1), f"{item.owner} {item.text}") for item in spent]
            print(f"   {name}: {sorted(parts, reverse=True)[:5]}")
        if slowest > BOUND:
            self.over[name] = [round(seconds * 1000, 1) for seconds, _spent in self.asked if seconds > BOUND]
        self.asked.clear()

    def ask(self, name: str, actor: Actor, path: str, query: dict[str, str]) -> None:
        """`RUNS` times the pages of a list."""
        held = pages = 0
        for _run in range(RUNS):
            held, pages = self._read(name, actor, path, query)
        self._told(name, held, pages)

    def ask_between(
        self,
        name: str,
        actor: Actor,
        path: str,
        query: dict[str, str],
        changed: Callable[[], contextlib.AbstractContextManager[None]],
    ) -> None:
        """`RUNS` times a list whose first page ends within its search and whose further pages are read after a
        change of the member's rights (`_changed`)."""
        held = pages = 0
        for _run in range(RUNS):
            with pytest.MonkeyPatch.context() as patched:
                patched.setattr(walk, "PAGE_SECONDS", 0)
                first = self._get(name, actor, path, query)
            assert first["rows"] == []
            assert first["next_before"] is not None
            with changed():
                held, pages = self._read(name, actor, path, {**query, "before": first["next_before"]})
        self._told(name, held, pages + 1)


def test_a_slow_request_is_told_with_its_statements_commit_and_waits() -> None:
    route = "GET /v1/orgs/{org}/audit"
    commit = 1.1 * BOUND * 1000
    spent = (
        Statement(route, "SELECT seq", 0.02, 1.02),
        Statement(route, "COMMIT", 1.1 * BOUND, 1.14),
        Statement("job audit.counts", "SELECT fold", 0.05, 1.15),
    )
    assert Slow("a member", 1.1 * BOUND + 0.04, spent, (None,)).text().splitlines() == [
        f"slow a member: over {BOUND * 1000:.0f} ms, since the request took {commit + 40:.1f} ms and a statement took"
        f" {commit:.1f} ms",
        f"  request {commit + 40:.1f} ms: 20.0 in statements, {commit:.1f} in COMMIT, 20.0 outside; 2 statements",
        f"  statement {commit:.1f} ms {route} COMMIT",
        "  statement 50.0 ms job audit.counts SELECT fold",
        f"  statement 20.0 ms {route} SELECT seq",
        "  waits not known",
    ]


def test_a_request_over_the_bound_is_kept_with_its_connections_and_waits(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a bound of 0 every request is a slow one: each is kept with its statements, `COMMIT` among them, the
    connection of each and what that one waited for."""
    monkeypatch.setattr(sys.modules[__name__], "BOUND", 0)
    bench = Bench(watch, monkeypatch)
    bench.ask("an admin", watch.admin, f"/v1/orgs/{watch.mine.id}/audit", {"limit": "1"})
    assert len(bench.slow) == len(bench.over["an admin"]) == RUNS
    for slow in bench.slow:
        own = [item for item in slow.spent if item.owner.startswith("GET ")]
        assert "COMMIT" in {item.text for item in own}
        assert all(item.connection is not None for item in own)
        assert sum(item.seconds for item in own) <= slow.seconds
        assert slow.waits
        assert all(found is not None and found.text().startswith("cause=") for found in slow.waits)


@pytest.mark.timing
@pytest.mark.timeout(4800 if PRODUCTION else 1200)
def test_every_request_and_statement_of_the_audit_list_stays_within_the_maximum(
    volume: Volume, migrated_db: HubDatabase, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    quiet(migrated_db, "hub.audit", *COUNTS, "hub.event", "hub.task", "hub.session", "hub.wg", "hub.wg_access")
    bench = Bench(volume.watch, monkeypatch)
    try:
        _measure(bench, volume, owner)
    finally:
        for slow in bench.slow:
            print(slow.text())


def _measure(bench: Bench, volume: Volume, owner: psycopg.Connection[Any]) -> None:
    """Asks every case of the module docstring and judges each request and statement."""
    watch = volume.watch
    timing.TIMINGS.snapshot(interval=True)  # the figures of the statements count from here
    timing.TIMINGS.written()
    path = f"/v1/orgs/{watch.mine.id}/audit"
    listed = cases(volume)
    for name, (actor, query) in listed.items():
        bench.ask(name, actor, path, query)
    rights = "SELECT wg_id, user_id, access, granted_seq, revoked_seq FROM hub.wg_access ORDER BY wg_id, user_id"
    before = owner.execute(rights).fetchall()
    for name, (member, change) in CHANGES.items():
        reader: Actor = getattr(volume, member)
        changed = functools.partial(_changed, owner, change, {"hidden": watch.hidden, "user": reader.id})
        for asked in ("every row", "an absent action", "a task", "a target"):
            query = listed[f"a thousand workgroups, {asked}"][1]
            bench.ask_between(f"{name}, {asked}", reader, path, query, changed)
    assert owner.execute(rights).fetchall() == before
    empty = f"/v1/orgs/{watch.other.id}/audit"  # hardly a row, while the whole audit is full of others'
    for name, window in {"every row": {}, "every year": ENDLESS}.items():
        bench.ask(f"another organization, {name}", watch.other.founder, empty, {**window, "limit": "50"})
    settings = {"kinds": SKILLS, "after": "0", "limit": "1000"}
    scope = f"/v1/scopes/{watch.mine.id}/events"
    bench.ask("org skills show, the events", watch.admin, scope, settings)
    names = {"kinds": "task.meta,task.agent_name", "task": volume.task, "after": "0", "limit": "1000"}
    scope = f"/v1/scopes/{watch.mine.default_wg}/events"
    bench.ask("audit, the name of a main agent", watch.admin, scope, names)
    routes = ("GET /v1/orgs/{org}/audit", "GET /v1/scopes/{scope_id}/events")
    statements = [item for item in timing.TIMINGS.snapshot().statements if item.owner in routes]
    assert {item.owner for item in statements} == set(routes)
    for item in sorted(statements, key=lambda item: -item.largest)[:12]:
        print(f"ms statement {item.owner} {item.shape.text[:70]!r} n {item.count} max {item.largest * 1000:.1f}")
    assert bench.over == {}
    slow = {item.shape.text[:200]: item.largest for item in statements if item.largest > BOUND}
    assert slow == {}
