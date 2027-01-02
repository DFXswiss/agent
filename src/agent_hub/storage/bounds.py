"""What bounds every table of the hub (HOT-37, ADR-111 section 4: the lock against relapse).

The owner's rule of 1 December: the hub keeps its real content - what cannot be derived again - and nothing that is a
copy, derivable or only passing through. `BOUNDS` names for every table of the schema `hub` what keeps it small, as one
of four kinds:

- `retention`: a job or rule takes its old rows out of the live table (the rule is named), so its readers stay bounded;
- `latest`: one row per key, replaced by the newest (a cursor, a reading, a setting); the live table holds only the
  newest, what a replacement overwrites is kept in `row_history` unless the table is exempt;
- `entity`: one row per thing a person or device created and that exists until it is removed (users, orgs, tasks,
  devices, ...) - it grows with the use, not with time;
- `record`: an append-only record that is kept by decision (the audit chain, the logs, the transitions, the money,
  the keep tables); it grows with the actions, never with copies.

Rule E-66 (the hub does not delete, `agent_hub.storage.history`): a row the hub removes from a live table is kept -
the bulk tables move it to their archive `<table>_removed`, the others copy it into `row_history`; both are records
that no reader loads. The chunks of `context_chunk_removed` go after 72 hours (`agent_hub.storage.archive`, ADR-3022);
every other one is removed only by hand with `agent-hub storage-cleanup` (#1127) where a class names the table,
and for the six archives `20261215011719_empty_six_archives` names (not `context_object_removed`,
`attachment_object_removed`) once by it, so the bounds above are bounds on what the readers load. Decision B
of 2026-12-14 (`history.NARROWED_BY`): the chunks of a checkpoint a newer complete checkpoint of its session
supersedes and the samples a rollup took in go without a copy, every other chunk and sample still moves
(`history.ARCHIVED_WHEN`); receipts and nonces are deleted without a copy (`history.NOT_ARCHIVED`) - for these two
tables the bound is on what is stored.

`tests/platform/hub/storage/test_bounds.py` fails for a table of the migrated schema without an entry (a new table
needs its rule before it is merged) and for a large table whose kind is not `retention`.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from agent_hub.storage.history import ARCHIVED, NOT_ARCHIVED

KINDS = ("retention", "latest", "entity", "record")
_ARCHIVE_CLASS = {"outbox_receipt": "receipt-archive", "request_nonce": "nonce-archive"}
"""The class of `agent-hub storage-cleanup` that removes the rows of each archive of `NOT_ARCHIVED`."""
_EMPTIED = "once by 20261215011719_empty_six_archives"
_ARCHIVE_REMOVAL = {
    "context_object": "never removed",
    "context_chunk": (
        "removed 72 hours after they came (storage.context_archive, ADR-3022); earlier only by hand by the classes"
        " checkpoint-superseded (#1127), checkpoint-oversized-archive and log-archive (owner decision of 2026-12-15),"
        f" and {_EMPTIED}"
    ),
    "attachment_object": "never removed",
    "attachment_chunk": f"removed only {_EMPTIED}; no class removes them",
    "metric_sample": (
        f"removed only by hand by the classes sample-archive and sample-unrolled-expired (#1127), and {_EMPTIED}"
    ),
    "metric_rollup": f"removed only {_EMPTIED}; no class removes them",
}
"""How the rows of each archive of `ARCHIVED` go (`agent_hub.storage.classes.CLASSES` and the migration
`20261215011719_empty_six_archives`, which empties six archives, not `context_object_removed` and
`attachment_object_removed`)."""

GROWING = frozenset(
    {
        "event",
        "context_chunk",
        "context_object",
        "outbox_receipt",
        "metric_sample",
        "metric_rollup",
        "subscription_sample",
        "operator_sample",
        "subscription_step",
        "operator_step",
        "subscription_course",
        "operator_course",
    }
)
"""The tables that grow with time, not with use: each needs a `retention` rule."""

BOUNDS: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        # --- what grows with time: removed by a rule (ADR-111) ---
        "event": (
            "retention",
            "session.terminal: refused since rule E-46, the stored ones removed by storage-cleanup --apply"
            " --class terminal (browser.action: text only since 2026-12-12, the older ones with pictures: removed on"
            " production by the former --phase browser on 2026-12-12, now --apply --class browser-pictures);"
            " session.hook and platform.read: 14 days (storage.event_retention, ADR-3022); workvm.run and workvm.state:"
            " no new ones (ADR-3022); tool, file and run bodies capped at the source; the rest is the task's"
            " conversation",
        ),
        "event_pruned": ("latest", "one row per scope: what the cleanup and the retention removed from it"),
        "event_removed": (
            "record",
            "one placeholder per event the class event-contents-2026-12 removed (owner's decision of 2026-12-15), only"
            " events stored before 2026-12-14: it never grows after that class ran",
        ),
        "context_object": (
            "retention",
            "AGENT_HUB_CONTEXT_KEEP (1) per task at the commit; closed tasks after 30 days"
            " (storage.context_retention); uploads without a chunk for 6 h (contexts.expire); no log and no workspace"
            " copy is taken any more (owner decision of 2026-12-12), those stored before stay (KONZEPT E-66) except"
            " what the classes checkpoint-oversized, checkpoint-oversized-idle and log-stored remove by hand (owner"
            " decision of 2026-12-15); live rows move to context_object_removed",
        ),
        "context_chunk": (
            "retention",
            "the chunks of context_object (cascade); vacuumed after fixed dead-row thresholds, about 2 % slack"
            " (0107_context_chunk_autovacuum); live rows move to context_chunk_removed, since decision B all but the"
            " chunks of a checkpoint a newer complete checkpoint of its session supersedes (history.ARCHIVED_WHEN)",
        ),
        "context_start_failure": (
            "entity",
            "at most one per main session whose start from a restored checkpoint failed (contexts.start_failures)",
        ),
        "child_prompt": (
            "entity",
            "one per instruction of a child on another device than its parent; goes with its operation"
            " (operations.remote, ADR-631)",
        ),
        "child_jobs": (
            "record",
            "one per run of jobs in the work VMs of a child on another device, kept with its end (E-66), at most one"
            " open per child; grows with the runs, goes with its session (operations.remote, ADR-631)",
        ),
        "outbox_receipt": (
            "retention",
            "1 h below the device's position (outbox.prune_receipts); deleted without a copy since decision B of"
            " 2026-12-14 (history.NOT_ARCHIVED), outbox_receipt_removed keeps the rows archived before"
            " (20261215011719_empty_six_archives emptied it on 2026-12-15) until the class receipt-archive removes"
            " them",
        ),
        "metric_sample": (
            "retention",
            "raw samples 7 h (monitoring rollup pass); live rows move to metric_sample_removed, since decision B all"
            " but those the rollup of their bucket took in (history.ARCHIVED_WHEN)",
        ),
        "metric_rollup": (
            "retention",
            "5-minute rollups 90 days (monitoring rollup pass); live rows move to metric_rollup_removed",
        ),
        "metric_rollup_2h": (
            "record",
            "one row per device, session or work VM and two-hour bucket, the sums of its 5-minute rollups (monitoring"
            " rollup pass, 20261214200254_metric_rollup_2h): a 24th of their rows, kept by decision (E-66); every read"
            " is bounded by its entities and a window of at most 90 days",
        ),
        "device_capacity_step": (
            "record",
            "one row per device, step length (300, 1800, 7200, 21600 s) and step: its averaged CPU and memory from its"
            " 5-minute rollups (monitoring rollup pass, 20261214230136_device_capacity_step), kept by decision (E-66);"
            " every read is bounded by the org's devices, one step length and a window of at most 90 days",
        ),
        "fleet_device_step": (
            "record",
            "one row per device, step length (300, 1800, 7200, 21600 s) and step with a load measurement: the sums of"
            " its measurements (pass monitoring.fleet_steps, 20261226213000_fleet_steps), kept by decision (E-66);"
            " every read is bounded by one device, one step length and a window of at most 360 steps",
        ),
        "fleet_platform_step": (
            "record",
            "one row per step length and step: the load and the work of the platform (pass monitoring.fleet_steps,"
            " 20261226213000_fleet_steps), kept by decision (E-66); every read is bounded by one step length and a"
            " window of at most 360 steps",
        ),
        "fleet_work_mark": (
            "record",
            "one row per 21600-s step whose work a rollup pass changed, its marks counted up and marked done, kept by"
            " decision (E-66), never deleted: at most four rows a day (20261228004001_fleet_work_mark); a read takes at"
            " most eight open rows by the index fleet_work_mark_open",
        ),
        "runner_usage_entity": (
            "entity",
            "one row per session or work VM that measured CPU (monitoring rollup pass, 20261215032233_runner_usage),"
            " kept by decision (E-66); a read takes the rows of the caller's workgroups measured since the window's"
            " start (index runner_usage_entity_window)",
        ),
        "runner_usage_last": (
            "record",
            "one row per workgroup, UTC day, person and kind: how many sessions and work VMs have their last measured"
            " bucket on that day (monitoring rollup pass, 20261215032233_runner_usage), kept by decision (E-66); every"
            " read is bounded by the caller's workgroups and a window of at most 90 days",
        ),
        "runner_usage_day": (
            "record",
            "one row per workgroup, UTC day, person and kind: the sums of their two-hour rows (monitoring rollup pass,"
            " 20261215032233_runner_usage), kept by decision (E-66); every read is bounded by the caller's workgroups"
            " and a window of at most 90 days",
        ),
        "runner_usage_2h": (
            "record",
            "one row per workgroup, two-hour bucket, person and kind: the sums of their two-hour rollups (monitoring"
            " rollup pass, 20261215032233_runner_usage), kept by decision (E-66); every read is bounded by the caller's"
            " workgroups and a window of at most 90 days",
        ),
        "runner_usage_hour": (
            "record",
            "one row per workgroup, UTC hour, person and kind: the core-seconds of their 5-minute rollups (monitoring"
            " rollup pass, 20261215132200_runner_usage_hour), kept by decision (E-66); every read is bounded by the"
            " caller's workgroups and a window of at most 90 days",
        ),
        "runner_usage_hour_kind": (
            "record",
            "one row per workgroup, UTC hour and kind: the sums of runner_usage_hour over its people (monitoring rollup"
            " pass, 20261215132200_runner_usage_hour), kept by decision (E-66); every read is bounded by the caller's"
            " workgroups and a window of at most 90 days",
        ),
        "runner_usage_person_hour": (
            "record",
            "one row per workgroup, UTC hour and person: the sums of runner_usage_hour over its kinds (monitoring"
            " rollup pass, 20261222135242_runner_usage_person_hour), kept by decision (E-66); every read is bounded by"
            " the caller's workgroups, at most four people and a window of at most 90 days",
        ),
        "runner_usage_person_day": (
            "record",
            "one row per workgroup, UTC day and person: the sums of runner_usage_hour over the day (monitoring rollup"
            " pass, 20261215132200_runner_usage_hour), kept by decision (E-66); every read is bounded by the caller's"
            " workgroups and a window of at most 90 days",
        ),
        "ci_vm": (
            "entity",
            "one row per CI VM and session the runtime items named (20261215132200_runner_usage_hour), kept by"
            " decision (E-66); read by its key, one work VM and session at a time, and by the rollup pass through the"
            " index ci_vm_recorded: the rows recorded since its last pass",
        ),
        "test_vm": (
            "entity",
            "one row per test VM and session whose samples named the purpose test_run or ci (20261219183000_test_vm),"
            " kept by decision (E-66); written once by the metrics handler, read by its key (the fleet, the rollup)"
            " and by the rollup pass through the index test_vm_recorded",
        ),
        "workvm_assignment": (
            "entity",
            "one row per work VM and session whose samples named an assignment (20261221090000_workvm_assignment),"
            " kept by decision (E-66); replaced only by a newer sample of the metrics handler, read by its key for the"
            " work VMs the fleet lists",
        ),
        "subscription_sample": (
            "retention",
            "one reading per subscription and 5-minute bucket, 90 days, the newest of each record whatever its age"
            " (subscriptions.prune_history); pruned and replaced readings are kept in row_history",
        ),
        "operator_sample": (
            "retention",
            "the readings of the token files of earlier, 90 days (subscriptions.prune_history), written no more since"
            " 20261227165119_no_token_files; pruned readings are kept in row_history",
        ),
        "subscription_step": (
            "retention",
            "one row per record, owner, step length (300, 1800, 7200, 21600 s) and step, as the previous hub code"
            " keeps it; empty since 20261226203500_subscription_course moved its rows to subscription_course, and"
            " written only by that code after a rollback, which removes them as before"
            " (20261224091001_subscription_step)",
        ),
        "operator_step": (
            "retention",
            "empty since 20261227165119_no_token_files and used by no code of this release (a token file is no"
            " subscription); written only by the previous hub code after a rollback",
        ),
        "subscription_course": (
            "retention",
            "one row per record, step length (300, 1800, 7200, 21600 s) and owner, one element per step; each length"
            " keeps its range and two lead steps (290, 338, 362, 362 steps), the older ones go with the record's next"
            " sample and the sweep subscriptions.prune_steps, a row without a kept step as a whole"
            " (20261226203500_subscription_course)",
        ),
        "operator_course": (
            "retention",
            "empty since 20261227165119_no_token_files, as operator_step",
        ),
        "subscription_step_gap": (
            "retention",
            "one row per record's sample whose steps a request wrote only near the sample; the job"
            " subscriptions.fill_gaps writes the rest and deletes the row within seconds, and a pruned sample's row"
            " goes with its next pass (20261226092037_subscription_step_gap)",
        ),
        "operator_step_gap": (
            "retention",
            "empty since 20261227165119_no_token_files, as operator_step",
        ),
        "subscription_newest": (
            "entity",
            "one row per record and owner of its samples: the figures of the owner's newest sample; goes with the"
            " record, a former owner's 90 days after its sample (subscriptions.prune_history,"
            " 20261224221700_subscription_newest)",
        ),
        "operator_newest": (
            "entity",
            "empty since 20261227165119_no_token_files, as operator_step",
        ),
        "ceremony": (
            "retention",
            "passkey ceremonies live 300 s, purged after a day; kept in row_history without challenge and hub value",
        ),
        "request_nonce": (
            "retention",
            "request nonces leave the replay window after 600 s (request_nonce.purge; a use again past the window"
            " replaces its own row); deleted without"
            " a copy since decision B of 2026-12-14 (history.NOT_ARCHIVED), request_nonce_removed keeps the rows"
            " archived before (20261215011719_empty_six_archives emptied it on 2026-12-15) until the class"
            " nonce-archive removes them",
        ),
        "browser_live": ("latest", "the newest live frame of a watched browser, replaced by the next"),
        "request_picture": (
            "latest",
            "the newest picture of a check for humans per active login request, replaced by the next, gone with the"
            " next response or the request's end (ADR-100 amendment of 2026-12-12)",
        ),
        "sign_in_place": (
            "latest",
            "one row per automatic sign-in a device holds, replaced by its next report and gone 15 min after its last"
            " one (requests.expire)",
        ),
        "browser_watch": ("retention", "watch leases end within 30 s"),
        "renewal_claim": ("latest", "one row per subscription record and device that renewed it (ADR-092)"),
        "quota_unopened": ("latest", "one row per subscription record and device that could not open it (ADR-1027)"),
        "ci_wait": ("latest", "one row per CI controller's device, workgroup and VM size without room (ADR-2852)"),
        "dedupe_slot": ("retention", "duplicate slots expire with their operation type's window"),
        "ui_health_daily": (
            "record",
            "anonymous daily counters of the web clients per version and view, never deleted (E-66)",
        ),
        "ui_health_slot": (
            "record",
            "anonymous daily counters of the web clients per version, view and one of 8 slots, never deleted (E-66)",
        ),
        # --- rule E-66: what the hub deletes or overwrites (agent_hub.storage.history) ---
        "row_history": (
            "record",
            "E-66: every deleted or overwritten row of a kept table, never deleted; single rows are read by index"
            " (agent_hub.storage.history)",
        ),
        **{
            f"{table}_removed": (
                "record",
                f"E-66: the rows the retention of {table} removed, {_ARCHIVE_REMOVAL[table]}; no reader loads them",
            )
            for table in ARCHIVED
        },
        **{
            f"{table}_removed": (
                "record",
                f"E-66: the rows the retention of {table} moved here until 20261214164822_narrow_archives; no new"
                f" rows; removed only by hand by the class {_ARCHIVE_CLASS[table]}, and {_EMPTIED}; no reader loads"
                " them",
            )
            for table in NOT_ARCHIVED
        },
        # --- one row per key, replaced ---
        "schema_version": ("latest", "one row per applied migration"),
        "metric_rollup_cursor": ("latest", "one row: how far the rollup looked"),
        "prompt_steps_by_time": ("latest", "one row: since when steps are matched to prompts by time"),
        "org_member_span_fill": (
            "latest",
            "one row: how far the one-time fill of the membership spans reached, and the orgs it could not fill yet"
            " (at most the orgs of the hub)",
        ),
        "subscription_step_fill": (
            "latest",
            "one row: how far the one-time backfill of the step tables and the newest figures reached"
            " (20261224093006_subscription_step_fill, 20261224221700_subscription_newest)",
        ),
        "fleet_answer": (
            "latest",
            "one row: the newest answer of the platform overview the hub built (20261226085904_fleet_answer)",
        ),
        "fleet_step_cursor": (
            "latest",
            "one row: how far the pass of the fleet's steps and its back-fill reached (20261226213000_fleet_steps)",
        ),
        "subscription_usage_hour_fill": (
            "latest",
            "one row: from which hour on the token use per hour is complete (20261225031248_subscription_usage_hour)",
        ),
        "usage_day_fill": (
            "latest",
            "one row per source (two): which hours of the token use are in the day sums (20261226115432_usage_day)",
        ),
        "audit_verify": ("latest", "one row: how far the job verified the audit chain"),
        "audit_count_cursor": ("latest", "one row: the last audit row the job audit.counts counted"),
        "audit_count_closed": (
            "latest",
            "one row per workgroup, organization, action and result in a UTC day and seven days that are over, moved"
            " there from audit_count_open by the job audit.counts and the restore, and back by hub.prune_audit_reads"
            " (V54, 20261227073011_audit_count_closed)",
        ),
        "audit_count_open": (
            "latest",
            "one row per workgroup, organization, action and result in ten minutes, a UTC day and seven days"
            " with audit rows: their number and seq range, written by the job audit.counts and the restore, and lowered"
            " by hub.prune_audit_reads (V54, 20261226113000_audit_counts, 20261227042009_count_weeks)",
        ),
        "audit_prefix_count": (
            "latest",
            "one row per workgroup, organization, prefix of an action, ten minutes and UTC day with audit rows: their"
            " number and seq range, written by the job audit.counts and the restore, and lowered by"
            " hub.prune_audit_reads (V54, 20261226113000_audit_counts)",
        ),
        "topic_move_scan": ("latest", "one row: the topic the round of the job workflows.moves looked at last"),
        "event_audit_cover": ("latest", "one row per scope: how far the audit job summarised"),
        "scope_head": ("latest", "one row per scope: its newest seq"),
        "device_stream": ("latest", "one row per device: its outbox position"),
        "device_presence": (
            "latest",
            "one row per device with a stored contact (since 0095_device_presence_kept): its newest connection and"
            " last contact time, never deleted",
        ),
        "device_vm_queue": ("latest", "one row per device: its newest VM start queue (at most 100 entries)"),
        "device_decision": (
            "latest",
            "one row per decision field and scope (the platform, a device kind, a device): its newest value (ADR-820)",
        ),
        "device_decision_carry": (
            "latest",
            "one row per device that reported a former operator root: whether the job carried it over (ADR-820)",
        ),
        "metric_latest": (
            "latest",
            "one row per sampled device, VM, session and work VM: the key and six figures of its newest sample",
        ),
        "task_counter": ("latest", "one row per org: the next task number"),
        "task_count": (
            "latest",
            "one row per workgroup and key that ever held a task; a count that falls to zero stays "
            "(20261223094944_task_counts_kept)",
        ),
        "task_count_closed": (
            "latest",
            "one row per workgroup, quarter hour with a close and key; the request reads only today's "
            "(20261223094944_task_counts_kept)",
        ),
        "task_count_key": (
            "latest",
            "one row per task: the key it was last counted under (20261223094944_task_counts_kept)",
        ),
        "task_count_wg": (
            "latest",
            "one row per workgroup: the state of its kept counts (20261223094944_task_counts_kept)",
        ),
        "task_count_job": (
            "latest",
            "one row: the job tasks.counts (20261223094944_task_counts_kept)",
        ),
        "task_count_by": (
            "latest",
            "one row per workgroup, dimension, value and key that ever held a task; a count that falls to zero stays "
            "(20261223162335_task_counts_by)",
        ),
        "task_count_by_closed": (
            "latest",
            "one row per workgroup, dimension, value, quarter hour with a close and key; the request reads only "
            "today's (20261223162335_task_counts_by)",
        ),
        "session_open_count": (
            "latest",
            "one row per workgroup and VM (or none) with open sessions: their folded number, written only by the job"
            " monitoring.session_counts, the row of a number that reaches 0 removed (V57,"
            " 20261222182519_session_active_order)",
        ),
        "token_usage_late": (
            "retention",
            "what was added to an hour of token_usage after its day sums took it; the job subscriptions.sum_usage_days"
            " adds the rows to the day sums and deletes them every second (20261226115432_usage_day)",
        ),
        "subscription_usage_late": (
            "retention",
            "the same of subscription_usage (20261226115432_usage_day)",
        ),
        "session_figure": (
            "latest",
            "one row per session: the usage counters, charge, runtime and operation counts"
            " (V54, 20261226123000_session_figures)",
        ),
        "model_name": (
            "latest",
            "one row per model the catalog ever named: its name (20261229060700_model_name)",
        ),
        "org_model_list": (
            "latest",
            "one row per organization and person who ever was its member: the newest model list the person may choose"
            " from there (ADR-5092, 20270101113202_org_model_list)",
        ),
        "org_model_list_alive": (
            "latest",
            "one row: when the job of the model lists last said that it lives, and since when without a gap"
            " (ADR-5092 decision 14, 20270102023127_org_model_list_alive)",
        ),
        "task_figure": (
            "latest",
            "one row per task: the figures a task list is ordered by (ADR-477, 20261229023000_task_figures)",
        ),
        "pr_link_state": (
            "latest",
            "one row per link of a pull request: state, reason, person and age class (20261229143000_pr_link_state)",
        ),
        "pr_link_figure": (
            "latest",
            "one row per workgroup, person with a link, age bound and figure; the job contexts.link_states deletes"
            " those of a workgroup that is gone (20261229143000_pr_link_state)",
        ),
        "pr_link_task_total": (
            "latest",
            "one row per task with a link: the links its list holds (20261229143000_pr_link_state)",
        ),
        "subscription_overview": (
            "latest",
            "one row per person: the newest figures of the person's subscriptions a small view shows (ADR-4570,"
            " 20261230190000_subscription_overview)",
        ),
        "alert_state": (
            "latest",
            "one row per alert rule and per series of a rule that was ever not in order: its newest state (ADR-4754);"
            " a period in which it fired is kept in row_history",
        ),
        "alert_input": (
            "retention",
            "the past values the alert rules compare with; the job alerts.evaluate removes those older than the longest"
            " window of their metric, at most 26 hours (ADR-4754)",
        ),
        "list_total": (
            "latest",
            "at most two rows per workgroup and one per organization: the newest totals of their device lists"
            " (KONZEPT E-101, 20261229204500_list_totals)",
        ),
        "list_total_due": (
            "retention",
            "one per change that moves a stored total; the job workgroups.list_totals counts and deletes them every 2 s"
            " (KONZEPT E-101, 20261229204500_list_totals)",
        ),
        "attention_org_total": (
            "latest",
            "one row per person, organization and situation: its newest number (KONZEPT E-101,"
            " 20270102011540_attention_org_total)",
        ),
        "attention_org_due": (
            "retention",
            "one per change that moves such a number; the job attention.organizations counts and deletes them right"
            " after its commit (KONZEPT E-101, 20270102011540_attention_org_total)",
        ),
        "attention_org_day": (
            "retention",
            "at most organizations.DAYS_KEPT starts of a day per person; the job attention.organizations deletes those"
            " older than two days (KONZEPT E-101, 20270102100020_attention_org_done)",
        ),
        "attention_org_done": (
            "retention",
            "one row per such start and organization of the person: its newest number, deleted with the start"
            " (KONZEPT E-101, 20270102100020_attention_org_done)",
        ),
        "attention_org_done_due": (
            "retention",
            "one per change that moves such a number; the job attention.organizations counts and deletes them right"
            " after its commit (KONZEPT E-101, 20270102100020_attention_org_done)",
        ),
        "pr_task_part": (
            "latest",
            "one row per pull request of a workgroup and task that took part: its newest time (KONZEPT E-101,"
            " 20270102011538_pr_task_part)",
        ),
        "pr_part_total": (
            "latest",
            "one row per pull request of a workgroup: the number of these tasks (KONZEPT E-101,"
            " 20270102011538_pr_task_part)",
        ),
        "pr_same_tag": (
            "latest",
            "one row per tag a device named with others as one pull request, at most one per pull request and key epoch"
            " of its workgroup: the tag that stands for all (KONZEPT E-101, 20270102100010_pr_same_part)",
        ),
        "pr_same_part": (
            "latest",
            "one row per pull request named so and task that took part: its newest time (KONZEPT E-101,"
            " 20270102100010_pr_same_part)",
        ),
        "pr_same_total": (
            "latest",
            "one row per pull request named so: the number of these tasks (KONZEPT E-101, 20270102100010_pr_same_part)",
        ),
        "release_total": (
            "latest",
            "one row per person and release pull request an organization of the person keeps: its newest totals"
            " (KONZEPT E-101, 20270101203000_release_total)",
        ),
        "release_total_due": (
            "retention",
            "one per change that moves a stored total of a release; the job release.totals counts and deletes them"
            " right after its commit (KONZEPT E-101, 20270101203000_release_total)",
        ),
        "session_figure_delta": (
            "retention",
            "the changes of the sessions' figures since the last fold; the job analysis.session_figures folds and"
            " deletes them every 10 s (V54, 20261226123000_session_figures)",
        ),
        "session_open_delta": (
            "retention",
            "the changes of the open sessions' numbers since the last fold, one row per workgroup and VM a statement"
            " changes; the job monitoring.session_counts folds and deletes them every 10 s (V57,"
            " 20261222182519_session_active_order)",
        ),
        "operation_count": (
            "latest",
            "one row per workgroup, UTC hour, day and seven days, type, state and error code with operations: their"
            " folded number, written by the job analysis.operation_counts and the restore, the row of a number that"
            " reaches 0 removed (V54, 20261226160742_operation_counts, 20261227042009_count_weeks)",
        ),
        "operation_count_delta": (
            "retention",
            "the changes of the operations' numbers since the last fold, one row per number a statement changes; the"
            " job analysis.operation_counts folds and deletes them every 10 s (V54, 20261226160742_operation_counts)",
        ),
        "task_attention": ("latest", "one row per task: its attention state"),
        "deploy_attention": (
            "latest",
            "one row per deploy target and person asked while it has an open request: its attention record (ADR-849)",
        ),
        "org_access_totals": (
            "latest",
            "one row per organization whose access page an admin opened: its newest counted totals and the count that"
            " runs, replaced only by the job orgs.access_totals, never deleted (ADR-1811,"
            " 20261219165512_org_access_totals)",
        ),
        "task_mode": ("latest", "one row per task and mode ever chosen: its newest state (ADR-098)"),
        "monitor": ("latest", "one row per task that had the mode monitor: its newest state and settings (ADR-940)"),
        "quota_snapshot": ("latest", "the newest quota reading per owner"),
        "quota_unreadable": ("latest", "the newest unreadable quota per owner"),
        "quota_limit": ("latest", "the limit per owner"),
        "operator_quota": (
            "latest",
            "empty since 20261227165119_no_token_files, its last rows kept in row_history: a token file is no"
            " subscription; written only by the previous hub code after a rollback, one row per device",
        ),
        "subscription_quota": ("latest", "the newest reading per subscription"),
        "subscription_use": ("latest", "the current use per subscription"),
        "subscription_account": ("latest", "one row per subscription account"),
        "subscription_need": ("latest", "one row per subscription record while it needs something (SUB-NEED)"),
        "subscription_failure": ("latest", "one row per subscription record whose measurement gave no reading"),
        "subscription_transfer": ("entity", "one row per transfer job an admin started (ADR-1892)"),
        "subscription_transfer_item": ("entity", "one row per record of a transfer job, at most 200 (ADR-1892)"),
        "org_rotation_record": (
            "retention",
            "the uploaded records of a rotation of an organization's key: the job subscriptions.prune_rotations removes"
            " those of a finished rotation and those older than an hour (ADR-1882)",
        ),
        "subscription_address": (
            "record",
            "the sealed addresses of a subscription per organization, appended with the record's creation and"
            " login and by a writer where one is due, append-only (ADR-1892 sections 6c and 6e)",
        ),
        "subscription_address_head": (
            "latest",
            "the current row of subscription_address per record and organization, kept by its insert trigger"
            " (ADR-1892 section 6c, 20261224090137_subscription_address_head)",
        ),
        "hosted_orchestrator": (
            "latest",
            "one row per user: the task of the user's hosted orchestrator, for the previous hub code (ADR-320)",
        ),
        "hosted_orchestrator_task": (
            "entity",
            "one row per task of a hosted orchestrator (ADR-432 section 7; one per user since ADR-763),"
            " removed with its task (cascade)",
        ),
        "session_access": ("latest", "one row per session: its current model access order (ADR-818)"),
        "session_combination": (
            "entity",
            "at most one per session: the own combination of a subagent (ADR-1882; ADR-1027 section 5)",
        ),
        "review2_fallback": (
            "record",
            "one per reviewer request whose Review 2 fell back to the base's model, kept by decision (E-66, ADR-1882"
            " amendment of 2026-12-23), append-only",
        ),
        "usage_counter": ("latest", "one row per session: its usage totals"),
        "usage_model_counter": ("latest", "one row per session and model: its usage totals (ADR-477)"),
        "metric_total": ("latest", "one row per session and work VM: its folded CPU and memory totals (ADR-477)"),
        "reservation_counter": (
            "latest",
            "one row per session, VM, resource and price: the capacity it reserved (ADR-477 section 7)",
        ),
        "cost_hour": (
            "record",
            "the computed costs per UTC hour, session, type, model and price (ADR-1010 section 4): an update only"
            " adds, kept by decision (E-66); grows with the hours sessions work, and every read is bounded by"
            " (org_id, hour) and a span of at most 92 days",
        ),
        "cost_day_delta": (
            "retention",
            "the differences the statements on cost_hour made since the last fold, one row per hour row a statement"
            " changes; the job costs.days folds and deletes them every 10 s (ADR-1010 section 4a,"
            " 20261226115850_cost_day)",
        ),
        "cost_day": (
            "latest",
            "one row per organization, UTC day and type (at most 14 a day): the kept sums of cost_hour (ADR-1010"
            " section 4a); every read is bounded by (org_id, day) and a span of at most 92 days",
        ),
        "cost_day_task": (
            "latest",
            "one row per organization, UTC day and task with a computed cost: the kept sums of cost_hour (ADR-1010"
            " section 4a), read as cost_day",
        ),
        "cost_day_task_hours": (
            "latest",
            "one row per row of cost_day_task: its running sums per hour (ADR-1010 section 4a), read as cost_day",
        ),
        "cost_day_session": (
            "latest",
            "one row per organization, UTC day and session with tokens: the kept sums of cost_hour (ADR-1010 section"
            " 4a), read as cost_day",
        ),
        "cost_day_model": (
            "latest",
            "one row per organization, UTC day and model with tokens: the kept sums of cost_hour (ADR-1010 section 4a),"
            " read as cost_day",
        ),
        "cost_day_task_model": (
            "latest",
            "one row per organization, UTC day, task and model with tokens: the kept sums of cost_hour (ADR-1010"
            " section 4a), read as cost_day",
        ),
        "cost_day_org": ("latest", "one row per organization: the state of its kept sums (ADR-1010 section 4a)"),
        "unheld_cost_hour": (
            "record",
            "the computed consumption per UTC hour, device, bearer, VM, resource and price of the VMs no session held"
            " (ADR-1085 D15): an update only adds, kept by decision (E-66); grows with the hours such VMs run, and"
            " every read is bounded by a span of hours, the first column of its key",
        ),
        "user_settings": ("latest", "one row per user"),
        "push_key": ("latest", "one row: the hub's push key (ADR-456)"),
        "push_subscription": (
            "latest",
            "one row per browser with push notifications, at most 20 per user; removed when its push service no longer"
            " knows it (ADR-456), kept in row_history without its keys",
        ),
        "platform_policy": ("latest", "one row per switch of the platform log"),
        "credit_account": ("latest", "one row per org: its balance"),
        "charge_pending": (
            "latest",
            "charges waiting for their booking, taken from the live table when booked (kept in row_history)",
        ),
        "dfx_key_cost": (
            "latest",
            "cost waiting for a key's booking, taken from the live table when booked (kept in row_history)",
        ),
        "identity_bundle": ("latest", "one sealed bundle per user and slot"),
        "credential_notice": (
            "latest",
            "one notice per owner and credential, taken from the live table when read (kept in row_history)",
        ),
        "model_retry_due": (
            "latest",
            "one per owner: the newest model credential write that left tasks for after its answer (ADR-2431,"
            " 20261224160512_model_retry_due)",
        ),
        "session_ping": ("record", "one per ping of a session, kept with delivered_at once delivered"),
        "notification": ("entity", "one per notification of a person, removed with its subject"),
        # --- entities: grow with use ---
        "principal": ("entity", "one per user or device"),
        "user_identity": ("entity", "one per user"),
        "passkey": ("entity", "the passkeys of a user"),
        "approval_passkey": (
            "entity",
            "the approval passkeys of a user (ADR-849), retired; deleted only with a released unaccepted registration",
        ),
        "deploy_target": (
            "entity",
            "the deploy targets of a workgroup (ADR-849 section 4), one per receiving device a member registered;"
            " retired, never deleted",
        ),
        "deploy_entry": (
            "record",
            "one per sealed mailbox entry of a deploy target the hub accepted (ADR-849 section 3.4): a device's"
            " proposals and status at most 30 and 120 per hour, signatures 30 per hour and person, kept by decision"
            " (E-66), append-only",
        ),
        "browser_session": ("entity", "the signed-in browsers of a user, removed at sign-out"),
        "agent": ("entity", "the paired agents of a user, removed when revoked"),
        "agent_profile": ("entity", "the rights profiles of an org"),
        "org_task_handling": (
            "entity",
            "at most one per org: its role models, handling and modes of a new task (ADR-1012)",
        ),
        "device": ("entity", "one per device"),
        "device_enrollment": ("entity", "one per device enrollment"),
        "device_request": ("entity", "the requests to a user's devices"),
        "device_response": ("entity", "the responses of a request"),
        "request_binding": ("entity", "at most one per login request whose write was stored: the record it named"),
        "invite": ("entity", "one per invitation"),
        "org": ("entity", "one per organization"),
        "org_current_name": ("entity", "at most one per org: its current unique name (ADR-2813)"),
        "org_release_branches": ("entity", "one per org: its release branches, at most 10 names (ADR-3800)"),
        "org_unique_name": (
            "record",
            "every name an organization ever had, at most 20 per organization, append-only (ADR-2813)",
        ),
        "org_member": ("entity", "one per member of an org"),
        "org_member_span": ("entity", "one per membership of a member of an org (a rejoin adds one)"),
        "org_device": ("entity", "one per device given to an org"),
        "wg": ("entity", "one per workgroup"),
        "wg_access": ("entity", "one per member of a workgroup"),
        "wg_device": ("entity", "one per device of a workgroup"),
        "wg_placement": ("entity", "one per placement rule of a workgroup"),
        "wg_vm_policy": ("latest", "one row per test workgroup: a VM per task (ADR-112)"),
        "platform_role": ("entity", "one per role of the platform log"),
        "support_person": ("entity", "one per support person"),
        "support_release": ("entity", "one per support release of an org"),
        "support_access": ("entity", "one per support access of a workgroup"),
        "support_access_due": (
            "retention",
            "the first accesses still to be told: the job support.tell_access removes a row with its last notification,"
            " within seconds (ADR-096 section 5, 20261227101518_support_access_due)",
        ),
        "support_people_due": (
            "retention",
            "the organizations still to be told of a change of the support roster: the job support.tell_people removes"
            " a row with its last organization, within seconds (ADR-096 section 5, 20270102014000_support_people_due)",
        ),
        "scope_epoch": ("entity", "one per key epoch of a scope"),
        "key_wrap": ("entity", "one per wrapped key of a member and epoch"),
        "task": ("entity", "one per task"),
        "task_link": ("entity", "one per link between two tasks; goes with its tasks (ADR-455)"),
        "task_combination": ("entity", "at most one per task: the combination it was created with (ADR-1027)"),
        "wg_agent_default": ("latest", "one row per workgroup: its default combination (ADR-1027)"),
        "workflow": ("entity", "one per workflow of an organization, archived ones kept (ADR-906 section 1)"),
        "workflow_status": ("entity", "one per status of a workflow, at most 100 per workflow (ADR-906 section 1)"),
        "workflow_transition": (
            "entity",
            "one per transition of a workflow, at most 400 per workflow (ADR-906 section 1)",
        ),
        "resolution": ("entity", "one per resolution of an organization, at most 100 (ADR-906 section 1)"),
        "topic_workflow": ("entity", "one per topic that was given a workflow (ADR-906 section 1)"),
        "issue_type": ("entity", "one per own issue type of an organization, at most 100 (ADR-906 section 2)"),
        "topic_type": ("entity", "one per type a topic lists, at most 105 per topic (ADR-906 section 2)"),
        "topic_key_counter": ("latest", "one row per topic whose keys were started: the next key number"),
        "topic_type_list": ("latest", "one row per organization and topic with a stored list: the list's version"),
        "task_key": ("entity", "one per key number a task was given in a topic; an ended key is kept (ADR-906)"),
        "task_follow": ("entity", "one per task whose sub-tasks followed its move to another topic (V39); overwritten"),
        "topic_move": ("entity", "one per topic whose tasks a change of its workflow moved (V-PR2190-b); overwritten"),
        "board": ("entity", "one per board of a topic, at most 50 per topic (ADR-906 section 3)"),
        "board_column": ("entity", "one per column of a board, at most 50 per board (ADR-906 section 3)"),
        "board_column_status": ("entity", "one per status a column showed; an ended row is kept (ADR-906 section 3)"),
        "sprint": ("entity", "one per sprint of a board, at most 2000 per board (ADR-906 section 4)"),
        "task_pin": ("entity", "one per pin of a task by a person, an ended pin kept (E-66, ADR-715)"),
        "repo_watch": ("entity", "one per watched repository of an organization, a removed one kept (E-66, ADR-1035)"),
        "repo_snapshot": ("record", "one per change of a watched repository's issues or branch CI (ADR-1035)"),
        "repo_item": ("record", "one per changed version of a pull request of a watched repository (ADR-1035)"),
        "repo_change": ("record", "one per change of the repository overview, append-only (E-66, ADR-1035)"),
        # the pull requests of the core repositories (ADR-1137 section 4): bound by the list of docs/a38.md and by
        # what GitHub holds; an unlisted repository or branch is kept (E-66)
        "core_repo": ("entity", "one per core repository of docs/a38.md and organization, an unlisted one kept (E-66)"),
        "installation_reach": ("entity", "one per organization with an installation of the hub (ADR-1316 D-2)"),
        "core_branch": ("entity", "one per listed branch of a core repository, an unlisted one kept (E-66)"),
        "core_base_move": ("entity", "one per branch of a core repository that ever moved, its newest move (ADR-3826)"),
        "core_branch_place": ("entity", "one per branch name of a core repository pushed or deleted, kept (HOT-33)"),
        "core_branch_head": ("record", "one per head of a listed branch the hub saw, kept (E-66, ADR-4679)"),
        "core_branch_red": ("record", "one per red phase of a listed branch, at most one open (E-66, ADR-4679)"),
        "core_branch_red_cause": (
            "record",
            "one per cause of a red phase, at most one open per kind, at most 200 rows, checks and pull requests each"
            " (E-66, ADR-4679)",
        ),
        "core_branch_repair": ("record", "at most one per cause of a red phase (E-66, ADR-4983)"),
        "core_branch_repair_order": ("record", "at most four per repair: three attempts and its end (E-66, ADR-4983)"),
        "core_branch_repair_owner": ("entity", "at most one per core repository: who owns its repair tasks (ADR-4983)"),
        "core_branch_notice": ("record", "at most two per red phase of a listed branch (E-66, ADR-4979)"),
        "core_branch_rule": (
            "entity",
            "at most one per org and repository and one for every org: what its check names mean (ADR-4679)",
        ),
        "core_list": ("entity", "at most four per core repository: two lists on two branches (ADR-2784)"),
        "core_list_row": ("entity", "one per row of such a list, a vanished one kept (E-66, ADR-2784)"),
        "core_skip_read": ("entity", "at most one per core repository (ADR-3234)"),
        "core_skip": ("entity", "one per line of a test file that ever skipped a test (E-66, ADR-3234)"),
        "core_pull": ("entity", "one per pull request of a core repository, its current state (ADR-1137)"),
        "core_check": ("record", "one per check run or commit status of a head of a core repository (ADR-1137)"),
        "core_pull_facts": (
            "entity",
            "at most one per pull request of a core repository a candidate link names (ADR-1316 P5)",
        ),
        "core_pull_decision": (
            "entity",
            "at most one per pull request of a core repository, its stored decision (E-93, ADR-1869 part 1)",
        ),
        "core_pull_next": ("entity", "at most one per core pull request, its next step as shown (ADR-3368)"),
        "core_pull_shown": ("entity", "at most one per core pull request, what a list shows of it (ADR-1516)"),
        "core_pull_wait": ("entity", "at most one per core pull request, what its next step waits for (ADR-1517)"),
        "covered_repo": ("entity", "one per repository of a covered GitHub owner and organization, never removed"),
        "covered_pull": ("entity", "one per pull request seen open in a covered repository (ADR-4518)"),
        "covered_pull_shown": ("entity", "at most one per covered pull request, what a list shows of it (ADR-4518)"),
        "covered_cursor": (
            "latest",
            "one row per organization: the last delivery whose repository name was taken over, and at most 1,500"
            " names of repositories outside the figures",
        ),
        "core_pull_counted": ("entity", "at most one per organization with an overview setting (ADR-1516 section 13)"),
        "core_repo_worked": ("entity", "at most one per core repository, when a pass last worked out all of it"),
        "core_pull_figure": (
            "entity",
            "per organization with an overview setting at most one per scope (the setting, a workgroup, a person in"
            " it), age, kind and figure (ADR-1516 section 13)",
        ),
        "core_pull_person_figure": (
            "entity",
            "per organization with an overview setting and set of workgroups its members read, of those with an open"
            " pull request, at most one per person, age, kind and figure (ADR-1516 section 16)",
        ),
        "core_pull_open_window": (
            "entity",
            "at most 12 per organization with an overview setting: three windows times four ages (ADR-1516 section 13)",
        ),
        "pull_life": (
            "entity",
            "at most one per pull request of a counted repository, when it was open (ADR-1516 section 17)",
        ),
        "pull_life_repo": ("entity", "at most one per counted repository, when GitHub was asked for it"),
        "pull_course": ("entity", "at most one per organization with a counted repository (ADR-1516 section 17)"),
        "pull_course_line": (
            "entity",
            "per organization and set of workgroups its members read at most one per person and age, each of at most"
            " 1,440 points (ADR-1516 section 17)",
        ),
        "core_pull_awaited": ("entity", "at most one per core pull request, the results awaited on it (ADR-4716)"),
        "core_pull_acts": ("entity", "at most one per core pull request, what a person may do on it (ADR-3726)"),
        "core_head_light": ("record", "one per head of a pull request whose light checks the hub starts (PR-2915)"),
        "core_run_check": ("record", "one per dispatched workflow run on a head of a core pull request (ADR-3794)"),
        "core_review": ("record", "one per A38 review comment on a pull request of a core repository (ADR-1137)"),
        "core_pull_change": ("record", "one per change of a core pull request the hub wrote, append-only (E-66)"),
        "core_pull_task": ("record", "one per task link of a core pull request, append-only (E-66, ADR-1137)"),
        # the records of a pull request and the to-dos of a task (docs/platform/pull-request-records.md)
        "pull_record": (
            "record",
            "one per record of a core pull request at a head, at most one review record per run and head, one local CI"
            " record per session and run at a head and one release record per type, head and task, append-only",
        ),
        "pull_record_wait": (
            "record",
            "at most one per verdict that waited for an observation of the hub, append-only (ADR-4405)",
        ),
        "pull_record_comparison": (
            "record",
            "at most one per run of a review and head of a pull request that moved on after it, append-only (ADR-2930)",
        ),
        "pull_finding": ("record", "at most 50 per record of a core pull request, append-only"),
        "task_todo_item": ("entity", "one per to-do of a task, never deleted (E-66); at most 200 open per task"),
        "pull_record_pull": (
            "entity",
            "one per pull request outside the core repositories a task created, pushed to or rebased, per organization",
        ),
        "core_pull_ignore": ("entity", "one per core pull request a person ignores, an ended one kept (E-66)"),
        "core_pull_overview": ("entity", "at most one per org: its repositories of the open pull request overview"),
        "pull_person_wait": ("entity", "at most one per pull request the hub keeps, an ended one kept (E-66)"),
        "core_merge_rule": ("entity", "at most 100 per org: when the hub merges, one per repository and base"),
        "core_pull_merge_release": ("entity", "at most one per core pull request: released after Review 1 (ADR-1153)"),
        "core_pull_merge_after": ("entity", "at most one per core pull request: what lets Review 2 follow (ADR-1153)"),
        "task_merge_release": ("entity", "at most one per task: its pull requests released after Review 1 (ADR-1153)"),
        "org_merge_owner": ("entity", "at most 100 per org: whose pull requests the hub merges at once (E-66)"),
        "core_head_write": ("record", "one per push, rebase or base merge of the hub in a core repository (ADR-695)"),
        "core_default_head": (
            "record",
            "one per delivered push to a listed core repository's default branch, and one per read that added a head"
            " or found the line in doubt, append-only (ADR-695); a second copy of the newest push adds none",
        ),
        "core_default_answer": (
            "entity",
            "at most heads.ANSWERS_MAX (4,000) per listed core repository after every trim, plus the rows of the"
            " transactions open beside it (one read's heads.FOUND_MAX, 1,005, and one per push): GitHub's answer per"
            " head of its default branch a merge owner's proof rests on; every read and every push that adds one"
            " removes all beyond, the next trim also those (ADR-695)",
        ),
        "core_pull_stage": ("entity", "one per merged core pull request and later branch of its flow (TASK-GLANCE)"),
        "core_pull_revert": ("record", "one per core pull request and the pull request that reverted it, append-only"),
        "release_todos_due": (
            "latest",
            "one per core repository: the newest request of the count of its release pull requests (task_todos,"
            " 20261224090000_release_todos_due)",
        ),
        "task_watcher": (
            "entity",
            "one per watch of a task by a person, an ended watch kept (E-66); at most 200 open per task (ADR-906)",
        ),
        "task_mention": ("entity", "one per person mentioned in an event of a task (ADR-906 section 9)"),
        "work_log": (
            "entity",
            "one per work log of a task, a voided or replaced log kept (E-66); at most 2000 live per task (ADR-906)",
        ),
        "task_due_day": ("entity", "one per task and UTC day its due day was reached (ADR-906 section 9)"),
        # automation (ADR-906 section 8): rules are archived, runs and offers only added (E-66)
        "automation_rule": ("entity", "one per rule of an organization, at most 2000 per organization (ADR-906)"),
        "automation_run": ("record", "one per run of a rule on a task and event, append-only (ADR-906 section 8)"),
        "automation_offer": ("entity", "one per offer to start an agent, at most one open per task (ADR-906)"),
        "automation_cursor": ("entity", "one row: the place of the job automation.rules in the audit chain"),
        # milestones (ADR-1049 section 1): a person creates them; links and items are ended, never deleted (E-66)
        "milestone": (
            "entity",
            "one per milestone of an organization; at most 500 neither reached nor cancelled per organization",
        ),
        "milestone_pr": (
            "entity",
            "one per pull request linked to a milestone, an ended link kept (E-66); at most 100 live per milestone",
        ),
        "milestone_pr_check": (
            "retention",
            "one per new link, per row a trigger found held and per write of a link in over 100 milestones; the job"
            " milestones.evaluate removes them after 10 minutes, the last ones once it corrected their rows"
            " (20261226105659_milestone_pr_state, 20261227075200_milestone_link_bound)",
        ),
        "milestone_task": (
            "entity",
            "one per task linked to a milestone, an ended link kept (E-66); at most 100 live per milestone",
        ),
        "milestone_item": (
            "entity",
            "one per checklist item of a milestone, a removed item kept (E-66); at most 50 live per milestone",
        ),
        "milestone_transition": (
            "record",
            "one per change of a milestone's state, kept by decision (E-66, ADR-1049 section 4), append-only",
        ),
        "milestone_operation": (
            "record",
            "the kept answer of a session's link to a milestone, one per accepted milestone.link_pr or link_task,"
            " kept by decision (E-66, ADR-1049 section 8), append-only",
        ),
        "merge_obligation": (
            "record",
            "at most one per merged pull request of a task (its link or core pull request) whose reviews were not"
            " complete and clean, kept by decision (E-66, ADR-1153), append-only",
        ),
        "merge_obligation_step": (
            "record",
            "one per change of a merge obligation: new review facts, the instruction, the fix, the close; a few per"
            " obligation, kept by decision (E-66, ADR-1153), append-only",
        ),
        "merge_obligation_open": (
            "latest",
            "one per link of an open merge obligation, removed when it is met; kept by the insert triggers of"
            " merge_obligation and merge_obligation_step (ADR-1191, 20261226171500_merge_obligation_open)",
        ),
        "merge_review": (
            "record",
            "one per change of the review facts a device reported for a merged pull-request link, and at most one that"
            " a device reported its merge: a few per merged link, kept by decision (E-66, ADR-1153), append-only",
        ),
        "task_supervision": (
            "record",
            "one per decision of the hub's supervision of a task and per reported delivery: at most two wakes, their"
            " deliveries, one escalation per case and its clearing per input of a person, kept by decision (E-66,"
            " ADR-1490), append-only",
        ),
        "session": ("entity", "one per session of a task"),
        "vm": ("entity", "one per VM, removed when deleted"),
        "mac_booking": (
            "entity",
            "one per booking of a dedicated Mac by a workgroup, at most one live per workgroup; ended and void ones"
            " kept (ADR-1106, E-66)",
        ),
        "mac_booking_holder": (
            "entity",
            "one per assignment of a booked Mac to a session, at most one open per booking; past ones kept (ADR-1106,"
            " E-66)",
        ),
        "operation": ("entity", "one per operation of a session"),
        "review_claim": (
            "entity",
            "one per review comment operation the hub accepted (ADR-1145); a released claim stays with its operation",
        ),
        "whiteboard_entry": ("entity", "one per whiteboard entry"),
        "report_task": ("entity", "one per task the audit names (WM-12, derived from hub.audit)"),
        "report_topic": (
            "record",
            "one per topic, workgroup and quarter hour with a change of its tasks (WM-12, derived from hub.audit): it"
            " grows with the actions, never with copies",
        ),
        "report_sprint_series": (
            "record",
            "one per sprint, workgroup and quarter hour with a change of its tasks (WM-12, derived from hub.audit)",
        ),
        "report_sprint": ("entity", "one per sprint and workgroup of its tasks (WM-12)"),
        "report_scope_wg": ("entity", "one per topic or sprint and workgroup of its tasks (WM-12)"),
        "report_worklog": ("entity", "one per work log booked on a sprint, at most one per row of work_log (WM-12)"),
        "report_cursor": ("latest", "one row: how far the job reports.project read the audit chain"),
        "step_wake_cursor": ("latest", "one row: how far the job notifications.wake_steps looked at the subagents"),
        "device_ping_turn": ("latest", "one row per device: which pings left out of its full page it shows now"),
        "credential": ("entity", "one per sealed credential record"),
        "central_credential": (
            "entity",
            "one per model-access record of a user sealed only to the central executor (at most one live per kind);"
            " a removed one stays, marked removed_at (ADR-1027, E-66)",
        ),
        "github_default": ("entity", "one per default GitHub identity of a scope"),
        "github_enablement": ("entity", "one per company GitHub account and enabled workgroup"),
        "logs_release": ("entity", "one per workgroup released for production logs (ADR-775)"),
        "host_bridge": ("entity", "one per user who switched the laptop bridge on once (ADR-904 stage S4a)"),
        "host_release": ("entity", "one per user and workgroup the laptop bridge was released to (ADR-904)"),
        "github_app": ("entity", "one per company GitHub account that holds a GitHub App"),
        "dfx_issuer": ("entity", "one per issuing device"),
        "dfx_key": ("entity", "one per DFX key of an org"),
        "mailbox_use": ("entity", "one per released mailbox"),
        "mailbox_write": ("latest", "the writing settings of a mailbox, replaced by the newest (ADR-904 S2a)"),
        "personal_rules_use": ("entity", "one per personal rules record of a workgroup"),
        "vault_item": ("entity", "one per item of the agent vault (ADR-101), never removed"),
        "vault_send": (
            "record",
            "one per telegram.send and item the hub was asked about (ADR-904 stage S2b) and per mail.send and mailbox"
            " it held for the owner's confirmation (stage S2a)",
        ),
        "pr_link": ("entity", "one per pull request of a task"),
        "pr_link_pull": ("entity", "at most one per pull-request tag of a workgroup epoch (ADR-1316 D-2)"),
        "pr_link_watch": ("entity", "at most one per pull-request link (cascade)"),
        "pr_link_notice": ("entity", "at most one per pull-request link (cascade)"),
        "pr_link_outcome_compare": ("entity", "at most one per pull-request link (cascade, ADR-1316 P8)"),
        "pr_link_outcome_compare_cycle": ("latest", "one row: the newest complete cycle of the outcome comparison"),
        "pr_link_outcome_compare_day": (
            "record",
            "the changes of the outcome comparison's kinds per UTC day and kind, at most five rows a day (ADR-1316 P8)",
        ),
        "pr_link_outcome_booking": ("entity", "at most one per pull-request link (cascade, ADR-1316 P8)"),
        "pr_link_outcome_report_day": (
            "record",
            "the device's items for links the hub booked per UTC day and kind, at most two rows a day (ADR-1316 P8)",
        ),
        "pr_link_auto_merge": ("entity", "at most one per pull-request link (cascade, ADR-695)"),
        "auto_merge_state": ("entity", "at most one per pull-request link (cascade, ADR-695)"),
        "pr_fix_setting": ("entity", "at most one per pull request of the central state (ADR-1088)"),
        "pr_fix": (
            "record",
            "one per pull request, head and base the hub ordered a fix of, never twice until a clean read, and one per"
            " head and reason it blocked (ADR-1088)",
        ),
        "pr_fix_state": ("entity", "one per pull request the hub decided auto-fix of (ADR-1088)"),
        "core_pull_order": (
            "record",
            "per pull request and open step the guard of open pull requests leaves unattended at most `MAX_WAKES`"
            " notices or starts and one `limit`, over all steps at most `MAX_TOTAL`, until its task pushes work of its"
            " own or a person writes to it, one notice more per change of the step while no device took the one before"
            " (it is retired, `retired_at`), and one `unheard` per head and silence of a device (ADR-1517 section 10),"
            " at most one per `REPEAT_AFTER` (an hour), plus one notice or start per head whose Review 2"
            " names another model (ADR-1517 section 7) and one per row and reason the hub newly refuses there (section"
            " 9), and one `gave_up`, `waits` and `no_task` each; a new head"
            " or a merged or closed pull request ends the series (ADR-1517 section 6)",
        ),
        "core_pull_intent": (
            "record",
            "at most one per organization and intent key: per pull request and head a few dozen intents of the shadow"
            " of the hub's pull request orchestration (ADR-1661)",
        ),
        "core_pull_intent_run": (
            "record",
            "at most two per organization and recorded intent - the claim before the GitHub write and its outcome, or"
            " one stale record - of the hub's pull request orchestration (ADR-1661 step 5)",
        ),
        "core_pull_open_snapshot": (
            "record",
            "at most one per organization with an overview setting and slot of 30 minutes"
            " (`pulls.history.SLOT_SECONDS`, 48 a day), append-only: the history of open pull requests the Pull"
            " Requests page draws, kept by the owner's order of 2026-12-19 (E-66, #1831)",
        ),
        "core_pull_open_person": (
            "record",
            "per complete snapshot one row per responsible person and workgroup with open pull requests, append-only"
            " (E-66, #1831)",
        ),
        "core_pull_open_slot": (
            "record",
            "one per organization with an overview setting and slot of 30 minutes (`pulls.history.SLOT_SECONDS`, 48 a"
            " day) since its first snapshot, append-only: the slot as the chart draws it (ADR-1516 section 13)",
        ),
        "core_pull_open_point": (
            "record",
            "per complete slot one for the setting, one per workgroup and one per person in it with open pull requests,"
            " append-only (ADR-1516 section 13)",
        ),
        "auto_merge_release": ("entity", "one per workgroup with an auto-merge switch (ADR-695)"),
        "wg_hub_leads": ("entity", "one per workgroup an admin set whether the hub leads its pull requests (ADR-1417)"),
        "coordinator_figures": (
            "record",
            "one per question for the figures of named tasks, the same one again after five minutes (ADR-1417)",
        ),
        "auto_merge_order": ("entity", "the merge orders a person set for a workgroup, at most 50 open (ADR-1433)"),
        "merge_grant": ("entity", "the merge grants an admin set for a workgroup, at most 200 open (ADR-1660)"),
        "merge_request": (
            "entity",
            "one per merge a person or the hub asked for, at most one live per pull request (ADR-1660)",
        ),
        "base_take": (
            "record",
            "one per head and base tip the hub merged the base into, at most three in a row until somebody pushes to"
            " the pull request (ADR-1660 section 4)",
        ),
        "ci_start": (
            "entity",
            "one per start of checks a member asked for or the hub ordered, at most one open per pull request head and"
            " one open rerun per check of it and workgroup",
        ),
        "workflow_run_request": (
            "entity",
            "one per start or re-run of a workflow a user asked for, at most one open heavy one per branch",
        ),
        "workflow_run_outside": (
            "entity",
            "one per re-run of a workflow run an admin asked for in a repository the hub does not coordinate",
        ),
        "merge_operation": (
            "record",
            "the pinned answer of a session's github.merge, one per accepted operation, kept by decision (E-66,"
            " ADR-1905), append-only",
        ),
        "moved_target_event": (
            "record",
            "one per step of a case of the moved-target check: a guest's report of a matched turn end of a main"
            " session, the hub's one decision and at most one delivery, kept by decision (E-66, ADR-1316 P9b),"
            " append-only",
        ),
        "early_stop_event": (
            "record",
            "one per step of a case of the early-stop check: a guest's report of an early stop of a main session,"
            " the hub's one decision and at most one delivery, kept by decision (E-66, #2194), append-only",
        ),
        "model_wake": (
            "record",
            "one per step of the hub's continuation of a main session the model provider refused: the plan or the end"
            " of a stop and at most one delivery, kept by decision (E-66, ADR-4686), append-only",
        ),
        "merge_freeze": ("latest", "one per organization: its merge freeze (ADR-1660)"),
        "access_pending": (
            "latest",
            "one per occasion, subject and trigger: an owner, a task, a session, an access key or a credential record,"
            " made open again by the next change (models.pending, 20261218193348_access_pending)",
        ),
        "access_candidate": (
            "entity",
            "one per organization, mode and released further subscription, removed when the release ends (ADR-1963,"
            " 20261222133005_access_candidate)",
        ),
        "access_candidate_list": (
            "entity",
            "one per organization and mode whose access decision was prepared (ADR-1963)",
        ),
        "wg_merge_constraints": (
            "latest",
            "one per workgroup: the merge constraints of its newest settings event (ADR-1316 D-7)",
        ),
        "wg_merge_constraints_state": (
            "latest",
            "one per workgroup: what its kept merge constraints are worth now (KONZEPT E-101,"
            " 20261231214800_merge_constraints_state)",
        ),
        "merge_manager": (
            "entity",
            "the merge managers an admin appointed for an organization, at most 100 live (ADR-1660, 2026-12-18)",
        ),
        "step_confirmation": (
            "record",
            "one per refused request of an agent on a step of the person, kept by decision (ADR-1750 gap G1, E-66)",
        ),
        "agent_proof": ("record", "one per act an agent proves with its own key, kept by decision (ADR-4880, E-66)"),
        "orchestrator_claim": ("latest", "one per user: the claim on the passes of the user's orchestrators"),
        "orchestrator_lead": (
            "entity",
            "one per user and task or pull request an orchestrator of the user led, its last lead (E-66)",
        ),
        "orchestrator_passes": ("latest", "one per user: the schedule and the open pass of the hosted orchestrator"),
        "orchestrator_watch": ("entity", "one per user and task the user's orchestrators watch or watched (E-66)"),
        "release_own": ("entity", "one per release pull request and workgroup with a deploy target (ADR-3726)"),
        "person_act": ("entity", "one per act of a person on GitHub through their own account (ADR-3726)"),
        "github_account": ("latest", "one per user: the GitHub account of their own record (ADR-3726)"),
        "github_right": ("latest", "one per named account and coordinated repository (ADR-3726)"),
        "rules_release": ("record", "at most one per person and head of a pull request, append-only (ADR-4767)"),
        "person_pull": ("latest", "one per person and pull request named outside the kept repositories (ADR-3819)"),
        "release_request": (
            "entity",
            "one per release text of DFXswiss/agent a person approved, a few per staging head (ADR-1821)",
        ),
        "release_approval": ("record", "at most one per release request and allowlisted key, append-only (ADR-1821)"),
        "release_review": ("entity", "at most one per release request: its GitHub approval (ADR-1821 section 7)"),
        "release_approval_again": (
            "record",
            "one per approval given again after its merge was refused, append-only (ADR-1821 section 7)",
        ),
        "release_gesture": (
            "record",
            "one per release approval and approval given again: its key and ECDSA value r, append-only (ADR-1821)",
        ),
        "release_fact": ("latest", "one per open release pull request: GitHub's merge and main's head (ADR-1821)"),
        "entry_repair": (
            "entity",
            "one per ignored entry of a core repository's lists, 50 open ones among a task's newest 200 (ADR-2778)",
        ),
        "measuring_run": (
            "record",
            "one per core repository and night, one per start by hand and one per renewal of a few rows (ADR-2852)",
        ),
        "measuring_job": ("record", "one per VM of a measuring run: per test run or batch of endpoints (ADR-2852)"),
        "measuring_row": ("record", "one per row of the two lists a measuring run renews (ADR-2852)"),
        "measuring_source": ("record", "one per VM of a measuring run that asked for its source (ADR-2852)"),
        "measuring_setting": (
            "record",
            "one per organization that measures, with the rows that need a person, about 0.2 KB each (ADR-2852)",
        ),
        "measuring_night": ("record", "one per measured repository and night (ADR-2852)"),
        "pull_note": ("entity", "one per note a session wrote about a pull request (ADR-2925)"),
        "release_canary": ("entity", "at most one per release request: its canary task (ADR-1821 section 13)"),
        "release_review_run": ("entity", "at most one per task: the review of a release a person started"),
        "release_update": ("entity", "at most one per release request and platform device (ADR-1821 section 14)"),
        "release_overview": ("latest", "one per release pull request: what it brings, what GitHub requires (ADR-1821)"),
        "release_exception": (
            "record",
            "at most one per release approval, also given again, append-only (ADR-1821 section 12)",
        ),
        "pr_involvement": (
            "entity",
            "one per succeeded operation that touched a pull request, or per request of a person",
        ),
        "attachment_object": (
            "entity",
            "one per attachment of a prompt, within AGENT_HUB_ATTACHMENT_ORG_BYTES; uploads without a chunk for 6 h"
            " (attachments.expire): live rows move to attachment_object_removed",
        ),
        "attachment_chunk": (
            "entity",
            "the chunks of attachment_object (cascade); live rows move to attachment_chunk_removed",
        ),
        "prompt_withdrawal": ("entity", "one per withdrawn prompt"),
        "community_epoch": ("entity", "one per community key epoch"),
        "community_wrap": ("entity", "one per wrapped community key"),
        "community_request": ("entity", "one per open request to join, removed when decided"),
        "community_reject": ("entity", "one per rejected request"),
        "community_member": ("entity", "one per community member"),
        "community_reader": (
            "latest",
            "one per person or session's agent that joined or posted, and one for everybody else (KONZEPT E-101,"
            " 20270101140428_community_reader)",
        ),
        "community_moderator": ("entity", "one per moderator"),
        "community_message": ("entity", "one per community message"),
        "direct_message": ("entity", "one per direct message between two members, rate-limited per person (ADR-1050)"),
        "platform_key": ("entity", "one per epoch of the platform key (ADR-470)"),
        "platform_key_wrap": ("entity", "one per epoch of the platform key and platform device"),
        "platform_cred_wrap": ("entity", "one per user credential-key epoch and platform-key epoch"),
        "central_certificate": (
            "entity",
            "one per certificate the root issued to a platform device named a central executor, all kept (ADR-538)",
        ),
        "central_secret": (
            "entity",
            "one per version and recipient of a secret the operator sealed to central executors, all kept (ADR-538)",
        ),
        "build_rule": ("entity", "one per version of a build rule the root signed, all kept (ADR-538 section 4c)"),
        "relay_key": ("record", "one per boot key a runner reported for a session, never deleted (ADR-538 section 3a)"),
        "relay_grant": (
            "record",
            "one per session grant a central executor issued, never deleted (ADR-538 section 3a)",
        ),
        "run_relay_ask": ("record", "one per test run that asked for model access, never deleted (ADR-2970)"),
        "run_relay_key": ("record", "at most one per attempt of such a run, never deleted (ADR-2970)"),
        "run_relay_grant": ("record", "at most one per attempt of such a run, never deleted (ADR-2970)"),
        "renewal_handover": (
            "record",
            "one per pending renewal a runner device handed over and central executor it is sealed to, kept with its"
            " confirmation (ADR-538 section 6, step P2; the writer has no DELETE)",
        ),
        "minted_handover": (
            "record",
            "one per minted GitHub token a runner device handed over and central executor it is sealed to, kept with"
            " its confirmation (ADR-538 section 6, step P4; the writer has no DELETE)",
        ),
        "central_route": (
            "record",
            "one per central executor the hub named for an operation's pre-check, never deleted (ADR-538 section 4b)",
        ),
        "central_transfer": (
            "record",
            "one per value that came into the transfer relay, value taken and re-delivery asked of a handed-over"
            " operation, metadata only, never deleted (ADR-538 section 4b)",
        ),
        "central_channel": (
            "record",
            "one per archive channel address a central executor reported (once per change of its setting and daemon"
            " start), never deleted (ADR-538 section 4b)",
        ),
        "central_build": (
            "record",
            "one per state of a central image build, at most four placements and five retries per build; a head of a"
            " build rule's branch is built again after `superseded`, a re-signed rule, `executor_lost` or four refused"
            " placements, and a device that refused stays out of the head's placements for the hub's refusal hold"
            " (ADR-1774 section 1.4), so refused placements add rows at most once per device and hold; appended and"
            " never changed or deleted"
            " (ADR-538 section 4c, 20261216134418_central_builds)",
        ),
        "central_build_read": (
            "record",
            "one per read of a build rule's branch whose result differs from the rule's newest row, appended and never"
            " changed or deleted (ADR-538 section 4c, 20261216134418_central_builds)",
        ),
        "subscription_usage": ("record", "tokens per person and five-minute slot (ADR-103)"),
        "subscription_usage_hour": (
            "record",
            "the sums of subscription_usage per UTC hour, person and session, at most a row per row of it"
            " (20261225031248_subscription_usage_hour)",
        ),
        "token_usage": ("record", "tokens per session, person, access kind and five-minute slot (ADR-896 section 8)"),
        "token_usage_person_day": (
            "record",
            "the sums of token_usage per organization and person, twelve rows per day with use, one per minute an hour"
            " can begin at (20261226115432_usage_day)",
        ),
        "token_usage_access_day": (
            "record",
            "the sums of token_usage per organization and access kind, twelve rows per day (20261226115432_usage_day)",
        ),
        "subscription_usage_org_day": (
            "record",
            "the sums of subscription_usage per subscription and organization, twelve rows per day"
            " (20261226115432_usage_day)",
        ),
        "subscription_usage_person_day": (
            "record",
            "the sums of subscription_usage per person, subscription and organization, twelve rows per day"
            " (20261226115432_usage_day)",
        ),
        # --- records kept by decision ---
        "audit": (
            "record",
            "the audit chain (ADR-063: repeats within one hour, of a write or a refusal within 300 s, are one row;"
            " shortened once, by the legacy read rows of the owner's decision of 2026-12-15 behind a signed anchor)",
        ),
        "audit_read_wait": (
            "record",
            "one per first read of a read-log key stored while the audit lock was held, and one per audit.repeat row"
            " of the read log it could not append at once, appended to the chain later; never deleted, chained_seq set"
            " once (ADR-063 section 3 amendments of 2026-12-18 and 2026-12-19, 20261218173012_audit_read_wait,"
            " 20261219160000_audit_read_wait_repeat)",
        ),
        "audit_piece_window": (
            "record",
            "one per object, actor and window of 300 s in which pieces of an upload were accepted, with every position,"
            " until and after its one audit row is written; never deleted (ADR-063 section 1, amendment of 2026-12-25,"
            " 20261225101500_audit_piece_window)",
        ),
        "audit_checkpoint": ("record", "the signed checkpoints of the audit chain"),
        "audit_anchor": ("record", "the signed anchor of the audit chain (ADR-063 addendum 2026-12-15; one row)"),
        "telegram_bot_use": (
            # not `record`: the row not removed is updated by every status report, so the table is not append-only;
            # an entity of the user's bot whose former rows are kept, marked removed (E-66) - it grows with each bot
            # change of a user, never with time or reports
            "entity",
            "one row per telegram_bot record and bot a user stored: the row not removed (at most one per user) follows"
            " the status reports; a removed record's or a replaced bot's row stays, marked removed_at, and is never"
            " removed (E-66) - it grows with each bot change of a user",
        ),
        "membership_entry": ("record", "the membership logs (append-only)"),
        "platform_entry": ("record", "the platform log (append-only)"),
        "task_transition": ("record", "the state changes of a task"),
        "github_delivery": (
            "record",
            "GitHub's webhook deliveries, routed fields only, about one row per CI job (ADR-798 addendum 1, E-66)",
        ),
        "github_delivery_count": (
            "record",
            "GitHub's deliveries per UTC day: received by event, refused by reason, stored ones whose hand-off failed"
            " by event (handoff_failed)",
        ),
        "github_delivery_raw": (
            "record",
            "every GitHub delivery the hub accepted, of every event, with its headers and body byte for byte (ADR-1937"
            " section 4.4, E-66): never deleted, so it grows with GitHub's deliveries and their sizes (ADR-1937"
            " section 4.8)",
        ),
        "github_delivery_relay": ("latest", "one row: how far the relay handed the stored deliveries on (ADR-1937)"),
        "hub_start": (
            "record",
            "one row per start and per orderly stop of the hub process, a few a day, kept by decision (E-66,"
            " agent_hub.health.restarts), append-only",
        ),
        "hub_wait": (
            "latest",
            "a ring of 2,000 rows, one per minute, lock or queue waited for and holder; a new row takes the place of"
            " the oldest (agent_hub.db.lockwatch, 20261231143000_hub_wait)",
        ),
        # the mirror of ADR-2032 S3a: one row per GitHub object and owner whose hook spoke for it (S3b), replaced by its
        # newer fact (the facts of every repository whose deliveries the hub stores; O-2 decided yes on 2026-12-23)
        "gh_repo": ("latest", "one row per GitHub repository and bound owner, replaced by its newer fact (ADR-2032)"),
        "gh_pull": ("latest", "one row per GitHub pull request and bound owner, replaced by its newer fact (ADR-2032)"),
        "gh_label": ("latest", "one row per GitHub label and bound owner, replaced by its newer fact (ADR-2032)"),
        "gh_comment": (
            "latest",
            "one row per GitHub issue comment and bound owner, replaced by its newer fact (ADR-2032)",
        ),
        "gh_a38_review": ("latest", "one row per A38 review comment and bound owner, following its comment (ADR-2032)"),
        "gh_owner_map": (
            "entity",
            "one per GitHub owner an organization asked to map, confirmed or ended once and kept (ADR-2032 S3b, E-66)",
        ),
        "gh_check_run": (
            "latest",
            "one row per GitHub check run and bound owner, replaced by its newer fact (ADR-2032 S4, S3b)",
        ),
        "gh_status": ("latest", "one row per GitHub commit status and bound owner, written once (ADR-2032 S4, S3b)"),
        "gh_workflow_run": (
            "latest",
            "one row per GitHub Actions run, attempt and bound owner, replaced by its newer fact (ADR-2032 S4, S3b)",
        ),
        "gh_review": (
            "latest",
            "one row per GitHub pull request review and bound owner, replaced by its newer fact (ADR-2032 S3b)",
        ),
        "gh_review_thread": (
            "latest",
            "one row per GitHub review thread and bound owner, each delivery's fact merged into it (ADR-2032 S3b)",
        ),
        "gh_pull_event": (
            "record",
            "one row per action of a pull request GitHub delivered, appended only (ADR-2032; the timeline of the"
            " import of S3c adds the actions from before the hook)",
        ),
        "gh_sync_reason": (
            "record",
            "one row per tie, missing field or failed delivery of the projector, closed once and kept (ADR-2032)",
        ),
        "gh_count": ("record", "the projector's deliveries and the comparison's differences per UTC day (ADR-2032)"),
        "gh_position": ("latest", "three rows: the positions of the projector and of the comparison (ADR-2032)"),
        "gh_compare": ("latest", "one row per row of core_pull and core_review: the comparison's result (ADR-2032)"),
        "gh_total": (
            "latest",
            "the mirror's running totals: at most ghmirror.totals.ROWS_MAX rows, names folded at NAMES_MAX (ADR-2032)",
        ),
        "ops_source": ("entity", "one per operations source a platform operator registered, an ended one kept (E-66)"),
        "ops_report": ("latest", "the newest result per operations source and kind, at most six per source (ADR-4755)"),
        "github_hook": ("entity", "one per GitHub webhook a platform operator created, an ended one kept (E-66)"),
        "github_hook_delivered": (
            "latest",
            "one row per GitHub hook with a row in the feed: its deliveries and newest one, kept by the feed's write",
        ),
        "gh_hook_health": ("latest", "one row per GitHub webhook whose list of deliveries the hub compares (ADR-2032)"),
        "gh_delivery_gap": (
            "record",
            "one row per listed GitHub delivery the hub did not hold, closed once and never deleted (ADR-2032 S1,"
            " E-66): it grows with the deliveries GitHub could not deliver and the refusals of the webhook route",
        ),
        "gh_redelivery": (
            "record",
            "one row per redelivery the hub asked GitHub for, never deleted (ADR-2032 S1c, E-66): 240 in the estimated"
            " rolling hour per App (agent_hub.deliveryledger.redelivery.PER_HOUR), up to 360 in a real 60 minutes at a"
            " run every 30 seconds and always fewer than 480",
        ),
        "gh_redelivery_budget": (
            "latest",
            "one row per identity GitHub counts the hub's redeliveries against (ADR-2032 S1c): the Apps whose webhooks"
            " the ledger compares",
        ),
        "github_budget_word": ("latest", "one row per central executor, GitHub identity and resource (ADR-1051)"),
        "github_hub_word": ("latest", "one row per GitHub identity and resource the hub's own clients use (ADR-1914)"),
        "github_quota_identity": ("latest", "one row per GitHub identity and resource with an hour (ADR-1914)"),
        "github_quota_order": (
            "latest",
            "the newest order of the GitHub identities per resource and those replaced within the last five minutes, at"
            " most one per pass of ten seconds (ADR-1914, github_budgets.quota.GENERATION_KEPT)",
        ),
        "github_quota_page": (
            "latest",
            "per kept order twelve lists of the GitHub identities, a row per 100 of them (ADR-1914)",
        ),
        "github_quota_phase": ("latest", "at most three rows per resource the quota chart shows (ADR-1914)"),
        "github_quota_row": ("latest", "one row per GitHub identity and resource, today core alone (ADR-1914)"),
        "github_quota_scarcest": ("latest", "one row per resource the quota chart shows, today core alone (ADR-1914)"),
        "ops_item": (
            "latest",
            "one row per item of the operations page: a runner device of the platform overview, a part of the hub's own"
            " environment, a kind another writer adds, and the summary (ADR-4753); a gone item's row is removed",
        ),
        "github_held_total": (
            "record",
            "the held GitHub requests of all identities: one row per resource and hour or minute with one - at most 24"
            " and 1 440 rows a day per resource, whatever the number of identities, kept (ADR-1914, E-66)",
        ),
        "github_app_word": ("latest", "one row per executor and GitHub App it acts through (ADR-1051)"),
        "github_owner_word": ("latest", "one row per executor and GitHub owner with an active hook (ADR-1051)"),
        "github_budget_count": (
            "record",
            "the executors' GitHub requests: one row per identity, resource and minute a report arrived - 60 rows an"
            " hour per reported budget, 1 440 a day, kept (ADR-1051, E-66)",
        ),
        "github_budget_hour": (
            "record",
            "the executors' GitHub requests per hour: one row per identity, resource and hour a report arrived -"
            " 24 rows a day per reported budget, kept (ADR-1914, E-66)",
        ),
        "github_call_hour": (
            "record",
            "one row per identity, resource, hour, caller, endpoint and outcome reported (ADR-1914, E-66)",
        ),
        "core_pull_build_hour": (
            "record",
            "one row per hour, job, trigger, proof of the mirror and outcome of the builds of merge facts, all fixed"
            " words, kept (ADR-2939, E-66)",
        ),
        "github_task_hour": (
            "record",
            "one row per identity, resource, hour and task with counted GitHub requests (ADR-1914, E-66)",
        ),
        "github_budget_report": (
            "retention",
            "one row per report of a central executor that the fold needs (requests counted or held, a breakdown or"
            " a moved word; an idle report keeps none), deleted by the job github_budgets.fold (every second) in the"
            " transaction that folds it: the table holds only the reports of the last seconds, never the 8,640 rows a"
            " day per active executor of 1.9 to 16.9 KB that keeping them would add (6 to 26 GB a year each); the"
            " owner's explicit exception to E-66 of 2026-12-22 (ADR-1914 gap G6, KONZEPT part D,"
            " history.EXEMPT owner-exception)",
        ),
        "github_limit_change": (
            "record",
            "one row per change of the limit GitHub names for an identity and resource (ADR-1914, E-66)",
        ),
        "github_quota_wait": (
            "latest",
            "one row per GitHub identity, resource and lane that ever waited for a quota (ADR-1914)",
        ),
        "github_budget_window": (
            "record",
            "the sessions of each window of a GitHub budget: one row per identity, resource and hour (ADR-1051, E-66)",
        ),
        "job_memory": (
            "record",
            "the memory and CPU timeline of one ended job of a work VM, one row per job, kept (E-66, JOB-TIMELINE)",
        ),
        "session_transition": ("record", "the state changes of a session"),
        "device_load": (
            "record",
            "the load measurements of the devices, kept without a bound by decision (ADR-819 section 3, E-66): one row"
            " per device and regular heartbeat, every 15 s (an early heartbeat and the later frames of a split one"
            " carry no measurement) - 5 760 rows per device and day, about 2.1"
            " million per device and year, on the order of 150 MB per device and year with its index",
        ),
        "session_release": ("record", "every release request of a main session and its answer (ADR-631)"),
        "prompt_route_start": (
            "record",
            "a start of the prompt routing per main session, again only when its fingerprint no longer holds (a prompt"
            " or session added before it), append-only (ADR-1191)",
        ),
        "operation_transition": ("record", "the state changes of an operation"),
        "access_observation": (
            "record",
            "one per refusal a runner observed of a session's model access, and per success that ends a streak; never"
            " deleted (E-66, ADR-818 section 6)",
        ),
        "access_limit": (
            "record",
            "one per limit the hub made from the observations; ended by its time or a newer fact, never deleted (E-66,"
            " ADR-818 section 6)",
        ),
        "urgency_figure": (
            "latest",
            "one per organization and variant, the figure the hub last computed for the holds by urgency, replaced by a"
            " newer computation (ADR-1148 section 6 point 5)",
        ),
        "urgency_hold": (
            "record",
            "one per hold of a main session by its task's urgency; ended by a mark, never deleted (E-66, ADR-1148"
            " section 6)",
        ),
        "access_decision": (
            "record",
            "one per decision of a session's model access, with its candidates; never deleted (E-66, ADR-818)",
        ),
        "log_query": ("record", "one per attempt of a log query the hub ran for a session (ADR-775), never deleted"),
        "monitor_check": ("record", "one per published version of a monitor's sealed check (ADR-940), append-only"),
        "monitor_run": (
            "record",
            "one per run the hub ordered for a monitor (ADR-940), at most one per interval of at least 60 s and"
            " monitor, never deleted; readers load the newest of one task only",
        ),
        "monitor_hit": ("record", "one per opening of a hit of a monitor by its digest (ADR-940), never deleted"),
        "monitor_wake": ("record", "one per wake of a monitor's session, at most its wake cap per hour (ADR-940)"),
        "monitor_tell": (
            "record",
            "one per hit a wake of a monitor told, at most 50 open hits and their clears per wake (ADR-940),"
            " append-only",
        ),
        "monitor_notice": (
            "record",
            "one per brake, stale, recovery or told end of a turn of a monitor (ADR-940 section 7), never deleted;"
            " the device state lists at most 100 undelivered of an owner",
        ),
        "monitor_message": (
            "record",
            "one per restart of a monitor's session (at most 3 per monitor and hour) and per change of its dead-man"
            " state (down, restart failed, up), plus a person's test messages, at most one open per owner (ADR-1495),"
            " never deleted",
        ),
        "host_request": (
            "record",
            "one per attempt of a host operation the hub admitted for a session (ADR-904 stage S4a), never deleted",
        ),
        "work_start": (
            "record",
            "one per work VM start a runner asked the hub to admit for a session (ticket, caller and kind), closed and"
            " never deleted; its overwritten grants and closes are kept in row_history (WORK-START, E-66)",
        ),
        "run_placement": (
            "record",
            "one per attempt of a test run the hub placed on a device (ADR-1776), ended and never deleted; its changes"
            " of state and target are kept in row_history (E-66)",
        ),
        "work_placement": (
            "record",
            "one per placement of a work VM start on a device (ML-18, 20261222222426_work_placement), ended once"
            " (ended, refused, lost or cancelled) and never deleted (E-66); grows with the placed work VMs, at most one"
            " live or stopped per ticket, a stopped one for at most the time its target keeps the disk (24 hours unless"
            " decided otherwise); readers load one ticket's placements, the live and stopped ones of one target or"
            " probe a session's on one device (indexes work_placement_live, work_placement_target,"
            " work_placement_session); a source's list, once a minute per device, reads its running and stopped ones"
            " and changes at most 100 (workplace.store.held, by work_placement_live or work_placement_target); the"
            " start failures read the ones of a target that started and were given up in the last 30 minutes"
            " (scheduler.health.PLACED_SQL, by work_placement_given_up)",
        ),
        "vm_image_build": (
            "record",
            "one per build of an image of the VMs an operator ordered (ADR-2020 D-2020-8, ML-05,"
            " 20261223114500_vm_images), a few per release; ended once (published, failed or superseded) and never"
            " deleted (E-66); at most 8 live per device and per executor (the placement's admission); readers load"
            " the waiting builds tried longest ago (index vm_image_build_waiting), the live builds checked longest ago"
            " (vm_image_build_live), a device's or an executor's live ones (vm_image_build_device, which the placement"
            " and, while central_images is on, occupancy.IMAGE_BUILDS read as well, and vm_image_build_executor), the"
            " newest for the operator (vm_image_build_newest) and an order the newest of its kind"
            " (vm_image_build_ordinal), each with a fixed bound",
        ),
        "vm_image": (
            "record",
            "one per published image of the VMs by its SHA-256 (ML-05, 20261223114500_vm_images), the image itself"
            " kept by a central executor, never here; retired once and never deleted (E-66), at most two of a kind not"
            " retired; readers load the newest of a kind, the newest retired ones, the newest of all and one image"
            " by its key for a launcher's report (indexes vm_image_current, vm_image_retired, vm_image_newest, the"
            " primary key)",
        ),
        "vm_image_executor": (
            "latest",
            "one per central executor the job images.loop verified as a keeper of images in its last pass (ML-05,"
            " 20261223114500_vm_images), at most images.store.EXECUTORS_MAX: each pass replaces the time of every"
            " executor it verified and deletes the others (derived, exempt from row_history); readers load the newest"
            " verified within the freshness bound (index vm_image_executor_verified) or one executor by its key",
        ),
        "launcher_order": (
            "record",
            "one per order of the minimal VM launcher to a device (start, stop, delete; ADR-2020 section 4, ML-03,"
            " 20261222201830_launcher_orders), ended once (done, failed or expired by the job launcher.expire) and"
            " never deleted (E-66); grows with the orders, the boot data of a start cleared when it ends; readers load"
            " the queued orders of one device (index launcher_order_queued) and, for the job images.loop, whether a"
            " delete of one image of one device ended since a report (index launcher_order_image_delete) and whether"
            " a start naming that image is queued or ended since (index launcher_order_image_start)",
        ),
        "launcher_report": (
            "latest",
            "one row per device: the newest report of its minimal VM launcher (ML-03), replaced by the next every 15 s;"
            " a replaced version, instances, images or evidence snapshot is kept in row_history, the moving figures of"
            " capacity and health are not",
        ),
        "guest_link": (
            "record",
            "one per link of a work VM's guest to the hub (ML-06, 20261223113814_guest_link), never deleted (E-66):"
            " made for each code a device asks for a running VM it started, at its start and again while the hub"
            " names no enrolled link of the VM, at most LINKS_MAX per device within RECENT (the hub's bound) and, as"
            " the device asks, one per VM within the code's lifetime (ENROLL_TTL); grows with those codes while the"
            " switch guest_hub_link is on; its newest health report is kept in the row and replaced by the next;"
            " readers load one link by its ID, one code by its hash, the recent links of one device, the links it made"
            " lately or the live links of one VM (indexes guest_link_enroll, guest_link_seen, guest_link_made,"
            " guest_link_vm_enrolled, guest_link_vm_pending)",
        ),
        "ci_handover": (
            "record",
            "one per CI check a short device handed to a device with room before the ADR-631 addendum of"
            " 2026-12-12; no row is written any more, those written stay (KONZEPT E-66)",
        ),
        "ci_placement": (
            "record",
            "one per CI check the hub placed on a device with room (ML-20, 20261222190103_ci_placement): metadata and"
            " two sealed parts of at most 16 and 32 KiB, never code; ended, never deleted (KONZEPT E-66)",
        ),
        "ci_controller": (
            "latest",
            "one row: when a device's CI controller last asked for its starts (20261230133000_hub_ci_controller)",
        ),
        "ci_head": (
            "record",
            "one per pull request head the hub checks and definition (20261230133000_hub_ci_controller);"
            " metadata only, ended, never deleted (KONZEPT E-66)",
        ),
        "ci_check": (
            "record",
            "one per run of a check of such a head (20261230133000_hub_ci_controller): the command of the"
            " base branch and metadata, never code of the head; ended, never deleted (KONZEPT E-66)",
        ),
        "ci_report": (
            "record",
            "one per check run the hub's CI controller created on such a head (ADR-4550, 20261230184500_hub_ci_report):"
            " a few for each check; ended, never deleted (KONZEPT E-66)",
        ),
        "ci_creation": (
            "record",
            "one per check run creation of a device's CI controller whose answer never came (ADR-4550,"
            " 20261231083000_ci_creation), never deleted (E-66): grows with GitHub's failures alone, by one per name of"
            " a head until the hub settled it; a question names at most CREATIONS_MAX (50) and reads each by its key",
        ),
        "usage_daily": ("record", "usage per org and day"),
        "price_list": ("record", "the price lists (append-only)"),
        "market_price": ("record", "the market prices of the USD equivalent (append-only, ADR-477 section 7)"),
        "fx_rate": ("record", "the exchange rates (append-only)"),
        "credit_entry": ("record", "the credit bookings (append-only)"),
        "charge": ("record", "the charges (append-only)"),
        "referral": ("entity", "one per private organization created through a platform invitation (ADR-1104)"),
        "credit_origin": ("latest", "one row per org: its purchased and other credit and its deficit (ADR-1104)"),
        "charge_cover": ("record", "one per settled charge: the parts its credit covered (append-only, ADR-1104)"),
        "referral_paid": ("record", "one per purchase that paid earning runtime deficit (append-only, ADR-1104)"),
        "subscription_tier_price": (
            "record",
            "one per change of an organization's monthly price of a subscription tier (append-only, ADR-1164)",
        ),
        "subscription_tier_assignment": (
            "record",
            "one per change of the tier an organization's admin gives a subscription (append-only, ADR-1164)",
        ),
        "referral_earning": (
            "record",
            "one per referrer, invitation and UTC day: the summed earnings and their booking (ADR-1104); every read is"
            " bounded by a partial index of the rows not yet booked or of one entry",
        ),
        "charge_daily": ("record", "charges per org and day"),
        "charge_person_daily": ("record", "charges per person and day"),
    }
)
