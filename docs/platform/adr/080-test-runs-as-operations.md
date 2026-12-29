# ADR-080: Test runs as platform operations – a fresh VM per run, kept logs, billed and well-ended work VMs

Status: Accepted (2026-11-24)
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): §1 (the duplicate join) - with the last steps of P7 the session's guest hands the runner a digest over the fields of the join, and the runner joins by that digest;
§3 - with the last steps of P7 the central executor seals the logs of test runs, and the runner carries what the VM gives it sealed to the central executor's key; the parameters and results of `test.run` are sealed between the guests (§4a, D-538-3).
Until then this decision holds as written.
§3 is withdrawn for new output by the addendum of 2026-12-12 (owner decisions of 2026-12-12 and 2026-12-14): the hub stores no full log, a result names the output's size and where it stays.
Clarified 2026-12-16 (owner decision): a red CI check keeps the masked last 8 KiB of its output in its sealed `ci.check` event (clarification at the end).
Amended by [ADR-1085](1085-vm-sizes-are-cpu-packages.md) (2026-12-14, rule E-84): `test.run` takes `cpus` (a size of the class table) instead of `size`, capped by `WORKVM_MAX_CPUS`; the only size input is the number of cores, from `cpus` or the command's declaration.
Amended 2026-12-15 (owner decision, [KONZEPT E-84](../KONZEPT.md#e-84) point 2, ADR-1085 addendum): without one, 1 core, the default the hub names; an invalid size is still refused at once.
Amended by [ADR-1594](1594-agent-tests-run-in-test-vms.md) (2026-12-18, [KONZEPT E-90](../KONZEPT.md#e-90)): an agent's test of a private repository runs only in a test run; `workvm_exec` of a test program the hub names is refused.
Since the addendum of [ADR-552](552-tests-of-public-repositories-run-on-github-actions.md) of 2026-12-23 this holds for public repositories too.
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): the bound of the host mirror of a run's output (`LOG_MAX_MIB`) is the hub's `log_max_mib` - the device state's `decisions`, which the hub stores per device; the device holds no default of its own.

- [KONZEPT](../KONZEPT.md): [Idee 27](../KONZEPT.md#k-idee-27), [Idee 39](../KONZEPT.md#k-idee-39), [Idee 46](../KONZEPT.md#k-idee-46), [Idee 47](../KONZEPT.md#k-idee-47), [A6](../KONZEPT.md#a-6), [A8](../KONZEPT.md#a-8), [A9](../KONZEPT.md#a-9)
- Deviates from DESIGN.md: no
- Summary: Test runs as platform operations: `test.run` in a fresh VM per run with result, exit code and summary; the complete output kept as an encrypted log object (own labels, reuse of the context object store) for the browser and `agent-platform` until 2026-12-12, since then its size and place (addendum); work and run VMs billed; paused sessions stop their VM; closing a task deletes its VMs

## Context
- Concept idea 27 ([KONZEPT](../KONZEPT.md#k-idee-27)): lint, formatting, unit and integration tests are requested
  through the platform; every run gets an isolated temporary Lima VM; results, logs and exit codes are kept; the VM
  goes afterwards, also on failure. §10 point 3 ([KONZEPT](../KONZEPT.md#k-10-b3)) and §11 point 1
  ([KONZEPT](../KONZEPT.md#k-11-b1)): every operation a session requests is a record with ID, task and session, type,
  parameters, times, state and result.
- Idea 46 ([KONZEPT](../KONZEPT.md#k-idee-46)): DFX VM runtime is billed to the second, test VMs included.
  Idea 47
  ([KONZEPT](../KONZEPT.md#k-idee-47)): without credit no further paid resources; running paid work stops in a
  controlled way.
  Idea 39 ([KONZEPT](../KONZEPT.md#k-idee-39)): a closed task frees its resources.
- Rules and interpretations: [E-08](../KONZEPT.md#e-08) and [E-09](../KONZEPT.md#e-09) (the work VM stays free and
  unwatched), [E-11](../KONZEPT.md#e-11) and [E-25](../KONZEPT.md#e-25) (no restriction or protection layer beyond
  what was ordered), [E-04](../KONZEPT.md#e-04) (agents reach everything), [A6](../KONZEPT.md#a-6),
  [A8](../KONZEPT.md#a-8), [A9](../KONZEPT.md#a-9) (a test run is its own operation with record, result, exit code
  and encrypted log; every run gets its own throw-away VM, even when slower; the start time is measured).
- Built before: the work VM of ADR-059 (one VM per task or session, tools `workvm_*`).
  Its `workvm.run` event kept only
  the last 64 KiB of a command's output; work VMs were not billed (the meter's extension point `billing_vms.py` had no
  provider); the reason `task_closed` existed in the schema but was never set; a paused session kept its VM until the
  idle teardown; the implicit start through `workvm_exec` showed no countdown.

## Decision

### 1. Operation `test.run`
- Params `{kind: "lint"|"format"|"unit"|"integration"|"security"|"custom", command, cwd?, timeout_seconds?, size?}`:
  `command` 1–65536 characters (run as `bash -lc` as root, like `workvm_exec`), `cwd` absolute
  (default `/workspace`), `timeout_seconds` 1–86400 (default 3600), `size` `standard|large|xlarge` (default
  `standard`, capped by `WORKVM_MAX_SIZE`).
  No fixed templates: the session writes the command it needs (E-11); `kind`
  labels the run for people and lists.
- Result `{run_id, state: "passed"|"failed"|"error"|"timed_out"|"cancelled", exit_code, duration_ms, ready_ms,
  summary, log, tail, reason}`: `passed` = exit code 0, `failed` = another exit code, `timed_out` = the time limit
  ended it, `cancelled` = it was ended (credit used up), `error` = the platform could not run it (start, transfer,
  restart).
  `summary` `{passed, failed, skipped, errors}` (each an integer or null) when the output has a line the
  runner recognises (pytest, vitest/jest, go test, cargo test, mocha, ESLint/ruff problem counts), else null.
  `log`
  `{object_id, bytes, stored_bytes, truncated}` names the complete output as an encrypted object (§3), `tail` the
  last ≤ 8192 characters, `reason` a closed code for `error`/`cancelled`.
- The operation succeeds whenever the command started (also when tests are red); it fails only when nothing ran
  (`workvm_unavailable`, `credit_exhausted`, `limit_exceeded`, `timeout` of the capacity queue, `upstream_error` when
  the workspace cannot be read or the VM does not start – retryable).
  A workspace above the export limit (512 MiB, 100000 entries) is `limit_exceeded` and not tried again, because the same files stay too large (2026-12-28).
  A failed transfer or a VM that stops answering
  after the VM started ends the run `error` (`transfer_failed`, `start_failed`, `vm_lost`).
- Dedupe (§11): the hub does not dedupe (`dedupe: false`, like `workvm.request`), because only the runner knows the
  state of the workspace.
  The runner joins a request to a run of the **same session** that is still running with the
  same `kind`, `command`, `cwd`, `size`, `timeout_seconds` and the same workspace digest (SHA-256 over the export
  manifest's paths and hashes) while it is queued, starting or running: both operations get the same `run_id` and
  result.
  A finished run is never joined; asking again runs again.
- Harness: tests, lint and formatting go through `test.run`; everything else keeps running in the work VM, which stays
  unrestricted (E-08).
  `workvm_exec` refuses nothing.

### 2. A fresh VM per run
- A run VM is a row of `runner.workvm` with scope `run` (migration): it takes a slot, RAM, disk and the warm pool like
  a work VM, waits in the same FIFO queue, has the same outside boundary (no credential, host filter, egress through
  the device's Cloudflare client, fail-closed; including the known limit of the per-account filter, 13-work-vm.md
  §6.6, which the operator accepted on 2026-11-24), is sampled by monitoring as a work VM of its session (device → VM
  → session) and is billed (§4).
  Run VMs count against the organization and owner VM limits, not against the per-task
  limit (a task's work VMs would otherwise block its tests; the device's capacity bounds them).
- **Workspace transfer: mirror, not image.**
  The session workspace (the guest export, as `workvm_sync to_vm` sends
  it) is pushed into `/workspace` of a fresh pool clone.
  Cloning the work VM would need it stopped (it runs the
  session's services, E-08) or a copy of its whole disk (tens of GiB); the mirror is the state the session commits
  and reproducible.
  Files changed only inside the work VM come along after `workvm_sync from_vm` (the harness says
  so).
  Dependencies are installed by the command itself (`npm ci && npm test`) – the image carries the toolchains.
  A
  dependency cache across runs is a later optimisation (E-25); the start time is measured (`ready_ms`, log line
  `runner.testrun ready`).
- **Time limit on the runner's clock**: the runner polls the job every 5 s and kills it (`KILL`) when
  `timeout_seconds` passed (`timed_out`); `RuntimeMaxSec` in the VM is only a second bound (a VM root could change it).
- **Always torn down**: the executor reads the tail, stores the log (at most 300 s) and deletes the VM in a `finally`
  shielded from cancellation (end, error, time limit, cancel).
  A failed Lima deletion keeps the row `deleting` (the
  slot is not given back) and the daemon task's sweep deletes it again every minute, together with own `wvm-`
  instances without a row.
  After a restart the work VM reconciliation deletes every live VM (reason `restart`); the
  run reconciliation marks every run still `running` as `error` (reason `restart`) and writes its final event.
  The
  pipeline fails the operation found `executing` (`timeout`, retryable) as before: a run is never executed twice.
  Changed by [ADR-3021](3021-a-restart-never-throws-away-a-test-run.md): the next process takes the run up again, and a lost one is started again.
- **Cancellation**: a session that ends (`session_ended`) or a task that closes (`task_closed`) ends its runs
  `cancelled` within one poll; credit used up ends them `cancelled` (`credit_exhausted`).
  Stopping a single run by a
  person is not built (the person stops the session).
- Teardown reasons (migration): `run_ended`, `credit_exhausted`, `session_paused`.

### 3. Logs are kept encrypted (reuse of the context objects, ADR-072)
*Withdrawn for new output by the addendum of 2026-12-12 at the end of this ADR: the hub stores no full log; this section describes the logs stored before.*
- The complete output of a run is read from the VM before the teardown (raw bytes, pieces of 1 MiB) and stored as an
  object of kind `log` in the context object store: chunks of at most 256 KiB **uncompressed** output under labels of
  their own (`k_log` with info `run-log\0`, AAD `run-log-chunk\0`, signature label `run-log\0`), and a manifest that
  names `kind: "log"`, `ref` (the run or job ID), `bytes` and `stored` (04-crypto.md §4.12).
  A log can therefore never
  pass for a context checkpoint or the reverse (review finding: the shared labels would have let a hub offer run output
  as a checkpoint), and a reader checks `ref` against the encrypted event that named the log (no swap of two logs of a
  session).
  Uncompressed fixed-size chunks let a reader fetch any window.
- Quota as setting: `AGENT_RUNNER_LOG_MAX_MIB` (default 256) per log; a longer output keeps its last part
  (`truncated`).
  At the hub, logs have their own organization quota `AGENT_HUB_LOG_ORG_BYTES` (default 100 GiB, so they
  never crowd out the checkpoints a resume needs) and `AGENT_HUB_LOG_KEEP` (default 500) complete logs per task;
  context listing, pruning, the device state's `context`, the device downloads and the runner's restore candidates see
  only kind `context`.
- Upload: the runner's existing upload loop (`contexts/checkpoint.py`), with `kind: "log"` in the chunk body; a log may
  belong to a subagent session.
  A log the hub expired is uploaded again under the same ID (its manifest stays valid);
  a log leaves the runner's cache once the hub holds it or refused it for good and is never evicted before.
- Reading: `GET /v1/tasks/{task}/logs/{object}` (manifest, signature, times) and `.../chunks/{index}` (`{ct}`) for
  every reader of the task (`task:read`, read log `read.task.log` / `read.task.log.chunk`); the browser and
  `agent-platform test log` open the chunks with the workgroup key.
  The hub never sees plaintext.
- **Work VM commands too**: when a `workvm_exec`/`workvm_browse` job ends with more output than its event keeps
  (64 KiB), the runner stores the full output as a `log` object in the background and the final `workvm.run` event
  names it (`log`); the teardown of its VM waits for pending captures (at most 300 s).
  Since the ADR-111 addendum of
  2026-12-12 the `workvm.run` event keeps no output at all, and a job's output is captured as a log once it is longer
  than `RUN_OUTPUT_LIMIT` (8 KiB, `agent_runner.workvm.manager`).
  Since [ADR-3022](3022-what-the-hub-stops-keeping.md) a work VM command writes no event and no log; test runs are unchanged.

### 4. Billing, credit and paused sessions
- `workvm/billing_vms.py:VMS` gives every `running` work VM and run VM to the meter of ADR-062 (`vm_kind` `work`, the
  VM's size), on platform devices only (the meter's rule).
  A task VM is split evenly between the task's sessions in a
  holding state (never `suspended`), like a workgroup VM; when none holds it its requester bears it.
  A session VM and a
  run VM belong to their session.
  The meter's tick (5 s) bounds the precision at both ends of a VM, as for session VMs
  (an open point of the meter, not changed here).
- Credit used up (an exhausted organization on a platform device): `workvm.request`, an implicit request, a restart of
  a stopped VM and `test.run` fail `credit_exhausted` with a clear message; a running run is killed and ends
  `cancelled` (`credit_exhausted`); the reconcile step `workvm` stops the organization's running work VMs at once.
- **One rule for paused sessions**: when the guest reports a session `suspended`, the VMs it works in are stopped
  (`limactl stop`, state `stopped`: no RAM, no runtime billed) – the task VM only when no other session of the task
  is active – unless a job still runs in it (review: a long build a session waits for must not be killed by its idle
  suspension; the idle pass decides as before).
  The credit stop is immediate (above).
  A stopped VM is deleted after
  `WORKVM_IDLE_SECONDS`; a call or request of the resumed session starts it again (its disk keeps what was
  installed), or deletes it and gets a new one when its RAM does not fit.
  A waiting request gets the slot of the
  oldest stopped VM.
  Run VMs are never stopped.

### 5. End of life and visibility
- Closing a task: the hub marks the task's sessions in the device state with `task_closed: true`; the reconcile step
  `workvm` deletes every VM of the task (task, session and run VMs) at once with reason `task_closed` and cancels its
  runs.
  When the hub's stop hint ends a session of the task first, its VMs go at once with the session (reason
  `task_closed` when the runner already knows the task is closed, else `session_ended`).
- Implicit start: `workvm_exec`/`workvm_browse` without a VM write `workvm.state` `starting` first, so the panel shows
  the countdown as for `workvm.request`.
  Since [ADR-3022](3022-what-the-hub-stops-keeping.md) this event is not written; the panel shows the measured work VMs.
- Event `test.run` (scope `wg`, author the device): written when a run starts (`running`) and when it ends, with the
  result fields plus `operation_id`, `kind`, `command` (≤ 4096 characters), `cwd`, `size`, `started_at`, `ended_at`.
  Web: chat card "Tests: 3 failed – open log", the operation card, a windowed log viewer with download (the list of
  the session's runs in the work VM panel is gone since [ADR-642](642-every-view-in-one-place.md), 2026-12-04: the
  session's chat lists them).
  `agent-platform test list|show|log`.

## Consequences
- The hub learns no content: run results and logs are encrypted; the hub stores the operation record, sealed chunks
  and the sizes it needs for quotas.
- A run costs the VM start plus the dependency installation of the command; measured, not hidden (A9).
- The hub sees sizes and counts of logs and runs (metadata it needs for quotas), never content; operation records
  carry only the encrypted result.
- Out of scope: stopping a single run by a person, a dependency cache across runs, browser VMs with live picture (KOR-44), restart of temporary VMs after
  a device failure (KOR-58), roles that use `test.run` (KOR-51).

## Addendum (2026-12-12): the hub stores no full log

Owner decision of 2026-12-12, binding, verbatim: "agent hub soll keine code kopieren speichern, das macht git".
The complete output of a command often holds file contents (`cat`, `git diff`, compiler and test output), so a full log is a copy of code in the sense of that decision, also encrypted.
Section 3 is withdrawn for new output; what the hub stored before stays (rule E-66: the hub deletes nothing).
Since the owner's decision of 2026-12-15 the operator may delete those logs by hand: the classes `log-stored` and `log-archive` of `agent-hub storage-cleanup` take the logs taken before 2026-12-13 of tasks no session works on, with their archived chunks ([ADR-111](111-bounded-hub-storage.md), second addendum 2026-12-15).

Owner decision of 2026-12-14 on the full logs, verbatim: „nein, der hub speichert alles was der hub bekommt, nicht was local passiert".
What happens locally on a device or in a work VM - the full output of a test run, a CI check or a job - is not copied into the hub.
What the hub does receive it stores.
So this addendum rests on both decisions; the question whether full logs are still stored in the hub is settled and no open point any more.

- **No log object any more.**
  The runner seals and uploads no output: test runs, work VM jobs, jobs on a dedicated Mac and CI checks write no object of kind `log` (`agent_runner/contexts/logs.py` is gone).
  A log an older runner sealed into its cache is never sent (`Checkpointer.upload` ends it `refused`, `upload_skipped code=log_not_kept`).
  The hub takes no chunk of kind `log` (`400 request_invalid` at `/kind`), no chunk for a log upload that began before (`409 id_conflict`) and completes none (`400 request_invalid` at `/kind`); it prunes no log at a commit.
- **The log reference keeps the metadata.**
  A result's `log` is `{bytes, kept}` (`contracts/ops/objects.json#/$defs/log_ref`): `bytes` the full length of the output, `kept` where the complete output stays - `machine` for a work VM job or a job on a Mac (the output file of the job helper in that VM or on that Mac while it lives;
  `workvm_output` with an offset reads it) or `nowhere` for a `test.run` and a CI check (their VM goes with them).
  The exit code, the duration, the summary counts and the run's `tail` (its last 8192 characters, as before; a job keeps the head and tail of its event, `RUN_OUTPUT_LIMIT`) stay in the result.
  `null` without output, as before.
  The form `{object_id, bytes, stored_bytes, truncated}` names a log stored before 2026-12-12.
- **Where the full log is.**
  Not at the hub.
  A work VM job: in its work VM while that VM lives.
  A job on a Mac: on the Mac until it is released and erased.
  A `test.run`: nowhere after the run - its VM is deleted at the end of the run, the host mirror of the output (`LOG_MAX_MIB`, the last part) lives only for the tail and goes with the run's scratch directory.
  A CI check of the platform: nowhere after the check, for the same reason; GitHub gets no output either (as before).
  A check of GitHub Actions keeps its log at GitHub, as before.
- **What a person can no longer see.**
  The complete output of a test run or a CI check that ended after the update: "Open log" of the chat card and of the CI page, the log viewer and its download, and `agent-platform test log` show "full log not kept by the hub" (with the size and where it is kept) instead of the output.
  A person sees the counts and the size; the tail of a test run reaches only the session with the operation's answer.
  The complete output of a work VM job is read in the session with `workvm_output` while its VM lives, no longer from the task page after the VM is gone.
  Logs stored before stay readable as before.
  A log the operator deleted with the class `log-stored` is no longer readable; its run's event stays.
- `AGENT_HUB_LOG_KEEP`, `AGENT_HUB_LOG_ORG_BYTES` and `AGENT_HUB_LOG_MAX_OBJECT_BYTES` bound nothing any more (the device
  state still names `log_max_object_bytes` for older runners); `AGENT_RUNNER_LOG_MAX_MIB` bounds only the host mirror
  of a run's output.

## Clarification (2026-12-16): the failure tail of a red CI check

Owner decision of 2026-12-16, in the owner's words (option A of the question put to the owner):

> Keep, per CI job, only the failed step, its exit code and the last 8 KiB of that step's output, secrets masked, encrypted with the workgroup key inside the CI report the hub already stores; readable by the same people as the CI tab, via the task tool, the new CLI command and the CI tab.
> The ADR-080 rule (no full logs on the hub) stays; record this decision as a clarification there.

The rule of the addendum above stays: the hub stores no full log, of a CI check, a `test.run` or a job.
Before this clarification a red check of the platform's own CI could be diagnosed by nobody, since its output went with its VM and no agent could run its command in the CI VM again.

- **What is kept.**
  A check of `.agent/ci.json` is one step, its one command, so the step that failed is the check itself (its name in the event).
  A check that ends `failed`, `timed_out` or `error` with a job carries `tail` in its final `ci.check` event: the last 8 KiB (8192 bytes of UTF-8) of its output.
  A check that passed or was cancelled carries none, nor does a check without output.
- **Secrets are masked by the runner before it seals the event** (`agent_runner.ci.tail`): private key blocks, the token forms of GitHub, GitLab, Slack and AWS, `sk-`/`rk-` keys, JSON Web Tokens, the password of a URL, bearer and basic credentials and the value of an assignment whose name says it holds a secret become `[masked]`.
  A check gets no credential from the platform, so these are secrets a repository or its tools print.
  The masking runs over the whole text read before the tail is cut.
- **Where it is.**
  Only in the `ci.check` event the hub already stores, sealed with the workgroup key like the rest of the event; the hub cannot read it.
  The commit status, the `ci.job` audit row and the CI controller's answer carry no output.
- **Who reads it.**
  The same people as the task's tab CI: the tab shows it under the check ("Why it failed"), `agent-platform task ci --log` (or `--job`) prints it, and a session of the task reads it with `get_task` and `ci` (its runner asks `GET /v1/device/tasks/{task}/ci` and opens the events itself).
- **The audit names it.**
  The `ended` row of `ci.job` carries `check_id`, the check whose event holds the tail (its log reference), and its `job_id`.

## Addendum (2026-12-29): the device keeps the log of a CI check, and the hub hands its pages on

The owner's rule [E-102](../KONZEPT.md#e-102) asks that a run of the platform's CI is read like a run on github.com, where a person reads the whole log.
The tail of 8 KiB does not show it: a command that prints its cause before a long summary ends red without its cause in the event.

- **The hub still stores no full log**, sealed or not; both owner decisions above stay as they are.
- **The device that ran the check keeps its output** (`agent_runner.ci.logs`): the last 16 MiB, masked as a whole like the tail, sealed with the key of the check's task.
  A log goes after 14 days, or earlier when all logs of the device together exceed 1 GiB, the oldest first.
  The wipe of the task destroys its key and with it the log ([ADR-776](776-a-closed-task-leaves-nothing-on-the-runner.md)).
  The log reference of the event stays `{bytes, kept: "nowhere"}`: the unmasked, complete output is nowhere.
- **A reader gets it page by page through the hub's memory** (`agent_hub.cilogs`), as the laptop bridge's answer passes ([ADR-904](904-hosted-session-with-the-owners-full-capabilities.md)).
  The first read asks the online devices of the workgroup and answers at once; the reader asks again until the page is there.
  The device seals a page of at most 40 KiB under the workgroup key and signs it; the hub holds it for a minute and cannot read it.
- **Who reads it.**
  The people and sessions that read the tail: `agent-platform task ci-log`, and `get_task` with `ci_log` for a session.
  The reader refuses a page whose signed header names another task.
- **What it does not give.**
  A log of a check that ended before this addendum, of a device that is offline or gone, or beyond the bounds above cannot be read; the answer says which.
