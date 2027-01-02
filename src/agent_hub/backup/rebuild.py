"""`agent-hub rebuild-projections [--check]`: rebuild every projection from its sources (02-data-model.md 1.3).

The rebuilders are discovered (ADR-027 section 4: `<area>/projections.py:REBUILDERS`, a mapping from a name to a
function that rebuilds inside the caller's transaction and returns the number of objects it rebuilt). The registered
rebuilders take `(connection, config)`; a rebuilder that takes only `(connection)` (the platform log's, which needs no
configuration) is called with the connection alone (decision DR-01 4). They run in the order of their names, all in one
transaction.

`rebuild` compares the stored state before and after: a digest of every table that is not append-only (append-only
tables cannot change). The tables whose digest changed are the `differences` - with `check` the transaction is rolled
back and differences mean that the incremental state does not equal the rebuilt one; without `check` the rebuilt
state is committed and the differences name what the rebuild repaired.

Concurrent writers: before the digests the transaction takes `EXCLUSIVE` locks on every table that is not append-only
(sorted, waiting at most `lock_timeout`), so no hub request changes a projection between the digests and the
rebuild; reads continue. The hub keeps running. The tables of `NOT_PROJECTED` are neither locked nor digested.
"""

from __future__ import annotations

import hashlib
import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast

import psycopg

from agent_hub.backup.tables import EXCLUDED_APPEND_ONLY, RULE_BY_TABLE, schema_tables
from agent_hub.config import HubConfig
from agent_hub.registry import PROJECTION_REBUILDERS, merge_mappings

Connection = psycopg.Connection[Any]
Rebuilder = Callable[..., int]
LOCK_TIMEOUT_MS = 30000
DIGEST_ROWS = 10_000
"""Row digests read per fetch (32 characters each)."""


@dataclass(frozen=True)
class RebuildResult:
    """What a run rebuilt (`name -> count`) and the tables whose content changed."""

    rebuilt: Mapping[str, int]
    differences: tuple[str, ...]

    def report(self, *, check: bool) -> dict[str, object]:
        """The JSON line of the CLI."""
        return {
            "ok": not (check and self.differences),
            "check": check,
            "rebuilt": dict(self.rebuilt),
            "differences": list(self.differences),
        }


def rebuilders() -> dict[str, Rebuilder]:
    """Every discovered rebuilder by name."""
    return cast(dict[str, Rebuilder], merge_mappings(PROJECTION_REBUILDERS))


def call(rebuilder: Rebuilder, connection: Connection, config: HubConfig) -> int:
    """Run one rebuilder with the arguments it takes (module docstring)."""
    if len(inspect.signature(rebuilder).parameters) == 1:
        return int(rebuilder(connection))
    return int(rebuilder(connection, config))


KEPT_COUNTS = frozenset(
    {
        "task_count",
        "task_count_closed",
        "task_count_key",
        "task_count_wg",
        "task_count_job",
        "task_count_by",
        "task_count_by_closed",
    }
)
"""The kept counts of the task counters (ADR-108 section 1b, `agent_hub.tasks.kept`)."""
KEPT_COSTS = frozenset(
    {
        "cost_day_delta",
        "cost_day",
        "cost_day_task",
        "cost_day_task_hours",
        "cost_day_session",
        "cost_day_model",
        "cost_day_task_model",
        "cost_day_org",
    }
)
"""The computed costs kept per UTC day (ADR-1010 section 4a, `agent_hub.costs.kept`)."""
NOT_PROJECTED = frozenset(
    {
        "alert_input",
        "alert_state",
        "attention_org_day",
        "attention_org_done",
        "attention_org_done_due",
        "attention_org_due",
        "attention_org_total",
        "audit_count_closed",
        "audit_count_cursor",
        "audit_count_open",
        "audit_piece_window",
        "audit_prefix_count",
        "audit_read_wait",
        "gh_delivery_gap",
        "github_held_total",
        "github_quota_identity",
        "list_total",
        "list_total_due",
        "model_name",
        "operation_count",
        "operation_count_delta",
        "ops_item",
        "org_model_list",
        "org_model_list_alive",
        "pr_link_figure",
        "pr_link_state",
        "pr_link_task_total",
        "pr_part_total",
        "pr_same_part",
        "pr_same_tag",
        "pr_same_total",
        "pr_task_part",
        "release_total",
        "release_total_due",
        "session_figure",
        "session_figure_delta",
        "session_open_count",
        "session_open_delta",
        "subscription_overview",
        "task_figure",
        *KEPT_COUNTS,
        *KEPT_COSTS,
        "report_cursor",
        "report_task",
        "report_topic",
        "report_sprint_series",
        "report_sprint",
        "report_scope_wg",
        "report_worklog",
    }
)
"""Tables the hub changes that no rebuilder reads or writes and that requests write while the hub runs, so the rebuild
neither locks nor digests them: `audit_read_wait`, where a read stores its first audit row while a writer holds the
audit lock and the read log's sweeper sets its chain place (`agent_hub.audit.readwait`). Locking it would make reads
wait for the rebuild again, and the sweeper while it holds the audit lock (ADR-063 section 3, amendment of 2026-12-18).
And `audit_piece_window`, whose rows the same sweeper takes first in every pass (`agent_hub.audit.pieces`): locked, it
would hold up every row the sweeper writes until the rebuild ends. And the numbers of open sessions
`session_open_count` and `session_open_delta`, which only the owner's functions write (the triggers of `hub.session` and
the fold of the job `monitoring.session_counts`, migration
`20261222182519_session_active_order`): the writer may not lock them, and the fold moves rows between them while a
rebuild runs without changing their sums. The same holds for the figures of the sessions `session_figure` and
`session_figure_delta` (the triggers of `hub.session`, `hub.usage_counter`, `hub.charge` and `hub.operation` and the
fold of the job `analysis.session_figures`, migrations `20261226123000_session_figures`,
`20261226190500_session_figure_identity`, `20261227042814_session_figure_waiting` and
`20261227073010_session_figure_locked`).
Neither is `task_figure` a projection to compare: the job `consumption.task_figures` computes the figures of the tasks
again all the time, those of a running session with the hub clock (migration `20261229023000_task_figures`).
Nor is `subscription_overview`: the job `subscriptions.overview` computes the figures of each person's subscriptions
again all the time with the hub clock (migration `20261230190000_subscription_overview`).
Nor is `ops_item`: the jobs `ops.collect`, `ops.sources`, `ops.alerts` and `ops.log_access` store the items of the
operations page again all the time with the hub clock (migration `20261231113500_ops_item`).
Nor are the states of the alert rules `alert_state` and their past values `alert_input`: the job `alerts.evaluate`
measures and judges them every minute with the hub clock (ADR-4754).
Nor are the states and figures of the linked pull requests `pr_link_state`, `pr_link_figure` and `pr_link_task_total`:
the job `contexts.link_states` works them out again all the time, their ages with the hub clock (migration
`20261229143000_pr_link_state`). The rebuilder of the organizations deletes and writes the rows of `hub.wg` again, so
the figures have no foreign key to it: a cascade would delete them here and wait for the job. The job deletes the
figures of a workgroup that is gone.
Nor is `model_name`: the job `models.names` writes it from the configuration (migration `20261229060700_model_name`).
Nor is `org_model_list`: the job `models.lists` computes the model list of each organization and member again all the
time with the hub clock (migration `20270101113202_org_model_list`), and each of its passes writes the mark that it
lives, `org_model_list_alive` (migration `20270102023127_org_model_list_alive`).
Nor are the totals of the device lists `list_total` and their marks `list_total_due`: a rebuild leaves marks through the
triggers as every writer does, and the job `workgroups.list_totals` counts (migration `20261229204500_list_totals`).
Nor are those of the releases `release_total` and their marks `release_total_due`, for the same reason (the job
`release.totals`, migration `20270101203000_release_total`).
Nor are the numbers of the organizations `attention_org_total` and their marks `attention_org_due`, for the same reason
(the job `attention.organizations`, migration `20270102011540_attention_org_total`), nor the starts of a day a person's
browsers named `attention_org_day`, their numbers `attention_org_done` and the marks of these `attention_org_done_due`
(the same job, migration `20270102100020_attention_org_done`).
Nor are the tasks that took part in a pull request `pr_task_part` and their number `pr_part_total`: the triggers of
`pr_involvement` and `pr_link` keep them as their owner (migration `20270102011538_pr_task_part`), and no rebuilder
writes the two. The same holds for the tags devices named as one pull request `pr_same_tag` and the tasks and the number
of that pull request `pr_same_part` and `pr_same_total` (migration `20270102100010_pr_same_part`).
The same holds for the counts of the audit `audit_count_open`, `audit_count_closed` and `audit_prefix_count` and their
cursor `audit_count_cursor` (the job `audit.counts`, migrations `20261226113000_audit_counts` and
`20261227073011_audit_count_closed`), derived from the append-only `hub.audit` by the owner's functions.
The same holds for the numbers of the operations `operation_count` and `operation_count_delta` (the triggers of
`hub.operation` and the fold of the job `analysis.operation_counts`, migration
`20261226160742_operation_counts`), and for the held requests and the newest hour of the GitHub identities
`github_held_total` and `github_quota_identity` (the trigger of `hub.github_budget_hour`, migration
`20261227150750_github_quota_shares`), which no rebuilder reads or writes.
And the gaps of GitHub's list of deliveries `gh_delivery_gap`, which only the
job `deliveryledger.compare` writes (`agent_hub.deliveryledger`, migration `20261222182000_github_delivery_ledger`):
the writer may insert a gap and set its `closed_at` and `closed_by` once, a column grant that is no right to lock the
table, and no rebuilder reads or writes it, so a gap the job appends or closes while a rebuild runs changes nothing the
rebuild reads, writes or compares. And the kept counts of the task counters `KEPT_COUNTS`, which only the job
`tasks.counts` writes (ADR-108 section 1b, part 2 of #2239): no rebuilder reads or writes them, and a lock of them
would stop the job's steps for the time of a rebuild, and with them the kept counts of every workgroup whose marked
tasks pass `READ_PENDING_MAX` meanwhile, whose requests would then read every task, or answer `counting` above
`PRESENT_MAX` tasks. And the kept sums of the computed costs `KEPT_COSTS`, which only the triggers of `hub.cost_hour`
and the job `costs.days` write (ADR-1010 section 4a): no rebuilder reads or writes them, the job compares and repairs
them itself, and a lock of `cost_day_delta` would hold up every usage item. And the projections of the reports
(`agent_hub.reports.projection`, ADR-906 section 7), which the job `reports.project` writes while the hub runs and
`agent-hub reports-reset` rebuilds in the job's own short steps: computing them inside this transaction took 145 s per
2,000,000 audit rows, so every writer would wait that long for the locks of this command."""


def mutable_tables(connection: Connection) -> list[str]:
    """The tables of the schema the hub can change, sorted: not append-only (by its rule or `EXCLUDED_APPEND_ONLY`), not
    `NOT_PROJECTED` and not `schema_version` (migrations)."""
    return sorted(
        name
        for name in schema_tables(connection)
        if name != "schema_version"
        and name not in EXCLUDED_APPEND_ONLY
        and name not in NOT_PROJECTED
        and not (name in RULE_BY_TABLE and RULE_BY_TABLE[name].append_only)
    )


def digest(connection: Connection, name: str) -> str:
    """The digest of one table's content, independent of the physical row order: the SHA-256 of the sorted MD5 of
    every row's text. The database sends one MD5 per row through a server-side cursor in blocks of `DIGEST_ROWS`, so
    neither the hub nor the database ever holds a table as one value (HOT-36: a table larger than 1 GB cannot be one
    text value, and the reader's memory does not grow with the table)."""
    found = hashlib.sha256()
    with connection.cursor(name=f"digest_{name}") as cursor:
        cursor.execute(f'SELECT h FROM (SELECT md5(t::text) AS h FROM hub.{name} t) d ORDER BY h COLLATE "C"')
        while block := cursor.fetchmany(DIGEST_ROWS):
            for (row_md5,) in block:
                found.update(str(row_md5).encode("ascii") + b"\n")
    return found.hexdigest()


def digests(connection: Connection, tables: list[str]) -> dict[str, str]:
    """A digest of the content of each table (`digest`); runs inside the caller's transaction."""
    return {name: digest(connection, name) for name in tables}


def run_all(connection: Connection, config: HubConfig) -> dict[str, int]:
    """Run every rebuilder in name order inside the caller's transaction; the counts."""
    return {name: call(rebuilder, connection, config) for name, rebuilder in sorted(rebuilders().items())}


def compare(connection: Connection, config: HubConfig, tables: list[str]) -> RebuildResult:
    """Digest, rebuild, digest again inside the caller's transaction."""
    before = digests(connection, tables)
    rebuilt = run_all(connection, config)
    after = digests(connection, tables)
    return RebuildResult(rebuilt, tuple(name for name in tables if before[name] != after[name]))


def rebuild(connection: Connection, config: HubConfig, *, check: bool) -> RebuildResult:
    """Lock, rebuild and compare in one transaction; rolled back with `check` (module docstring)."""
    with connection.transaction() as transaction:
        connection.execute("SELECT pg_catalog.set_config('lock_timeout', %s, true)", (f"{LOCK_TIMEOUT_MS}ms",))
        tables = mutable_tables(connection)
        connection.execute("LOCK TABLE " + ", ".join(f"hub.{name}" for name in tables) + " IN EXCLUSIVE MODE")
        result = compare(connection, config, tables)
        if check:
            raise psycopg.Rollback(transaction)
    return result
