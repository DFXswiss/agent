"""The hub's textfile for node_exporter: `agent_hub.prom` (HOT-37, ADR-111 section 4; 08-monitoring.md section 3).

The same way as the runner's `agent_runner.prom` (`agent_runner.metrics.textfile`): the job `storage.textfile` writes
the file every minute into `AGENT_HUB_TEXTFILE_DIR` (nothing when it is not set), the node_exporter of the hub host
reads it with its textfile collector and the host's Alloy pushes it with `server="<host>"`. No new port, no exporter
process. The file is written atomically (a temporary file `.agent_hub.prom.*` in the same directory, which the
collector ignores, the complete body in one write, mode 0644, `rename`).

| Metric | Type | Labels |
|---|---|---|
| `agent_hub_textfile_timestamp_seconds` | gauge | - |
| `agent_hub_database_bytes` | gauge | - |
| `agent_hub_table_bytes` | gauge | `table` (a table of the schema `hub`) |
| `agent_hub_active_tasks` | gauge | - (tasks that are not closed) |
| `agent_hub_database_bytes_per_active_task` | gauge | - (the database over the active tasks, at least one) |
| `agent_hub_data_volume_size_bytes` | gauge | - (only with `AGENT_HUB_DATA_VOLUME_DIR`) |
| `agent_hub_data_volume_free_bytes` | gauge | - (what an unprivileged writer may still use) |
| `agent_hub_data_volume_used_ratio` | gauge | - (1 - free / size, 0 to 1) |
| `agent_hub_blob_store_volume_size_bytes`, `_free_bytes` | gauge | - (the file system of `AGENT_HUB_BLOB_STORE_DIR`) |
| `agent_hub_blob_store_read_failures_total` | counter | `kind` (reads whose bytes were missing or damaged, ADR-5846) |
| `agent_hub_blob_store_orphans_set_aside_total`, `_orphans_removed_total` | counter | `kind` (files without a row) |
| `agent_hub_blob_store_orphan_bytes_removed_total`, `_temporary_removed_total` | counter | `kind` |
| `agent_hub_blob_store_recalled_total` | counter | `kind` (values set aside that were taken back for their row) |
| `agent_hub_blob_store_missing`, `_wrong_size` | gauge | `kind` (rows without their bytes, last round of the check) |
| `agent_hub_blob_store_rows_in_store`, `_bytes_in_store` | gauge | `kind` (from the rows, last round of the check) |
| `agent_hub_blob_store_rows_in_column`, `_bytes_in_column` | gauge | `kind` (bytes still in the database) |
| `agent_hub_blob_store_files`, `_file_bytes`, `_orphan_files` | gauge | `kind` (last round of the sweep) |
| `agent_hub_github_deliveries_total` | counter | `event` (GitHub webhook deliveries stored, ADR-798 A1) |
| `agent_hub_github_deliveries_refused_total` | counter | `reason` (`intake.REFUSALS`, ADR-798 A1) |
| `agent_hub_github_delivery_lag_seconds_max`, `_sum`, `_count` | gauge | - (payload time to receipt, last hour) |
| `agent_hub_github_handoff_failures_total` | counter | `event` (failed hand-offs to the pull reader, ADR-1137) |
| `agent_hub_github_handoff_skipped_total` | counter | `reason` (`app_hook`: left out on purpose, ADR-2032 S2) |
| `agent_hub_device_start_failures` | gauge | `device` (failed starts there in the window, `scheduler.health`) |
| `agent_hub_device_prompts_waiting` | gauge | `device` (prompts over 10 s late, waiting or delivered, worst of 4 min) |
| `agent_hub_device_prompt_wait_seconds` | gauge | `device` (how long the oldest of them waited) |
| `agent_hub_device_operations_waiting` | gauge | `device` (accepted over 2 min ago, no start reported) |
| `agent_hub_device_operation_wait_seconds` | gauge | `device` (how long the oldest of them waits) |
| `agent_hub_github_budget_limit`, `_remaining` | gauge | `identity`, `resource` (the view of ADR-1051) |
| `agent_hub_github_budget_reset_timestamp_seconds` | gauge | `identity`, `resource` |
| `agent_hub_github_budget_floor` | gauge | `identity`, `resource`, `lane` (`read`, `background`: it waits below) |
| `agent_hub_github_budget_rate` | gauge | `identity`, `resource`, `lane` (counted requests per hour) |
| `agent_hub_github_budget_held` | gauge | `identity`, `resource`, `lane` (holds of the last 15 minutes) |
| `agent_hub_github_budget_held_longest_seconds` | gauge | `identity`, `resource`, `lane` |
| `agent_hub_github_quota_waits_total` | counter | `identity`, `resource`, `lane` (every GitHub quota wait, ADR-1914) |
| `agent_hub_github_app_events_missing` | gauge | `app` (webhook events the App does not send, ADR-1051) |
| `agent_hub_github_hook_silent_seconds` | gauge | `owner` (an active hook's silence while it has open pulls) |
| `agent_hub_pulls_read_seconds` | histogram | `route` (a read of the core pull requests, ADR-1137 section 7) |
| `agent_hub_pulls_read_failures_total` | counter | `code` (a failed read of the hub's pull reader, ADR-1316 P5) |
| `agent_hub_pull_facts_waiting` | gauge | - (open heads whose facts of auto-merge are older than their change) |
| `agent_hub_pull_facts_wait_seconds` | gauge | - (how long the oldest of them waits, `agent_hub.pulls.metrics.Facts`) |
| `agent_hub_pull_facts_lag_seconds` | histogram | - (from a change of an open head to its kept facts) |
| `agent_hub_pull_facts_late_total` | counter | - (facts kept more than 120 s after the change) |
| `agent_hub_pull_facts_failing` | gauge | - (open heads whose last build failed, nothing changed since) |
| `agent_hub_request_duration_seconds` | histogram | `method`, `route` (template), `kind` (`agent_hub.http.timing`) |
| `agent_hub_requests_over_budget_total` | counter | `method`, `route`, `kind` (requests over their maximum) |
| `agent_hub_request_duration_seconds_max` | gauge | `method`, `route`, `kind` (longest since the copy before) |
| `agent_hub_request_limit_seconds` | gauge | `method`, `route`, `kind` (the maximum of the endpoint) |
| `agent_hub_statements_total`, `agent_hub_statement_seconds_total` | counter | `owner` (`Owner.name`), `statement` |
| `agent_hub_statements_over_budget_total` | counter | `owner`, `statement` (statements over their maximum) |
| `agent_hub_statement_duration_seconds_max` | gauge | `owner`, `statement` (longest since the copy before) |
| `agent_hub_statement_limit_seconds` | gauge | `owner`, `statement` (the maximum they are judged by) |
| `agent_hub_statement_info` | gauge | `statement`, `sql` (the first 80 characters of the shape) |
| `agent_hub_timing_failures_total` | counter | - (failures of the measurement; the work went on) |
| `agent_hub_urgency_holds` | gauge | `urgency` (`low`, `normal`, `high`: open holds of live sessions, ADR-1148) |
| `agent_hub_urgency_holds_total` | counter | `urgency` (every hold so far; the rows are never deleted) |
| `agent_hub_github_requests_total` | counter | exit, identity, caller, resource, endpoint, outcome, status |
| `agent_hub_github_request_count_failures_total` | counter | - (requests the counter above could not count) |
| `agent_hub_github_etag_answers`, `agent_hub_github_etag_bytes` | gauge | `client` (kept by its ETag cache now) |
| `agent_hub_github_etag_dropped_total` | counter | `client`, `reason` (`agent_hub.pulls.etag_figures`) |
| `agent_hub_github_etag_misses_total` | counter | `client`, `reason` (requests without an ETag after a drop) |
| `agent_hub_github_delivery_bytes_total` | counter | `event` (bytes of the stored deliveries' bodies) |
| `agent_hub_github_hook_unhealthy` | gauge | `hook`, `reason` (1 while a compared webhook is not healthy for it) |
| `agent_hub_github_hook_compared_age_seconds` | gauge | `hook` (since its list of deliveries was compared) |
| `agent_hub_github_hook_open_gaps` | gauge | `hook`, `reason` (`failed`, `signature`) |
| `agent_hub_github_delivery_gaps_total` | counter | `hook`, `reason` (listed deliveries the hub did not hold) |
| `agent_hub_github_delivery_gaps_closed_total` | counter | `hook`, `closed_by` (`stored`, `settled`, `expired`, ...) |
| `agent_hub_github_delivery_lists_total` | counter | `hook`, `outcome` (`ok` or a failure code) |
| `agent_hub_github_delivery_gaps_beyond_margin_total` | counter | `hook`, `reason` (gaps found below a walk's floor) |
| `agent_hub_github_redeliveries_total` | counter | `hook`, `outcome` (redeliveries asked, by GitHub's answer, S1c) |
| `agent_hub_github_delivery_contents_total` | counter | `hook`, `outcome` (reads of a lost delivery's content) |
| `agent_hub_github_redelivery_seconds_sum`, `_count` | counter | `hook` (listing to stored redelivery, S1c) |
| `agent_hub_github_redelivery_seconds_max` | gauge | `hook` (the longest of them) |
| `agent_hub_starts` | gauge | `window` (`1h`, `24h`: starts of the hub process, this one included) |
| `agent_hub_unclean_starts` | gauge | `window` (`24h`: starts whose process before ended without its orderly stop) |
| `agent_hub_memory_events_total` | counter | `event` (`max`, `oom`, `oom_kill` of the container's `memory.events`) |
| `agent_hub_github_mirror_*` | gauge, counter | the mirror of ADR-2032 S3 (`agent_hub.ghmirror.figures`) |
| `agent_hub_git_mirror_signals_total` | counter | `outcome` (`sent`, `failed`; `agent_hub.gitmirror.signal`) |
| `agent_hub_github_reconciled_age_seconds` | gauge | `repository` (`agent_hub.mirror.figures`, ADR-4716) |
| `agent_hub_github_budget_report_age_seconds` | gauge | - (the oldest executor report no fold took) |
| `agent_hub_mirror_duty` | gauge | `holder` (`hub`, `mirror`: who runs the jobs of the webhook mirror) |
| `agent_hub_outbox_push_parts` | histogram | - (parts a push of the device outbox stored, `agent_hub.outbox.parts`) |
| `agent_hub_outbox_pushes_limited_total` | counter | - (those that ended at the limit of parts with items left) |
| `agent_hub_start_undecided_seconds` | gauge | `kind` (`order`, `placement`: longest start without a decision, 4 min) |
| `agent_hub_start_measured_age_seconds` | gauge | - (the age of the newest measurement behind it) |
| `agent_hub_access_pending_due` | gauge | - (access decisions a drain would take now) |
| `agent_hub_access_pending_oldest_seconds` | gauge | - (time since the newest request of the oldest of them) |
| `agent_hub_access_pending_still_seconds` | gauge | - (how long decisions were due while none was closed) |
| `agent_hub_wait_seconds` | gauge | `kind` (`queue`, `lock`: longest wait the watch kept in 2 min, `db.lockwatch`) |
| `agent_hub_coordinator_standstill` | gauge | `cause` (led pull requests that stand still, `coordinator.standstill`) |
| `agent_hub_coordinator_pass_seconds` | histogram | `job` (the time of a pass, `agent_hub.coordinator.passes`) |
| `agent_hub_coordinator_pass_tasks_total`, `_pulls_total` | counter | `job` (what these passes decided and read) |

`agent_hub_github_requests_total`, `agent_hub_github_request_count_failures_total` and
`agent_hub_github_delivery_bytes_total` are kept in the hub process (`agent_hub.github_calls`,
`agent_hub.webhooks.sizes`, ADR-2032 package S0): cumulative since its start, no statement; the bytes per delivery
are `agent_hub_github_delivery_bytes_total` over `agent_hub_github_deliveries_total`, which counts the stored
deliveries per event already. The alert rule `agent-hub-github-deliveries-fill-disk` fires while the free bytes of the
data volume would last fewer than 30 days at the stored deliveries' bytes per day of the last six hours (W4 of
ADR-1937).

The eleven lines of the ledger of GitHub's deliveries (ADR-2032 packages S1a and S1c,
`agent_hub.deliveryledger.ledger.lines`):
the first three from the hooks' rows (`hub.gh_hook_health`, one statement of at most 50 rows), the counters kept in the
hub process like those of S0. The first three show the hooks the job compares now (`hooks` of `write`), and a hook of
those or an expected one without a row (`expected`: an App the hub is configured for while the switch is on, whose
provider is refused or unverified or whose installation's setting is incomplete; or a hook not yet compared once) as
`not_compared`; the counters hold every value of their label for each hook compared now from zero on, so an alert sees
the first increase; with the switch `github_delivery_ledger` off, or for the row of a source the hub is no longer
configured for, the hook lines hold only their `HELP` and `TYPE` lines. The alert rule
`agent-hub-github-hook-unhealthy` fires while a hook is not healthy for one reason for 5 minutes and names the reason;
`agent-hub-github-deliveries-lost` fires when a listed delivery is older than GitHub's three days without having
arrived (`expired`) or an import was asked for instead (`import`) within the last hour;
`agent-hub-github-redelivery-refused` fires when GitHub refused a redelivery of the hub (`refused`, `unauthorized`,
`forbidden`, `rate_limited`, `server_error`) within the last hour, `agent-hub-github-redelivery-failing` when one got
no answer of GitHub (`no_answer`, `unrecorded`, `not_sent`, `error`).

The counters kept in the process show what this process did: a job the mirror process runs (`agent_hub.mirror.server`,
ADR-4716) counts in that process, which writes them into `agent_hub_mirror.prom` beside this file, each with the label
`process="mirror"`. The rules sum or name the series of both. The ages of its work come from the database and stand
here: `agent-hub-mirror-projector-late` fires while the projector's lag is above 30 seconds outside a rebuild,
`agent-hub-mirror-reconciliation-late` while a repository's newest reconciliation is older than 120 seconds,
`agent-hub-github-reports-unfolded` while a report has waited more than a minute for its fold, and
`agent-hub-mirror-process-gone` while the hub runs the jobs although a mirror process ran them within the last day.

The three lines of the hub's own starts come from the memory of the process (`agent_hub.health.restarts.STATE`, no
statement): none before the start is recorded, and no line of `memory.events` where the file is not read. The alert
rule `agent-hub-restarts-unclean` fires while more than one start of the last 24 hours followed a process that ended
without its orderly stop (a kill for memory among them).

The alert rule `agent-hub-pulls-read-slow` fires while the p95 of a route of the core pull requests stays above the
default maximum for 10 minutes (ADR-1137 section 7; the histogram of `agent_hub.pulls.metrics`, cumulative in the hub
process). The alert rule `agent-hub-pulls-read-failing` fires while the pull reader fails more than 5 times within 15
minutes, for 15 minutes (ADR-1316 P5; the counter `agent_hub.pulls.metrics.READ_FAILURES`, cumulative in the hub
process). The alert rule `agent-hub-pull-facts-late` fires as soon as an open head waits longer than 120 seconds for its
facts of auto-merge (`agent_hub_pull_facts_wait_seconds`, `agent_hub.automerge.hubfacts.LATE_S`, the follow-up of
#2576).
The alert rule `agent-hub-coordinator-standstill` fires once the count of the pull requests the hub leads that wait
without a named reason, whose review or light checks start late, or whose decision failed three times in a row, stays
above 0 for 5 minutes (one statement on the kept states, `coordinator.standstill`).

The alert rules `agent-hub-request-over-budget` and `agent-hub-statement-over-budget` fire per route, and per statement
shape and owner of a request, while the longest of the last 15 minutes is above its maximum, which the hub writes beside
it (ADR-1191 section 7; the durations and `..._limit_seconds` of `agent_hub.http.timing`); the dashboard
`agent-platform-hub` shows all of them.

The two lines of the urgency rule (ADR-1148 section 8 point 3) are written only while its switch `urgency_quota_pause`
is on (`urgency_holds`; switched off the rule is not asked). No alert: a hold is the intended behaviour.

The alert rule `agent-hub-github-budget-low` fires while less than 30 % of a GitHub budget is left more than 15
minutes before its reset (ADR-1051 section 5); a hold is alarmed by the counter rules of ADR-1914 below, which replace
the former gauge rule `agent-hub-github-budget-person-held`; `agent-hub-github-app-events-missing`
(critical) while a GitHub App does not send an event the hub routes, `agent-hub-github-hook-silent` while an owner's
active hook has been silent for 30 minutes and the owner has open pull requests; `agent-hub-github-handoff-failed`
while the hand-off of a stored delivery to the pull reader failed within 15 minutes (`agent_hub.pulls.handoff`; the
log line `pulls.handoff event= seq= failed` names the delivery). Every handed-off event has its line from the start, so
the first failure is an increase of the counter.

The alert rule `agent-hub-github-quota-wait` (critical) fires on any increase of `agent_hub_github_quota_waits_total`
of the lanes `write`, `read` or `operation` within 15 minutes, and `agent-hub-github-quota-wait-background` (warning)
on any increase of the lane `background`: by the owner's rule of 2026-12-21 every wait for a GitHub quota is a defect
(ADR-1914, `agent_hub.github_budgets.defects`), the executors' and the hub's own clients' alike (`hub_meter`). The file
always carries the counter, with a zero line for every lane of each budget of the view, of each identity the hub's
meter measured and for `operation`, so the first wait is an increase.

The alert rule `agent-hub-device-start-failing` fires while a device has `health.FAILING_THRESHOLD` (3) or more start
failures in the window: it takes no new work then while another device can (rule E-78 point 6), and the operator looks
at it.

The alert rule `agent-hub-device-prompts-late` fires after a prompt waited longer than 10 seconds for its delivery on a
device: the runner there is delayed, whatever the load of the machine. The two lines come from the memory of the
process (`agent_hub.scheduler.delivery.STATE`, no statement) and name the worst of the last 4 minutes, so a delay
between two writes of this file still reaches the rule, which needs two minutes.

The alert rule `agent-hub-start-undecided` (critical) fires when the start of a session was without a decision of the
hub for more than 10 seconds (`agent_hub.sessions.start_figures.STATE`, measured by the job `sessions.first_start` and
where a late start is decided, the worst of the last 4 minutes, no statement here); `agent-hub-start-unmeasured` once
that job has not measured for more than 2 minutes; `agent-hub-access-queue-still` while access decisions have been due
for more than 3 minutes and none was closed (`agent_hub.models.pending_figures`, one statement over the open rows).

The alert rule `agent-hub-device-operations-waiting` fires while a device has operations the hub accepted more than two
minutes ago whose start it has not reported, for five minutes (`agent_hub.operations.waiting`): its outbox fell behind,
or it does not run them. The rows of the device lists show the same count and age (`operations_waiting`).

The alert rule `agent-hub-database-per-task` (`deploy/monitoring/alerting/agent-platform.yaml`) fires while
`agent_hub_database_bytes_per_active_task` stays above 50 MiB for 30 minutes: what a task really needs - its
conversation, one small checkpoint, its audit rows - is far below that, so the growth of a table without a working
bound shows up here first.

**The data volume** (ADR-111 addendum 2026-12-07: on that day the database's disk ran full and PostgreSQL stopped).
`AGENT_HUB_DATA_VOLUME_DIR` names a directory on the file system that holds the database (a read-only mount of it in
the hub's container is enough); `statvfs` of it gives size and free space. The rules `agent-hub-data-volume-warning`
(used ratio above 0.8 for 10 minutes) and `agent-hub-data-volume-critical` (above 0.9 for 5 minutes) fire before
it is full. A directory that cannot be measured (gone, unmounted) leaves the three lines out, so the textfile of the
other metrics still arrives; the absent series is no alert of its own.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

from agent_hub.ghmirror import figures
from agent_hub.github_budgets import defects, hub_meter, view
from agent_hub.github_budgets import store as budget_store
from agent_hub.health import restarts
from agent_hub.http import timing
from agent_hub.pulls import metrics as pull_metrics
from agent_hub.pulls.handoff import HANDLERS
from agent_hub.scheduler import delivery, health
from agent_hub.storage import blobs
from agent_hub.storage.sizes import Sizes, measure
from agent_hub.webhooks.store import SKIP_REASONS, Measure
from agent_hub.webhooks.store import measure as webhook_measure

FILE_NAME = "agent_hub.prom"
FILE_MODE = 0o644


def active_tasks(connection: psycopg.Connection[Any]) -> int:
    """The tasks that are not closed."""
    row = connection.execute("SELECT count(*) FROM hub.task WHERE state <> 'closed'").fetchone()
    assert row is not None  # one row always
    return int(row[0])


@dataclass(frozen=True)
class Volume:
    """Size and free bytes of the data volume (module docstring)."""

    size: int
    free: int

    @property
    def used_ratio(self) -> float:
        """1 - free / size, 0 to 1 (an empty file system of size 0 counts as full)."""
        if self.size <= 0:
            return 1.0
        return round(min(1.0, max(0.0, 1 - self.free / self.size)), 6)


def volume(directory: Path | None) -> Volume | None:
    """The data volume of `directory` (`os.statvfs`), None without a directory or when it cannot be measured."""
    if directory is None:
        return None
    try:
        found = os.statvfs(directory)
    except OSError:
        return None
    return Volume(size=found.f_blocks * found.f_frsize, free=found.f_bavail * found.f_frsize)


def _volume_lines(found: Volume | None) -> list[str]:
    if found is None:
        return []
    return [
        "# HELP agent_hub_data_volume_size_bytes Size of the file system that holds the hub database.",
        "# TYPE agent_hub_data_volume_size_bytes gauge",
        f"agent_hub_data_volume_size_bytes {found.size}",
        "# HELP agent_hub_data_volume_free_bytes Free bytes of that file system for an unprivileged writer.",
        "# TYPE agent_hub_data_volume_free_bytes gauge",
        f"agent_hub_data_volume_free_bytes {found.free}",
        "# HELP agent_hub_data_volume_used_ratio Used share of that file system (1 - free / size).",
        "# TYPE agent_hub_data_volume_used_ratio gauge",
        f"agent_hub_data_volume_used_ratio {found.used_ratio}",
    ]


def _webhooks(found: Measure | None) -> list[str]:
    """The lines of GitHub's webhook deliveries (ADR-798 A1.6); none before the first measure."""
    if found is None:
        return []
    return [
        "# HELP agent_hub_github_deliveries_total GitHub webhook deliveries the hub verified and stored, by event.",
        "# TYPE agent_hub_github_deliveries_total counter",
        *(f'agent_hub_github_deliveries_total{{event="{event}"}} {count}' for event, count in found.received),
        "# HELP agent_hub_github_deliveries_refused_total GitHub webhook deliveries the hub refused, by reason.",
        "# TYPE agent_hub_github_deliveries_refused_total counter",
        *(f'agent_hub_github_deliveries_refused_total{{reason="{reason}"}} {count}' for reason, count in found.refused),
        "# HELP agent_hub_github_delivery_lag_seconds_max Largest lag (payload time to receipt) of the last hour.",
        "# TYPE agent_hub_github_delivery_lag_seconds_max gauge",
        f"agent_hub_github_delivery_lag_seconds_max {round(found.lag_max, 3)}",
        "# HELP agent_hub_github_delivery_lag_seconds_sum Sum of the lags of the deliveries of the last hour.",
        "# TYPE agent_hub_github_delivery_lag_seconds_sum gauge",
        f"agent_hub_github_delivery_lag_seconds_sum {round(found.lag_sum, 3)}",
        "# HELP agent_hub_github_delivery_lag_seconds_count Deliveries of the last hour that name their time.",
        "# TYPE agent_hub_github_delivery_lag_seconds_count gauge",
        f"agent_hub_github_delivery_lag_seconds_count {found.lag_count}",
        "# HELP agent_hub_github_handoff_failures_total Stored GitHub webhook deliveries whose hand-off to the pull"
        " reader failed, by event.",
        "# TYPE agent_hub_github_handoff_failures_total counter",
        *(f'agent_hub_github_handoff_failures_total{{event="{event}"}} {count}' for event, count in _failed(found)),
        "# HELP agent_hub_github_handoff_skipped_total Relayed GitHub webhook deliveries the relay did not hand to the"
        " pull reader on purpose, by reason.",
        "# TYPE agent_hub_github_handoff_skipped_total counter",
        *(f'agent_hub_github_handoff_skipped_total{{reason="{reason}"}} {count}' for reason, count in _skipped(found)),
    ]


def _skipped(found: Measure) -> list[tuple[str, int]]:
    """The skipped hand-offs by reason: a line for every reason of `store.SKIP_REASONS` (0 without one), so the series
    exists before the first skip; the set is closed, so the counter stays bounded."""
    counted = dict(found.handoff_skipped)
    return [(reason, counted.get(reason, 0)) for reason in SKIP_REASONS]


def _failed(found: Measure) -> list[tuple[str, int]]:
    """The failed hand-offs by event: a line for every event the hand-off takes (0 without a failure), so the first
    failure raises a counter that exists, and one for any other event counted."""
    counted = dict(found.handoff_failed)
    return sorted({**dict.fromkeys(HANDLERS, 0), **counted}.items())


def _start_failures(found: Mapping[str, int]) -> list[str]:
    """The start failures per device in the window of `agent_hub.scheduler.health` (rule E-78 point 6); a device
    without one has no line, so the series of a repaired device ends."""
    return [
        "# HELP agent_hub_device_start_failures Starts that failed on a device in the window (sessions, work VMs).",
        "# TYPE agent_hub_device_start_failures gauge",
        *(f'agent_hub_device_start_failures{{device="{device}"}} {count}' for device, count in sorted(found.items())),
    ]


def _budgets(found: Sequence[view.View]) -> list[str]:
    """The lines of the GitHub budgets across the central executors (ADR-1051 section 5); none without a view."""
    if not found:
        return []
    lines: list[str] = []

    def gauge(name: str, text: str, rows: Sequence[tuple[view.View, str | None, object]]) -> None:
        metric = f"agent_hub_github_budget_{name}"
        lines.extend([f"# HELP {metric} {text}", f"# TYPE {metric} gauge"])
        for item, lane, value in rows:
            named = f'identity="{item.identity}",resource="{item.resource}"'
            if lane is not None:
                named += f',lane="{lane}"'
            lines.append(f"{metric}{{{named}}} {value}")

    gauge("limit", "The limit of a GitHub budget as GitHub names it.", [(i, None, i.limit) for i in found])
    gauge(
        "remaining",
        "The remaining of a GitHub budget the executors report: of their word with the most used in the window.",
        [(i, None, i.remaining) for i in found],
    )
    gauge(
        "reset_timestamp_seconds",
        "Unix time the window of a GitHub budget ends.",
        [(i, None, int(i.reset)) for i in found],
    )
    floors = [(i, lane, i.floors[lane]) for i in found for lane in ("read", "background")]
    gauge("floor", "The remaining below which the lane waits.", floors)
    lanes = [(i, lane) for i in found for lane in view.LANES]
    gauge(
        "rate",
        "Counted requests of the lane per hour.",
        [(i, lane, round(i.rates.get(lane, 0.0))) for i, lane in lanes],
    )
    gauge(
        "held",
        "Requests of the lane held for the quota in the last 15 minutes.",
        [(i, lane, i.held.get(lane, 0)) for i, lane in lanes],
    )
    gauge(
        "held_longest_seconds",
        "The longest hold of the lane in the last 15 minutes.",
        [(i, lane, round(i.longest.get(lane, 0.0), 3)) for i, lane in lanes],
    )
    return lines


def _quota_waits(found: Sequence[tuple[str, str, str, int]]) -> list[str]:
    """The counter of every wait for a GitHub quota (ADR-1914, `agent_hub.github_budgets.defects.totals`): always
    written, with a zero line for each lane of every budget, so the first wait is an increase."""
    return [
        "# HELP agent_hub_github_quota_waits_total Waits for a GitHub quota so far, each a defect (ADR-1914).",
        "# TYPE agent_hub_github_quota_waits_total counter",
        *(
            f'agent_hub_github_quota_waits_total{{identity="{identity}",resource="{resource}",lane="{lane}"}} {waits}'
            for identity, resource, lane, waits in found
        ),
    ]


def _webhook_alarms(apps: Sequence[tuple[str, list[str]]], owners: Sequence[tuple[str, int, int]]) -> list[str]:
    """The lines of the webhook alarms (ADR-1051 section 5): per App the wanted events it does not send, per owner with
    an active hook and open pull requests the seconds since its hooks' last delivery; none without either."""
    lines: list[str] = []
    if apps:
        lines += [
            "# HELP agent_hub_github_app_events_missing Webhook events a GitHub App does not send that the hub routes.",
            "# TYPE agent_hub_github_app_events_missing gauge",
            *(f'agent_hub_github_app_events_missing{{app="{slug}"}} {len(missing)}' for slug, missing in apps),
        ]
    if owners:
        lines += [
            "# HELP agent_hub_github_hook_silent_seconds Seconds since the last delivery of an owner's active hooks.",
            "# TYPE agent_hub_github_hook_silent_seconds gauge",
            *(f'agent_hub_github_hook_silent_seconds{{owner="{owner}"}} {seconds}' for owner, _n, seconds in owners),
        ]
    return lines


@dataclass(frozen=True)
class Holds:
    """The holds of the urgency rule per urgency (ADR-1148 section 8 point 3, `agent_hub.urgency.store`): the open
    holds of live sessions (`open`) and every hold so far (`total`)."""

    open: Mapping[str, int]
    total: Mapping[str, int]


def urgency_holds(connection: psycopg.Connection[Any]) -> Holds | None:
    """The holds of the urgency rule while its switch `urgency_quota_pause` is on, None while it is off (then no query
    of the rule runs and the file names no line of it)."""
    from agent_hub.urgency import rule, store  # noqa: PLC0415 - the urgency area reaches the storage area's readers

    if not rule.enabled():
        return None
    return Holds(store.open_counts(connection), store.totals(connection))


def _holds(found: Holds | None) -> list[str]:
    """The lines of the urgency rule (module docstring); none while its switch is off."""
    if found is None:
        return []
    return [
        "# HELP agent_hub_urgency_holds Open holds of live main sessions by the urgency rule, by the task's urgency.",
        "# TYPE agent_hub_urgency_holds gauge",
        *(f'agent_hub_urgency_holds{{urgency="{urgency}"}} {count}' for urgency, count in found.open.items()),
        "# HELP agent_hub_urgency_holds_total Holds by the urgency rule so far, by the task's urgency.",
        "# TYPE agent_hub_urgency_holds_total counter",
        *(f'agent_hub_urgency_holds_total{{urgency="{urgency}"}} {count}' for urgency, count in found.total.items()),
    ]


def store_lines(directory: Path | None) -> list[str]:
    """The lines of the hub's store of large bytes (ADR-5846): the size and free bytes of its file system and what the
    sweep and the check found per kind (`blobs.FIGURES`); none in a process without a store."""
    if directory is None:
        return []
    found, lines = volume(directory), blobs.FIGURES.lines()
    if found is None:
        return lines
    return [
        "# HELP agent_hub_blob_store_volume_size_bytes Size of the file system that holds the hub's blob store.",
        "# TYPE agent_hub_blob_store_volume_size_bytes gauge",
        f"agent_hub_blob_store_volume_size_bytes {found.size}",
        "# HELP agent_hub_blob_store_volume_free_bytes Free bytes of that file system for an unprivileged writer.",
        "# TYPE agent_hub_blob_store_volume_free_bytes gauge",
        f"agent_hub_blob_store_volume_free_bytes {found.free}",
        *lines,
    ]


def render(
    sizes: Sizes,
    active: int,
    wall: float,
    webhooks: Measure | None = None,
    *,
    data: Volume | None = None,
    start_failures: Mapping[str, int] | None = None,
    prompt_waits: Mapping[str, delivery.Waits] | None = None,
    operations_waiting: Sequence[str] = (),
    budgets: Sequence[view.View] = (),
    quota_waits: Sequence[tuple[str, str, str, int]] = (),
    apps: Sequence[tuple[str, list[str]]] = (),
    owners: Sequence[tuple[str, int, int]] = (),
    pulls_reads: Sequence[str] = (),
    timings: timing.Snapshot | None = None,
    holds: Holds | None = None,
    github_counts: Sequence[str] = (),
    starts: Sequence[str] = (),
    mirror: Sequence[str] = (),
    pushes: Sequence[str] = (),
    standstill: Sequence[str] = (),
    passes: Sequence[str] = (),
    decisions: Sequence[str] = (),
    lanes: Sequence[str] = (),
    store: Sequence[str] = (),
) -> str:
    """The body of `agent_hub.prom` for the measured sizes, active tasks, webhook deliveries, data volume, start
    failures per device, GitHub budgets, the reads of the core pull requests, the durations of requests and
    statements, the holds of the urgency rule, the in-process GitHub counters of ADR-2032 S0 (`github_counts`) and the
    hub's own starts and memory events (`starts`, `agent_hub.health.restarts`), the figures of the mirror of
    ADR-2032 S3 (`mirror`, `agent_hub.ghmirror.figures`), the parts of the outbox pushes (`pushes`,
    `agent_hub.outbox.parts`), the led pull requests that stand still (`standstill`,
    `agent_hub.coordinator.standstill`), the passes of the coordinator (`passes`, `agent_hub.coordinator.passes`), the
    ages of the lane jobs' work (`lanes`, `agent_hub.mirror.figures`), the hub's store of large bytes (`store`,
    `store_lines`) and the late decisions of starts and accesses (`decisions`) at Unix time `wall`."""
    lines = [
        "# HELP agent_hub_textfile_timestamp_seconds Unix time this file was written.",
        "# TYPE agent_hub_textfile_timestamp_seconds gauge",
        f"agent_hub_textfile_timestamp_seconds {round(wall, 3)}",
        "# HELP agent_hub_database_bytes Size of the hub database on disk.",
        "# TYPE agent_hub_database_bytes gauge",
        f"agent_hub_database_bytes {sizes.database}",
        "# HELP agent_hub_table_bytes Size of a hub table with its indexes and TOAST.",
        "# TYPE agent_hub_table_bytes gauge",
        *(f'agent_hub_table_bytes{{table="{name}"}} {size}' for name, size in sorted(sizes.tables)),
        "# HELP agent_hub_active_tasks Tasks that are not closed.",
        "# TYPE agent_hub_active_tasks gauge",
        f"agent_hub_active_tasks {active}",
        "# HELP agent_hub_database_bytes_per_active_task Size of the hub database per active task.",
        "# TYPE agent_hub_database_bytes_per_active_task gauge",
        f"agent_hub_database_bytes_per_active_task {sizes.database // max(active, 1)}",
        *_volume_lines(data),
        *store,
        *_webhooks(webhooks),
        *_start_failures(start_failures or {}),
        *delivery.lines(prompt_waits or {}),
        *operations_waiting,
        *_budgets(budgets),
        *(_quota_waits(quota_waits) if quota_waits else []),
        *_webhook_alarms(apps, owners),
        *pulls_reads,
        *(timing.prom_lines(timings) if timings is not None else []),
        *github_counts,
        *mirror,
        *lanes,
        *pushes,
        *standstill,
        *passes,
        *decisions,
        *_holds(holds),
        *starts,
    ]
    return "\n".join(lines) + "\n"


LATEST: dict[str, str] = {}
"""The body of `agent_hub.prom` measured last (`text`), kept before it is written, so a full disk still reaches the
hub's own evaluation of the alert rules (ADR-4754, `agent_hub.alerts.inputs`): measured once for both readers."""


def write_atomic(directory: Path, text: str, *, name: str = FILE_NAME) -> Path:
    """Write `text` to `<directory>/<name>` atomically (module docstring); returns the target path."""
    if name == FILE_NAME:
        LATEST["text"] = text
    target = directory / name
    descriptor, temporary = tempfile.mkstemp(prefix=f".{name}.", dir=directory)
    data = text.encode("utf-8")
    try:
        try:
            if os.write(descriptor, data) != len(data):
                raise OSError("short write to the textfile")
            os.fchmod(descriptor, FILE_MODE)
        finally:
            os.close(descriptor)
        os.replace(temporary, target)
    except BaseException:
        os.unlink(temporary)
        raise
    return target


def write(
    connection: psycopg.Connection[Any],
    directory: Path,
    wall: float,
    data_dir: Path | None = None,
    *,
    hooks: frozenset[str] = frozenset(),
    expected: frozenset[str] = frozenset(),
    store_dir: Path | None = None,
) -> Path:
    """Measure and write the file (the job `storage.textfile`); `data_dir` is `AGENT_HUB_DATA_VOLUME_DIR`, `store_dir`
    `AGENT_HUB_BLOB_STORE_DIR`, `hooks` the
    webhooks the ledger compares now and `expected` those it should compare (`agent_hub.deliveryledger.ledger`
    `current_hooks`, `expected_hooks`). The longest
    durations of requests and statements are those since the copy behind the file written before: the copy taken here
    starts the next interval, which the next file shows once this one was written, and a failed write keeps them for
    the next one (`agent_hub.http.timing.Timings.written`)."""
    from agent_hub import github_calls, github_echo  # noqa: PLC0415 - the counters of ADR-2032 S0 and S1b, as below
    from agent_hub.coordinator import passes as coordinator_passes  # noqa: PLC0415 - as above
    from agent_hub.coordinator import standstill  # noqa: PLC0415 - the coordinator area imports the areas above
    from agent_hub.db import lockwatch  # noqa: PLC0415 - as above
    from agent_hub.deliveryledger import ledger  # noqa: PLC0415 - the ledger of ADR-2032 S1, as above
    from agent_hub.gitmirror import signal  # noqa: PLC0415 - the signals to the Git mirror of ADR-4717, as above
    from agent_hub.mirror import figures as lane_figures  # noqa: PLC0415 - as above
    from agent_hub.models import pending_figures  # noqa: PLC0415 - as above
    from agent_hub.operations import waiting  # noqa: PLC0415 - the operations reach the storage area's readers
    from agent_hub.outbox import parts  # noqa: PLC0415 - as above
    from agent_hub.pulls import etag_figures, github_app  # noqa: PLC0415 - as above
    from agent_hub.sessions import start_figures  # noqa: PLC0415 - as above
    from agent_hub.webhooks import sizes  # noqa: PLC0415 - as above

    now = datetime.fromtimestamp(wall, UTC)
    taken = timing.TIMINGS.snapshot(interval=True)
    budgets = budget_store.views(connection, now)
    target = write_atomic(
        directory,
        render(
            measure(connection),
            active_tasks(connection),
            wall,
            webhook_measure(connection, now),
            data=volume(data_dir),
            store=store_lines(store_dir),
            start_failures=health.failures(connection, now),
            prompt_waits=delivery.STATE.worst(now),
            operations_waiting=waiting.lines(waiting.by_device(connection, now)),
            budgets=budgets,
            quota_waits=defects.totals(
                connection, [*((item.identity, item.resource) for item in budgets), *hub_meter.METER.known()]
            ),
            apps=budget_store.apps(connection, now),
            owners=budget_store.owners(connection, now),
            pulls_reads=[
                *pull_metrics.READ_SECONDS.lines(),
                *pull_metrics.READ_FAILURES.lines(),
                *pull_metrics.FACTS.lines(),
            ],
            timings=taken,
            holds=urgency_holds(connection),
            github_counts=[
                *github_calls.CALLS.lines(),
                *etag_figures.lines(github_app.kept_by_client()),
                *sizes.SIZES.lines(),
                *github_echo.ECHO.lines(),
                *signal.SENDER.lines(),
                *ledger.lines(connection, now, hooks, expected),
            ],
            starts=restarts.prom_lines(restarts.STATE, now),
            mirror=figures.lines(figures.measured(connection, now)),
            pushes=parts.PUSHES.lines(),
            standstill=standstill.lines(standstill.measured(connection)),
            passes=coordinator_passes.PASSES.lines(),
            lanes=lane_figures.lines(lane_figures.measure(connection, now)),
            decisions=[
                *start_figures.lines(start_figures.STATE, now),
                *pending_figures.lines(connection, pending_figures.PROGRESS, now),
                *lockwatch.lines(connection, now),
            ],
        ),
    )
    timing.TIMINGS.written()
    return target
