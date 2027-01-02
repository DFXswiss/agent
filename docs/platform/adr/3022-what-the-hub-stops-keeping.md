# ADR-3022: What the hub stops keeping

Status: Accepted (2026-12-26), on the owner's order to find what grows in the hub's database without need and to bound it.
Point 1 follows the rule that work VMs are not logged, given on the same day.
It amends [ADR-111](111-bounded-hub-storage.md) (sections 2 and 7), [ADR-063](063-audit-completeness-and-volume.md) (sections 3 and 4), [ADR-072](072-session-context-resume.md) and [ADR-059](059-work-vm-on-request.md) (decisions 9 and 10).
It also amends [ADR-080](080-test-runs-as-operations.md), [ADR-325](325-dedicated-mac.md) (section 10), [ADR-477](477-what-every-task-has-consumed.md) (section 6) and [ADR-642](642-every-view-in-one-place.md) (row 8).

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: Work VMs write no events, the archive of removed context chunks keeps 72 hours, the hook, read and tool records of a session and the contents of read operations stay 14 days, two indexes nobody reads go, and the pulls of a device in one window are one audit row.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The database of production held 96 GB on 2026-12-26, 34 days after its first row: `hub.event` 34 GB, `hub.audit` 20 GB, `hub.context_chunk` 18 GB and `hub.context_chunk_removed` 14 GB.
  Every release dumps all of it: 52.7 GB in 230 s.
- Every retention of contexts moved its chunks from one table of the database into another, and no job ever removed them there.
  So a retention freed nothing, neither on the disk nor in the dump.
- Of 12.6 million events 24 % were `session.hook`, 14.25 % `workvm.run`, 5.5 % `platform.read` and 1.3 % `workvm.state`.
- The indexes of `hub.audit` (12 GB) were larger than its rows (7.9 GB).
  The largest one, over the hash of each row (2.5 GB), had never been read.

## Decision

1. **Work VMs are not logged.**
   Sessions and test VMs are; a work VM is a tool of a session.
   No runner writes `workvm.run` or `workvm.state` any more, also not for a command on a dedicated Mac.
   The hub acknowledges the ones an older runner still sends and stores none: no event, no place in the scope, no audit row, only the receipt of the outbox (`agent_hub.outbox.process`, `UNLOGGED_KINDS`).
   - The runtime, CPU and memory of a work VM are what the hub measured of it (`workvms` of `GET /v1/tasks/{task}/consumption`, [ADR-477](477-what-every-task-has-consumed.md)); billing and monitoring never read the events.
   - The page of a session, the consumption tab and the agent tool show these measured figures.
     The hub lists at most the 1,000 work VMs of a task measured last, while its sums count all: beyond them the page and the tool name the time of a session "at least" (`runtime.partial`), never as its whole.
   - The runner's own log names every deletion of a work VM with its reason (`runner.workvm deleted`).
   - The kinds stay in the contracts, and the chat of a session and `agent-platform test show` still show the events stored before.
     The consumption tab and `task usage` show the commands stored before as "Stored work VM jobs", with their number by result and their run time, and say that they end with the release that stopped recording them, so they never read as all the task ran.
     The tab shows them as one figure without a row per command; `task usage` lists each.
     Events the reader cannot open or check are counted and named beside the figure.
     A task without stored commands shows nothing of them.
     A command whose end is not known counts without a run time: it was never recorded, or the cleanup class `event-contents-2026-12` ([ADR-111](111-bounded-hub-storage.md)) removed its event.
     Whether the stored events go is not decided; nothing here removes one.
2. **The archive of removed context chunks keeps 72 hours.**
   It is a safety window for a wrong removal: long enough to cover a weekend, and no reader of the hub ever loads a row of it except the export of an organization.
   The job `storage.context_archive` removes older chunks every ten minutes, the oldest first.
   The row of the removed object (`context_object_removed`: owner, size, digest, times) stays.
   This replaces the part of decision B of 2026-12-14 that kept the last checkpoint of each session in the archive without a bound.
   The hub itself moves a checkpoint into the archive only once its task was closed for 30 days or a newer checkpoint of the task replaced it, so no continuation needs it; an operator can move further ones by hand with a class of `storage-cleanup`.
3. **`session.hook` and `platform.read` stay 14 days.**
   The first records the hook calls of a session, routine ones summed up; the full view of a session shows all of them, the normal chat only the refused ones.
   The second is one record per read of a platform tool and shows in no view.
   What must stay of them stays in the audit: `hook.denied` for a tool call a rule refused before it ran, with the tool and the number of the rule, and `read.session.<tool>` for a read.
   The reason text of a refusal and every other hook record are gone after the 14 days.
   The job `storage.event_retention` removes older ones every minute, only once the audit job counted them, and books them in `hub.event_pruned`, so a restore still proves that nothing else is missing.
   There is no placeholder.
4. **The rules stand in the database.**
   Each removal has one function with the owner's rights, and the append-only guard lets a row go only through it and only when the rule names the row (migration `20261226200100_bounded_retention`).
   Each statement removes a small fixed number of rows, so it stays within the bound of [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md).
5. **Two indexes go.**
   - `audit_hash_key`: no read looks a row up by its hash.
     Its uniqueness protects nothing the chain does not: the hashed text holds the row's `seq`, which is the primary key, and a copied row fails `agent-hub audit verify`.
     With it goes the read of its leaves before the step of a topic move (`audit.chain.touch`).
   - `event_session_seq`: every read of a session's events names its kinds and takes `event_session_kind`.
6. **The pulls of a device in one window are one audit row.**
   `GET /v1/device/pull` leaves every parameter but `task` out of the read key.
   The audit row never named the others, so a device that asked with another `kinds`, `limit`, `ref` or `heads` wrote rows that said the same.
   The first read of a window and the number of its repeats stay recorded.
7. **The tool records of a session and the contents of read operations stay 14 days** (amendment of 2027-01-01, valid once the owner released its pull request).
   Migration `20270101210000_event_retention_rules`.
   - `session.tool` follows the rule of point 3.
     A session shows its conversation and its files for good, its tool calls for 14 days.
   - Of the `operation.params` and `operation.result` events only those go that a list names, 14 days after their operation ended and both together.
     Everything else stays, also the contents of every operation type added later.
     The operation itself stays, with its type, state, error code and every step with its time.
   - Both events go of the reads `github.bundle`, `github.checkout`, `github.get_checks`, `github.get_issue`, `github.get_job_logs`, `github.get_pull_request`, `github.list_commits`, `github.list_identities`, `github.list_issues`,
     `github.list_pull_requests`, `github.list_repositories`, `github.list_reviews`, `github.merge_base`, `pull.note_list` and `task.todo_list`.
     What they read stands at its source: in GitHub, or in the to-dos and notes themselves.
   - Only the result goes of `dfx.debug` and `loki.query`: who asked what of production stays.
   - A type comes on the list only after every reader of its parameters and results in the hub, the runner, the web client and the scripts was read and does without them after 14 days.
     The list stands in `hub.operation_event_deletable` and `agent_hub.storage.expired.CONTENTS`; a test names the types a third time and fails when a type beside them loses an event.
   - The stored `workvm.run` events stay: the consumption of a task reads its figures from them, and they lead to the log of a job.
   - A page says what is gone, by the record the removal stores in the same statement (`hub.contents_removed`), never by what is missing or by the clock of the request.
     An operation names its contents that were removed and when (`expired_contents`).
     A task and a session name the time of their newest removed tool record (`contents_expired_before`), null while none was removed; the chat, the page of a session, the support page, `agent-platform` and its window of a cloud task show it.
     After each commit of a removal the job sends the live frame `contents_removed`, so an open page says it at once ([E-105](../KONZEPT.md#e-105)).
     The export of an organization carries the record.
   - The job `storage.event_retention` removes them like those of point 3, through `hub.prune_events_onward`.
     It looks at the events in the order they were stored, an hour after their 14 days, and keeps its place in `hub.event_expiry_cursor`, so it looks at a kept event once.
     With the result of an operation it removes the parameters as well, which lie further back when the operation ran for long, in one statement or neither of them.
     An operation that ended more than an hour after its last event was stored keeps its contents for good: one without a result that ran longer than an hour its parameters, one whose end was stored more than an hour after its result both.
     The rule in the database says so, so it holds for the backlog as well as for every later day.
     It reads the index `event_received`, which exists since the first migration: no index is built for the rule.
8. **A read row that has its place in the audit chain leaves the waiting table once it is a day older than the row chained last** (amendment of 2027-01-01).
   `hub.audit_read_wait` held a second copy of each such row for ever; `hub.audit` is the record.
   The day runs to the time of the row chained last, because a waiting repeat row names its first row by its ID there.
   A row that still waits is never removed (migration `20270101210100_audit_read_wait_retention`, job `storage.audit_wait_retention`).
9. **A removed raw sample leaves no copy** (amendment of 2027-01-01).
   `hub.metric_sample_removed` took the samples no rollup had summed up, and only the export of an organization read them.
   The migration `20270101210200_metric_sample_archive_ends` ends the copies and empties the archive once.
   The raw samples stay 7 hours, the 5-minute rollups 90 days and the two-hour rollups for ever.

## Consequences

- A checkpoint removed by mistake can be taken from the archive for 72 hours, after that only from a backup.
  Take the chunks out before the restored hub starts: its job removes again what is older than 72 hours.
- A session shows no hook records older than 14 days, in the normal chat no refusals either, and no tool calls older than that (point 7); its conversation and files stay.
- The commands of work VMs stored before are found in the chat of their session and, marked as ending with the release, in the consumption of the task.
- A person sees no more the exit code, the time and the size of the output of a command in a work VM.
  The session's tool call (`session.tool`) still names its program, for the 14 days of point 7.
- The first pass after the release starts on the backlog: at most 200 chunks per ten minutes and 2,000 events per minute, so both are at their bound after about a day.
  The archive holds 72 hours only while no more than 28,800 chunks a day enter it, the most the job removes; more than that waits longer.
- Since the amendment of 2027-01-01 the cards of tool calls and reads older than 14 days leave the chat, and the page of such an operation shows neither parameters nor result; both pages say so.
- The first passes after that release look at up to 4,000 events a minute, so the backlog takes days; what they remove comes back only from a backup taken before.
- The files shrink only with `agent-hub storage-reclaim` ([runbook](../runbooks/hub-storage.md) section 4); a dump holds the live rows alone and shrinks at once.

## Rejected

- **No archive at all:** a wrong removal of the last checkpoint could not be taken back within the hours in which someone notices it.
- **A job for the class `event-contents-2026-12`:** the owner decided it as one run by hand after a look at its dry run ([ADR-111](111-bounded-hub-storage.md)).
- **No `audit.repeat` rows:** they are the only record of how often something was read ([ADR-063](063-audit-completeness-and-volume.md) section 3).
- **Dropping `audit_wg`, `audit_org`, `audit_actor` or `audit_org_target_newest`:** the audit view, the process analysis and the filter by target read through them; a rare read is still a read.
