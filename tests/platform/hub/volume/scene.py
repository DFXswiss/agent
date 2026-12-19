"""The scene of the hub calls at a volume like production's (ADR-1191 section 7; `test_hub_calls_at_volume.py`).

One template task is built through the hub's own test helpers (`Desk`: the browser API for the task and its prompts,
`agent_hub.sessions.transitions.apply` for the device's transitions, as the outbox applies them): `TEMPLATE_SESSIONS`
main sessions of `TEMPLATE_TURNS` turns each, a refused prompt in some of them, a failed one between them, and one
prompt waiting for the live session at the end. Then SQL copies every row of that task (`CLONED`) `tasks - 1` times:
every ID that names no principal, org, workgroup or device is replaced by a version 7 UUID of its own per copy, every
time shifted by the copy's number of seconds (so the copies' rows interleave and lie spread over the tables as in
production), the copies' audit rows get the chain's next sequence numbers in time order and the prompt events the
scope's next sequence numbers. The first `DEVICE_TASKS` copies stay on the measured device (its large batch); the
others go in turn to `OTHER_DEVICES` further devices of the workgroup (`fleet`: org devices made, joined and assigned
to `wg` through the hub's own helpers, online with the reported capacity before every measured request, like the
scene's two), so the scheduler's reads of the workgroup (V7) see 42 devices with every session of the scene. Then
`pad_audit` audit rows of other actions over the whole period, a vacuum with analyze (what autovacuum does after a
load), and an unvacuumed tail of `TAIL` audit rows and transitions of live sessions of other devices (what arrives
between two vacuums).

The copies are written with `session_replication_role = replica` by the database's superuser, so no trigger of the
hub runs for them (they are history, not new writes); the hub's own writes during the measurement run every trigger.

**The copy and how it differs from production** (compared per table, the template's rows against the copies', at 50
tasks on 2026-12-16):

- The template's device sends a heartbeat before each prompt (`desk.online`), as a working device does. Until #1382's
  fifth round it did not: each turn moved the clock about 58 s past the presence window of 30 s, every prompt of the
  template found the device offline and wrote `prompt.waiting_for_device` to the writer, 1,611 of them, and the copy
  multiplied them onto that one recipient (2,617,875 unread rows at 1,625 tasks). Now the template writes no
  notification at all, so the copies have none either: production's notifications per user are unknown here, and no
  call's figure rests on a notification count.
- Every task belongs to one owner, the writer, and one workgroup: production spreads tasks over many people and
  workgroups, so the reads per user or workgroup (V12, V16) see all 1,625 tasks at once, and V7's scheduler reads every
  device of the one workgroup with all its sessions.
- Tables the scene leaves empty: every call except V3 reads some, on no rows, where production has rows whose number
  is not known here (no production figures, `docs/platform/hub-call-inventory.md`). Found mechanically on 2026-12-16:
  the full statements of one warm request of every call from the hub's recording, every `hub` table they name after
  FROM, JOIN, UPDATE or DELETE, and the row count of each in a scene of 400 tasks. Per call, the empty tables and the
  kind of read (by the statement's predicate and the table's indexes in the migrations):
  - V1 (29 tables): per task or session (`operation`, `child_jobs`, `child_prompt`, `context_object`, `log_query`,
    `task_mode`, the placement's `vm`, `hosted_orchestrator_task`), per device (`vm` to switch, `mac_booking`,
    `dfx_key`, `credential_notice`, `device_request`, `monitor_run`, `session_ping` of its sessions), per scope
    (`agent_profile`, `github_default`, `github_enablement`, `wg_vm_policy`, `user_settings`), per workgroup with a
    range (`monitor_wake`, `monitor`), and whole-table reads that grow with all their rows (`central_certificate`,
    `subscription_use` with `subscription_account` and `credential`, `hosted_orchestrator`, `dfx_issuer`,
    `price_list`, the newest `platform_entry`).
  - V2 (9): per task or session (`operation`, `pr_link`, `task_key`, `task_mode`, `monitor`, `work_log`,
    `urgency_hold`), per organization (`org_device`), and a range over the device's VMs (`vm`, for a session
    without a VM).
  - V3: none.
  - V4 (4): per session (`usage_counter`, `subscription_usage` with `credential`), the newest `platform_entry`.
  - V6 (13): per task or session (`operation`, `pr_link`, `task_key`, `task_mode`, `monitor`, `work_log`,
    `urgency_hold`), per device in a time window (`device_vm_queue`), per organization (`org_device`), the newest
    `platform_entry`, and a range over the workgroup's open pull request links (`pr_link` with `pr_link_watch`,
    `pr_involvement`, `auto_merge_state`).
  - V8 (1): a point lookup (`agent`).
  - V12 (8): per task of its 200 (`pr_link` three times, `task_key`, `task_mode`, `monitor`, `work_log`, the
    reader's `task_pin`), point lookups (`operation` by the task's request, `agent`).
  - V16 (5): per task of its 50 and of their child tasks (`pr_link` three times, `task_key`, `task_mode`, `monitor`,
    `work_log`).
  - V27 (2): per user (`host_bridge`, `host_release`).
  - V7 (20): per task (its new task's `pr_link`, `operation`, `task_key`, `task_mode`, `monitor`, `work_log`,
    `urgency_hold`, `usage_counter`), per user (`credential`, `user_settings`), per organization (`dfx_key`,
    `org_task_handling`, `org_device`), per workgroup (`wg_agent_default`, `mac_booking`, a range over its `vm`), per
    device (failed starts in `operation`, `central_certificate`) and whole-table reads (`subscription_use` with
    `credential`, `price_list`, the newest `platform_entry`).
  A per-task, per-session or point read probes an index by its key (`pr_link_task`, `operation_task`,
  `operation_session`, `task_key_open`, `work_log_live`, `urgency_hold_open`, primary keys), so its cost grows with
  the rows of one key, not of the table; a range or whole-table read grows with the rows it covers, which no figure
  of this test shows. No table a call reads is non-empty but far below the template's proportion: of those that name
  tasks or sessions, none has fewer rows than a quarter of the template's rows times the scene's tasks.
- The copies' audit rows, the padding (`PAD`) and the tail (`TAIL_SQL`) carry placeholder hashes (`md5` of their
  sequence numbers), not the chain of `agent_hub.audit.chain`: the audit chain of the scene does not verify.
- The copies from the `DEVICE_TASKS`-th on run on the `OTHER_DEVICES` devices of `fleet`, about 40 tasks each, all
  of them online: production's number of devices per workgroup, their sessions and how many are online are not known
  here. Up to head 57c58a1 of #1382 these copies ran on device IDs that `hub.device` and `hub.wg_device` did not
  have, so the scheduler read only the scene's two devices (the sessions of 31 and 3 tasks).
- The template's task gets no task key (`hub.task_key`), so no copy has one; the starts of the prompt routing
  (`hub.prompt_route_start`) are not copied but recorded as production got them (below).
- Every copy is shifted by its number of seconds, so the 1,625 copies of one day of work start within 27 minutes of
  each other; the padded audit rows (`session.usage` with a filler detail) stand for other actions.
- The tail (`TAIL_SQL`) gives 20 transitions, `working` then `idle`, to `TAIL / 20` live sessions of other devices,
  so their waiting prompts count as taken: in a probe (2026-12-16) two copies of other devices showed an empty queue,
  also after a new prompt, while templates without the tail keep their waiting prompt on either device. So the calls
  that need a task's queue (V3 reads it, V6 and V8 write it) use templates built through the hub: V3 the measured
  template (its device is the measured one, which the tail spares), V6 and V8 templates of their own on
  `other_device` (`build_template` with a device), built before the measured one so they are older than every copy,
  and kept out of the tail (`clone`'s `keep`).
- The tables `CLONED` does not name are not copied; among the tables with a `task_id` or `session_id` column the
  comparison found no other one with rows of the template (tables keyed otherwise were not compared).

**The starts of the prompt routing** (`hub.prompt_route_start`, #1341): the hub records them with the writes that make
them, which the copies do not pass through, and a start's fingerprint (`seq_mark`, `sessions_before`) names the
template's prompt numbers, not a copy's - so the copies get theirs the way production's history got them: the backfill
of migration `20261215234412_prompt_route_start` (`BACKFILL`, read from the migration itself), then the work of the
job `prompts.route_starts` (`agent_hub.sessions.jobs`) until a whole sweep stores nothing (`route_starts`). `starts`
then counts the tasks whose newest start is still a start (`agent_hub.sessions.prompts.STILL_A_START`), so the test
can assert that no task lost its start; without them `GET /v1/device/state` routes every prompt of a task, the path
before #1341.

Production's volume (the sources of `PRODUCTION`): about 11.8 million audit rows on 2026-12-14 (ADR-1191, Context;
KONZEPT E-87); 12 million audit rows of 10 GB and 5.4 million session transitions of 402 MB in a production-sized
measurement (runbooks/platform-release.md); a fifth of the tables being 2.4 million audit rows and 1.1 million
transitions on 2026-12-14 (ADR-111, its vacuum addendum). The scene's own counts are measured after the build
(`counts`) and printed with the result.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

import agent_hub.db
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.sessions import jobs, prompts
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.tasks.support import Desk

MIGRATION = Path(agent_hub.db.__file__).parent / "migrations" / "20261215234412_prompt_route_start.sql"


def _backfill() -> str:
    """The backfill statement of the migration that brought `hub.prompt_route_start` (module docstring)."""
    text = MIGRATION.read_text(encoding="utf-8")
    start = text.index("INSERT INTO hub.prompt_route_start")
    return text[start : text.index(";\n", start)]


BACKFILL = _backfill()
STARTS_SQL = (
    "SELECT count(*), count(r.session_id), count(DISTINCT r.sessions_before) FROM hub.task t"
    " LEFT JOIN LATERAL (SELECT r.session_id, r.sessions_before FROM hub.prompt_route_start r WHERE r.task_id = t.id"
    f"{prompts.STILL_A_START} ORDER BY r.created_at DESC, r.session_id DESC LIMIT 1) r ON true"
)
"""The tasks, those whose newest start is still a start, and how many different positions those starts have."""

PRODUCTION = {"audit": 12_000_000, "session_transition": 5_400_000}
"""The row counts of production the scene aims at (module docstring)."""
TEMPLATE_SESSIONS = 14
TEMPLATE_TURNS = 115
FAILED = frozenset({4, 9})
"""Main sessions (1-based) that end `failed` (`oom`: no attempt follows)."""
REFUSED = frozenset({2, 7, 12})
"""Main sessions with one refused prompt (`session.prompt_refused`) in their middle."""
DEVICE_TASKS = 30
"""Tasks of the measured device (its large batch, inventory V1)."""
OTHER_DEVICES = 40
TAIL = 10_000
CLONED = (
    # table, the column that names the template's rows, the time column of the insert order
    ("task", "id", "created_at"),
    ("task_combination", "task_id", "created_at"),
    ("task_attention", "task_id", "since"),
    ("task_watcher", "task_id", "since"),
    ("task_transition", "task_id", "at"),
    ("notification", "task_id", "created_at"),
    ("session", "task_id", "created_at"),
    ("session_access", "session_id", "decided_at"),
    ("access_decision", "session_id", "decided_at"),
    ("session_transition", "session_id", "received_at"),
    ("event", "task_id", "received_at"),
    ("audit", "task_id", "at"),
)
BY_SESSION = frozenset({"session_access", "access_decision", "session_transition"})
DEVICE_COLUMNS = frozenset({("session", "device_id"), ("access_decision", "device_id"), ("audit", "device_id")})
UUID_RE = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
V7 = (
    "CREATE FUNCTION pg_temp.v7(seed text) RETURNS uuid LANGUAGE sql IMMUTABLE AS $$"
    " SELECT overlay(overlay(md5(seed) placing '7' from 13) placing"
    " substr('89ab', (('x' || substr(md5(seed), 17, 1))::bit(4)::int % 4) + 1, 1) from 17)::uuid $$"
)
"""A version 7 UUID of RFC 4122's variant per seed (the hub checks the version of every ID it audits)."""
COUNTED = ("audit", "session_transition", "task_transition", "event", "session", "task", "notification")
SPECIAL = {
    # an audit row's target that is a copied ID names the copy's row; a task's number and rank stay unique per copy
    ("audit", "target_id"): (
        f"CASE WHEN x.target_id ~ '{UUID_RE}' AND x.target_id::uuid NOT IN (SELECT id FROM shared)"
        " THEN pg_temp.v7(x.target_id || ':' || k)::text ELSE x.target_id END"
    ),
    ("task", "number"): "x.number + 100000 + k",
    ("task", "rank"): "'z' || lpad(k::text, 6, '0') || '1'",
}
"""The columns of a copy `k` of a template row `x` with an expression of their own (`_copied`)."""


@dataclass(frozen=True)
class Template:
    """The template task, its main sessions in order (the last one live, with a waiting prompt) and the device."""

    task: str
    mains: tuple[str, ...]
    device: str


def _refuse(desk: Desk, session: str, device: Actor) -> None:
    """The guest refused a prompt: it is consumed without a turn (`session.prompt_refused`)."""
    with desk.hub.pool.connection() as connection, connection.transaction():
        append_audit(
            connection,
            AuditRow(
                at=desk.hub.clock(),
                actor_kind="device",
                actor_id=UUID(device.id),
                action="session.prompt_refused",
                result="ok",
                session_id=UUID(session),
                detail={"reason": "unregistered"},
            ),
        )


def build_template(
    desk: Desk, device: Actor | None = None, sessions: int = TEMPLATE_SESSIONS, turns: int = TEMPLATE_TURNS
) -> Template:
    """A template task through the hub's own paths (module docstring) on `device` (default the scene's measured
    device); the hub's clock advances as a day of work. Only `device` is online while it is built, so every session
    of the task is placed on it (asserted)."""
    clock = desk.hub.clock
    device = device or desk.scene.device
    writer = desk.scene.writer
    desk.execute(
        "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id <> %s AND disconnected_at IS NULL",
        clock(),
        device.id,
    )
    desk.online(device)
    # the scene spans days of the hub's clock: the test's browser sessions stay valid throughout
    desk.execute("UPDATE hub.browser_session SET expires_at = %s", clock() + timedelta(days=3650))
    task, session = desk.started()
    mains = [session]
    desk.walk(session, "vm_assigning", "prompt_delivering", "working", device=device)
    for number in range(1, sessions + 1):
        session = mains[-1]
        for turn in range(turns):
            clock.advance(40)
            desk.transition(session, "idle", device=device)
            clock.advance(15)
            desk.online(device, load=None)  # a working device's heartbeat (module docstring, "The copy and ...")
            response = desk.prompt(writer, task)
            assert response.status_code == 200, response.text
            clock.advance(3)
            if number in REFUSED and turn == turns // 2:
                _refuse(desk, session, device)
                continue
            desk.transition(session, "working", device=device)
        clock.advance(40)
        desk.transition(session, "idle", device=device)
        if number == sessions:
            clock.advance(30)
            desk.online(device, load=None)
            assert desk.prompt(writer, task).status_code == 200  # one prompt waiting for the live session
            break
        clock.advance(600)
        if number in FAILED:
            desk.transition(session, "failed", "oom", device=device)
        else:
            desk.walk(session, "stopping", "stopped", device=device)
        clock.advance(3600)
        desk.online(device)
        response = desk.prompt(writer, task)
        assert response.status_code == 200, response.text
        following = response.json()["session_id"]
        assert following != session
        mains.append(following)
        clock.advance(5)
        desk.walk(following, "vm_assigning", "prompt_delivering", "working", device=device)
    desk.online(device)
    placed = desk.rows("SELECT DISTINCT device_id FROM hub.session WHERE task_id = %s", task)
    assert [str(row[0]) for row in placed] == [device.id], f"a session of the template is on another device: {placed}"
    return Template(task=task, mains=tuple(mains), device=device.id)


def _columns(connection: psycopg.Connection[Any], table: str) -> list[tuple[str, str]]:
    return [
        (str(name), str(kind))
        for name, kind in connection.execute(
            "SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = 'hub'"
            " AND table_name = %s ORDER BY ordinal_position",
            (table,),
        ).fetchall()
    ]


def _literal(value: str) -> str:
    """A UUID as an SQL literal (checked: the copies' statements are utility statements without parameters)."""
    return f"'{UUID(value)}'::uuid"


def fleet(desk: Desk, world: World, count: int = OTHER_DEVICES) -> tuple[Actor, ...]:
    """The further devices of the scene's workgroup (module docstring): org devices made, joined to the org and
    assigned to `wg` through the hub's own helpers, bound to the org as the scene's two are (`owner_org`). Made right
    after the scene, while its invites are valid (they expire with the hub's clock, which the templates move by
    days)."""
    made = tuple(world.device() for _ in range(count))
    for device in made:
        world.join(desk.scene.draft, device, wgs={desk.wg: "device"})
    desk.execute(
        "UPDATE hub.device SET owner_org = %s WHERE id = ANY(%s::uuid[])", desk.org, [device.id for device in made]
    )
    return made


def _copied(table: str, name: str, kind: str, template: Template, devices: tuple[str, ...]) -> str:
    """The expression of one column of a copy `k` of the template row `x`."""
    if (table, name) in DEVICE_COLUMNS:
        found = "ARRAY[" + ", ".join(_literal(device) for device in devices) + "]"
        return (
            f"CASE WHEN x.{name} IS NULL OR x.{name} <> {_literal(template.device)} OR k < {DEVICE_TASKS}"
            f" THEN x.{name} ELSE ({found})[(k % {len(devices)}) + 1] END"
        )
    if (table, name) in SPECIAL:
        return SPECIAL[(table, name)]
    if kind == "uuid":
        return (
            f"CASE WHEN x.{name} IS NULL OR x.{name} IN (SELECT id FROM shared) THEN x.{name}"
            f" ELSE pg_temp.v7(x.{name}::text || ':' || k) END"
        )
    if kind.startswith("timestamp"):
        return f"x.{name} + k * interval '1 second'"
    return f"x.{name}"


def _template_rows(table: str, key: str, template: Template) -> str:
    """The condition of the template's rows of `table`."""
    task = _literal(template.task)
    if table in BY_SESSION:
        return f"x.{key} IN (SELECT id FROM hub.session WHERE task_id = {task})"
    if table == "audit":  # also the rows of its sessions that name no task (the refusals)
        return f"(x.task_id = {task} OR x.session_id IN (SELECT id FROM hub.session WHERE task_id = {task}))"
    return f"x.{key} = {task}"


def _copy(
    connection: psycopg.Connection[Any],
    table: str,
    key: str,
    at: str,
    *,
    tasks: int,
    template: Template,
    devices: tuple[str, ...],
) -> None:
    columns = _columns(connection, table)
    names = ", ".join(name for name, _kind in columns)
    select = ", ".join(f"{_copied(table, name, kind, template, devices)} AS {name}" for name, kind in columns)
    source = f"FROM hub.{table} x, generate_series(1, {tasks - 1}) k WHERE {_template_rows(table, key, template)}"
    if table == "audit":
        connection.execute(f"CREATE TEMPORARY TABLE staged AS SELECT {select}, x.seq AS old_seq, k {source}")
        values = ", ".join(
            "top.seq + z.n"
            if name == "seq"
            else "md5((top.seq + z.n - 1)::text) || md5((-(top.seq + z.n - 1))::text)"
            if name == "prev_hash"
            else "md5((top.seq + z.n)::text) || md5((-(top.seq + z.n))::text)"
            if name == "hash"
            else f"z.{name}"
            for name, _kind in columns
        )
        connection.execute(
            f"INSERT INTO hub.audit ({names}) SELECT {values} FROM (SELECT s.*, row_number() OVER"
            " (ORDER BY s.at, s.k, s.old_seq) AS n FROM pg_temp.staged s) z, (SELECT max(seq) AS seq FROM hub.audit)"
            " top ORDER BY z.n"
        )
        connection.execute("DROP TABLE pg_temp.staged")
        return
    if table == "event":
        connection.execute(f"CREATE TEMPORARY TABLE staged AS SELECT {select}, k {source}")
        values = ", ".join(
            "head.seq + row_number() OVER (PARTITION BY s.scope_id ORDER BY s.received_at, s.k, s.scope_seq)"
            if name == "scope_seq"
            else f"s.{name}"
            for name, _kind in columns
        )
        connection.execute(
            f"INSERT INTO hub.event ({names}) SELECT {values} FROM pg_temp.staged s JOIN (SELECT scope_id,"
            " max(scope_seq) AS seq FROM hub.event GROUP BY scope_id) head USING (scope_id)"
            " ORDER BY s.received_at, s.k"
        )
        connection.execute("DROP TABLE pg_temp.staged")
        # the scopes' heads follow their events, so the hub's next append continues them
        connection.execute(
            "UPDATE hub.scope_head h SET seq = e.seq FROM (SELECT scope_id, max(scope_seq) AS seq FROM hub.event"
            " GROUP BY scope_id) e WHERE e.scope_id = h.scope_id"
        )
        return
    connection.execute(
        f"INSERT INTO hub.{table} ({names}) SELECT {select} {source} ORDER BY x.{at} + k * interval '1 second'"
    )


PAD = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, session_id, detail, prev_hash, hash)
SELECT top.seq + g, date_trunc('milliseconds', span.first + (g::float8 / %(pad)s) * (span.last - span.first)), 'device',
  'session.usage', 'ok', p.org_id, p.task_id, p.id, jsonb_build_object('pad', repeat(md5(g::text), 3)),
  md5((top.seq + g - 1)::text) || md5((-(top.seq + g - 1))::text),
  md5((top.seq + g)::text) || md5((-(top.seq + g))::text)
FROM generate_series(1, %(pad)s) g
  CROSS JOIN (SELECT max(seq) AS seq FROM hub.audit) top
  CROSS JOIN (SELECT min(at) AS first, max(at) AS last FROM hub.audit WHERE task_id IS NOT NULL) span
  JOIN pg_temp.pick p ON p.no = (g::bigint * 7919) %% (SELECT count(*) FROM pg_temp.pick)
"""
"""Audit rows of other actions for sessions picked in turn, spread over the whole period in time order."""
TAIL_SQL = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, session_id, detail, prev_hash, hash)
SELECT top.seq + g, date_trunc('milliseconds', %(now)s::timestamptz), 'device', 'session.usage', 'ok', p.org_id,
  p.task_id, p.id, '{}'::jsonb, md5((top.seq + g - 1)::text) || md5((-(top.seq + g - 1))::text),
  md5((top.seq + g)::text) || md5((-(top.seq + g))::text)
FROM generate_series(1, %(tail)s) g CROSS JOIN (SELECT max(seq) AS seq FROM hub.audit) top
  JOIN pg_temp.pick p ON p.no = (g::bigint * 7919) %% (SELECT count(*) FROM pg_temp.pick);
INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)
SELECT s.id, m.top + q, CASE WHEN q %% 2 = 1 THEN 'working' ELSE 'idle' END, %(now)s, %(now)s
FROM (SELECT id FROM hub.session WHERE state NOT IN ('stopped', 'failed') AND device_id <> %(device)s::uuid
  AND depth = 0 AND task_id <> ALL(%(keep)s::uuid[]) ORDER BY id LIMIT %(tail_sessions)s) s
  CROSS JOIN LATERAL (SELECT max(seq) AS top FROM hub.session_transition t WHERE t.session_id = s.id) m,
  generate_series(1, 20) q
"""
"""What arrives between two vacuums: `TAIL` audit rows and `TAIL` transitions (20 for each of `TAIL / 20` live
sessions of other devices, not of the tasks `keep` names), not vacuumed. The transitions end `idle` after a `working`,
so a prompt waiting for such a session counts as taken (module docstring, "The copy and how it differs")."""


def clone(
    admin: psycopg.Connection[Any],
    template: Template,
    tasks: int,
    pad_audit: int,
    now: Any,
    *,
    devices: tuple[str, ...],
    keep: tuple[str, ...] = (),
) -> dict[str, float]:
    """Copy the template to `tasks` tasks and pad the audit (module docstring), as the database's superuser `admin`
    (autocommit); the seconds of each step. The copies from the `DEVICE_TASKS`-th on run on `devices` in turn (the
    workgroup's further devices, `fleet`). The tail's transitions leave the tasks `keep` names alone."""
    assert devices, "the copies need the workgroup's further devices (`fleet`)"
    seconds: dict[str, float] = {}
    params = {
        "device": template.device,
        "pad": pad_audit,
        "tail": TAIL,
        "now": now,
        "tail_sessions": TAIL // 20,
        "keep": list(keep),
    }
    admin.execute("SET session_replication_role = replica")
    admin.execute("SET maintenance_work_mem = '512MB'")
    admin.execute(V7)
    admin.execute(
        "CREATE TEMPORARY TABLE shared AS SELECT id FROM hub.principal UNION SELECT id FROM hub.org"
        " UNION SELECT id FROM hub.wg UNION SELECT id FROM hub.device"
    )
    admin.execute("CREATE INDEX ON shared (id)")
    for table, key, at in CLONED:
        started = time.monotonic()
        _copy(admin, table, key, at, tasks=tasks, template=template, devices=devices)
        seconds[table] = time.monotonic() - started
    started = time.monotonic()
    admin.execute(
        "CREATE TEMPORARY TABLE pick AS SELECT row_number() OVER (ORDER BY id) - 1 AS no, id, task_id, org_id"
        " FROM hub.session"
    )
    admin.execute("CREATE UNIQUE INDEX ON pick (no)")
    admin.execute(PAD, params)
    seconds["pad"] = time.monotonic() - started
    started = time.monotonic()
    for table in ("audit", "event", "session", "session_transition", "task", "session_access", "access_decision"):
        admin.execute(f"VACUUM (ANALYZE) hub.{table}")
    seconds["vacuum"] = time.monotonic() - started
    for statement in TAIL_SQL.split(";\n"):
        admin.execute(statement, params)
    admin.execute("ANALYZE hub.audit, hub.session_transition")
    admin.execute("SET session_replication_role = origin")
    return seconds


def route_starts(pool: ConnectionPool[Any], now: datetime) -> int:
    """The work of the job `prompts.route_starts` until a whole sweep over the tasks with a main session that has not
    ended stores nothing: its task query and batch (`jobs.TASKS_SQL`, `jobs.BATCH`), `prompts.record_starts` per task
    in a transaction of its own, as the job's passes do; the rows stored in all."""
    total = 0
    while True:
        stored, last = 0, UUID(int=0)
        while True:
            with pool.connection() as connection:
                tasks = [row[0] for row in connection.execute(jobs.TASKS_SQL, (last, jobs.BATCH)).fetchall()]
            for task in tasks:
                with pool.connection() as connection, connection.transaction():
                    stored += prompts.record_starts(connection, [task], now)
            if len(tasks) < jobs.BATCH:
                break
            last = tasks[-1]
        total += stored
        if stored == 0:
            return total


def starts(connection: psycopg.Connection[Any]) -> tuple[int, int, int]:
    """The tasks, those whose newest start is still a start, and the different positions of those starts
    (`STARTS_SQL`)."""
    found = connection.execute(STARTS_SQL).fetchone()
    assert found is not None
    return int(found[0]), int(found[1]), int(found[2])


def counts(connection: psycopg.Connection[Any], device: str) -> dict[str, int]:
    """The row counts the scene is judged by: its tables and the measured device's batch."""
    found = {
        table: int(connection.execute(f"SELECT count(*) FROM hub.{table}").fetchone()[0])  # type: ignore[index]
        for table in COUNTED
    }
    (prompts,) = connection.execute("SELECT count(*) FROM hub.event WHERE kind = 'prompt'").fetchone()  # type: ignore[misc]
    (device_mains,) = connection.execute(  # type: ignore[misc]
        "SELECT count(*) FROM hub.session WHERE device_id = %s AND depth = 0", (device,)
    ).fetchone()
    (size,) = connection.execute("SELECT pg_database_size(current_database())").fetchone()  # type: ignore[misc]
    return {
        **found,
        "prompt events": int(prompts),
        "device main sessions": int(device_mains),
        "database MiB": int(size) // 2**20,
    }
