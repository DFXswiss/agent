# Runner logic inventory: additions for device code develop changed up to 35e617f

Every hunk of the diff 57c8c4a..35e617f of the device packages (`src/agent_runner`, `src/agent_guest`, and of `src/agent_cli` the one changed file `pr_lifecycle.py`, which is on no device path) was read:
124 files of the runner and the guest from eleven pull requests, by three sessions, one per group. #674 (ADR-631 step 5) hands a `test.run` or a CI check of a device short of room to a device the hub names (the new package `handover/`):
the source device itself decides whether to offer a run or hand a check, holds back a refused size, takes a check back, keeps lost handovers and ends a handed run by its own deadline (EA-01 to EA-04). #776 wipes every trace of a closed task (`taskwipe/`, `taskkeys.py`, `taskseal.py`, `sealfile.py`, the guest's `purge`):
the device finds closed tasks by sweeping the hub and schedules, holds and retries the wipe itself (EA-05, EA-06); the sealing is crypto. #871 (ADR-871) brings the approval gate, which judges pull requests by a policy file shipped with the release and by the A38 guard's own code, which it now calls on the device (the legacy modules `agent_cli.a38_guard`, `pr_guard_config` and `a38`,
and the six modules of `a38_job_adapters` whose config parsers `a38.load_policy` runs, join the device scope of ADR-820 section 1), runs where an operator setting says,
and schedules itself (EB-01 to EB-03). #806 (ADR-538 P1) puts only a byte copy of the hub's central-certificate check on the device. #775 and #874 relay `loki.query` to the hub after the device checked the rule of the permitted provider families and the time range itself, which the hub repeats (EB-04, EB-05),
keep a task that read logs on the permitted provider families by a local mark and a claim at the hub (EB-06),
and retry an unanswered claim (EB-07). #859 lets `github.merge_base` update the task's own fork branch (GA-52). #835 and #836 bring voice messages to the Telegram bridge, with an offline transcription in the guest (`agent_guest/transcribe.py`, `agent_guest/ogg.py`, `telegram/media.py`):
the length bound, the transcription's time and CPU share, the hand-over's hold and budget and the guest's transcript cache are decisions (EC-01 to EC-04). #868 changes no device code, #825 only a contract note.
Line numbers refer to 35e617f, except those in modules the pull request of the ADR-072 addendum of 2026-12-12 changed, which refer to its head (see the inventory's status line).

## Modules

`src/agent_runner/taskwipe/__init__.py` | none - package docstring only
`src/agent_runner/taskwipe/guest.py` | EA-06
`src/agent_runner/taskwipe/hubstate.py` | EA-05
`src/agent_runner/taskwipe/reconcile.py` | EA-05
`src/agent_runner/taskwipe/wipe.py` | EA-05, EA-06
`src/agent_runner/taskkeys.py` | none - per-task key for crypto-shredding at rest (crypto)
`src/agent_runner/taskseal.py` | none - seals event copies with the task key; the outbox tag is a digest (crypto, format)
`src/agent_runner/sealfile.py` | none - sealed scratch file format (crypto, format)
`src/agent_guest/control_routes/purge.py` | none - carries out the runner's `purge` of an ended session; `503` while journal records are not acknowledged protects data the runner still needs
`src/agent_runner/crypto/central.py` | none - crypto: byte copy of the hub's central-certificate check (ADR-538 P1), no caller on the device
`src/agent_runner/github/approval_gate.py` | EB-01, EB-02, EB-03
`src/agent_runner/github/approval_policy.py` | EB-01, EB-02
`src/agent_cli/a38_guard.py` | EB-01
`src/agent_cli/a38.py` | EB-01
`src/agent_cli/pr_guard_config.py` | EB-01
`src/agent_cli/a38_job_adapters/__init__.py` | none - format: the names of the job adapters
`src/agent_cli/a38_job_adapters/commands.py` | none - format: validates the config of a commands job
`src/agent_cli/a38_job_adapters/compose.py` | none - format: validates the config of a compose job
`src/agent_cli/a38_job_adapters/http_smoke.py` | none - format: validates the config of an HTTP smoke job
`src/agent_cli/a38_job_adapters/immutable.py` | none - format: validates the config of an immutable job
`src/agent_cli/a38_job_adapters/common.py` | EB-01
`src/agent_runner/loki/__init__.py` | none - package docstring only
`src/agent_runner/loki/access.py` | EB-04
`src/agent_runner/loki/claims.py` | EB-06
`src/agent_runner/loki/executors.py` | EB-04
`src/agent_runner/loki/op_prechecks.py` | EB-04
`src/agent_runner/loki/reads.py` | EB-04, EB-06
`src/agent_runner/loki/window.py` | EB-05
`src/agent_runner/queries/refetch.py` | CT-39
`src/agent_runner/reviews/gate_facts.py` | GA-47, MI-33
`src/agent_guest/transcribe.py` | EC-01, EC-02
`src/agent_guest/ogg.py` | none - format: an Ogg page parser that reads the audio's length; `MAX_CRC_CANDIDATES` only bounds its CPU
`src/agent_runner/telegram/media.py` | EC-01, TG-06
`src/agent_runner/telegram/inbound.py` | EC-03
`src/agent_runner/telegram/bridge.py` | EC-03
`src/agent_guest/orchestrator.py` | EC-04
`src/agent_runner/sessions/start.py` | EB-07
`src/agent_runner/model/access.py` | EB-06
`src/agent_runner/model/policy.py` | EB-06
`src/agent_runner/ci/area.py` | EA-03
`src/agent_runner/operations/pipeline.py` | EA-02

## Items

### EA-01  The device decides itself whether a `test.run` is handed to another device
- where: `src/agent_runner/handover/runs.py` `copy_for` (131), `_copy` (152-166); `src/agent_runner/operations/pipeline.py` `Pipeline._copy` (967), the registration (`workspace_copy`, 950-953)
- names: `agent_runner.handover.runs:copy_for`, `agent_runner.handover.runs:_copy`
- kind: admit, measure-decide, choose
- decides: that a `test.run` that passed its checks is offered for handover only while the hub sends `capacity_move` and the device's own admission (`WorkVms.can_start`, WV-10) would not start the VM now at the size the device chose (`TestRuns.choose`, WV-03); otherwise, or on any failure of export, pack, key or upload, the run stays here;
  the hub picks a target only for a run whose registration carries `workspace_copy`.
- inputs: the hub's `capacity_move`, the device's free memory and disk (WV-10), the resource declaration in the exported workspace, local failures.
- hub knows today: the handovers that were offered (`workspace_copy {object_id, memory_mib}`) and its own target; not the runs the device kept because its admission said yes or because the upload failed.
- two devices differ: with the same run, a device that has just enough room keeps it and queues it locally, a device a little shorter hands it away, and a device whose upload fails keeps it in silence.
- verdict: moves
- why: where a run executes is placement: the hub owns the work VM queue and sizes (WP-03) and one load score (WP-LOAD); the device reports its room, uploads the copy when told and runs where it is named.
- adr538: none
- risk: medium

### EA-02  How long the source waits for a handed run's result, how often it pulls, and how it ends a lost run
- where: `src/agent_runner/operations/pipeline.py` `REMOTE_PULL_S` (220), `HUB_ENDED` (222), `Pipeline._remote` (1313-1369), the branch in `_advance` (504); `src/agent_runner/handover/runs.py` `REMOTE_SLACK_S` (47), `LOST` (50), `wait_limit` (91)
- names: `agent_runner.operations.pipeline:REMOTE_PULL_S`, `agent_runner.operations.pipeline:Pipeline._remote`, `agent_runner.handover.runs:REMOTE_SLACK_S`, `agent_runner.handover.runs:wait_limit`
- kind: threshold, schedule
- decides: that a handed run waits for the target's `operation.result` for its time limit plus 7200 s and then ends `failed` (`timeout`, retryable) with `LOST`; that the device pulls the inbox at most every 30 s meanwhile; and that a run the hub lists as ended without a result is mapped to `timeout` or the hub's code with this device's message.
- inputs: the operation's parameters, the device's clock, `handed_runs_out` of the desired state, the inbox.
- hub knows today: the handover, the target, its own expiry (`ACCEPTED_LIMIT`) and the final state it lists; not the device's deadline.
- two devices differ: the deadline runs on the source's clock from its own `requested_at`, so after a restart or clock skew the same run is declared lost at different times, and a hub that ends it later sees two outcomes.
- verdict: moves
- why: the hub booked the handover and already lists its end; it ends a lost run itself and sends the deadline as a field of the operation (WP-08); the device takes the result the hub lists.
- adr538: none
- risk: low

### EA-03  The CI area hands a check over by its own admission, holds a refused size back and takes a check back
- where: `src/agent_runner/ci/area.py` `DEFERRED` (161), `DEFER_S` (163), `Area._held` (487), `Area._check` (550), `Area._hand` (579-635), `Area._resume` (637), `Area.result` (644-663), `Area.cancel` (665); `src/agent_runner/ci/controller.py` (946-948)
- names: `agent_runner.ci.area:DEFER_S`, `agent_runner.ci.area:Area._hand`, `agent_runner.ci.area:Area._held`, `agent_runner.ci.area:Area._resume`
- kind: admit, measure-decide, threshold, local-state, choose
- decides: that a check is handed only when `can_start` says no for its size and the hub sends `capacity_move`, never when its owner's session is not in this device's `runner.session`; that after the hub refuses, the size counts as not fitting for 300 s unless the hint `handover_room` comes on again;
  and that a check that is `gone` without `started_at` is taken back and starts here once `can_start` holds.
- inputs: the device's admission (WV-10), the hub's `handover_room` and `capacity_move`, the local session rows, the device's clock, the hint epoch in memory.
- hub knows today: the room requests and the handovers; not the checks the device kept or held back, nor the back-off.
- two devices differ: each pool device holds back its own sizes on its own clock; a check of a session that moved is handed from one device and never from another; after a restart the back-off is gone.
- verdict: moves
- why: in WP-20 the central side holds the open heads and hands a device single jobs; once it places each check, no device decides whether to hand one away, holds back a size or takes one back.
- adr538: none
- risk: medium

### EA-04  The source keeps handovers whose answer was lost, and gives them up on its own clock
- where: `src/agent_runner/handover/ci.py` `KEPT_S` (75), `UNASKED_S` (81), `GIVEN_UP` (72), `Kept` (122), `CiHandover.repeat` (182), `CiHandover._send` (193), `CiHandover.waiting` (239), `CiHandover.room` (296), `CiHandover._resend_cancels` (324), `CiHandover._list_kept` (372-396)
- names: `agent_runner.handover.ci:KEPT_S`, `agent_runner.handover.ci:UNASKED_S`, `agent_runner.handover.ci:CiHandover._list_kept`, `agent_runner.handover.ci:CiHandover.repeat`, `agent_runner.handover.ci:CiHandover.waiting`, `agent_runner.handover.ci:CiHandover.room`
- kind: local-state, threshold, retry-policy
- decides: that a handover whose answer was lost is kept in memory per check key, sent again by the next `check`, and counted as fitting meanwhile; that it is dropped when a device state received 3600 s after the last lost send does not list it; that once listed open it is cancelled `superseded` when no `check` of its key came for 600 s; that a repeat refused with `4xx` is cancelled;
  and that every forwarded cancel is sent again on each reconcile until the hub takes it.
- inputs: the hub's answers and `ci_handovers_out`, the device's monotonic clock, memory.
- hub knows today: every booking and its state; not which ones the device considers lost, kept or given up.
- two devices differ: the state lives in memory only, so after a restart a booking whose answer was lost is unknown here, and each device drops on its own clock.
- verdict: removed
- why: when the central side of WP-20 hands each check to a device, no source device holds a handover; the booking, its repeat and its end live in one place.
- adr538: none
- risk: low

### EA-05  The device finds closed tasks itself by sweeping the hub, and takes a `404` as an order to wipe
- where: `src/agent_runner/taskwipe/wipe.py` `SWEEP_S` (177), `SWEEP_BATCH` (179), `HELD` (181), `Wiper.note` (737), `Wiper.sweep` (780-814), `Wiper.naming` (824); `src/agent_runner/taskwipe/hubstate.py` `task_state` (21-32); `src/agent_runner/taskwipe/reconcile.py` `step` (70)
- names: `agent_runner.taskwipe.wipe:SWEEP_S`, `agent_runner.taskwipe.wipe:SWEEP_BATCH`, `agent_runner.taskwipe.wipe:Wiper.sweep`, `agent_runner.taskwipe.wipe:Wiper.naming`, `agent_runner.taskwipe.hubstate:task_state`
- kind: schedule, local-state, policy-check
- decides: that every 600 s the device asks the hub about up to 20 tasks it holds rows or keys of that the desired state does not list, in turn by task ID; that `closed`, and also `gone` (a `404`), records the task for an irreversible wipe; and that a task learned closed and no longer named is asked about again before each audit.
- inputs: the device's own tables (`HELD`) and key files, the desired state's sessions, the hub's answer, the daemon's clock and cursor.
- hub knows today: every task's state and the device's assignments; not which tasks the device still holds, nor when it learns a close.
- two devices differ: a device holding many tasks learns a close up to `n/20 x 600 s` later than one holding few; each daemon's cursor and clock start fresh at a restart.
- verdict: moves
- why: the hub knows which tasks are closed and which workgroups a device left; it lists the tasks to wipe in the device's desired state, as `task_closed` already does for listed sessions, and the device carries the wipe out.
- adr538: P1 (the desired state carries the tasks to wipe)
- risk: medium

### EA-06  The schedule of a wipe: how often it waits, when a hold fails, and how failures retry
- where: `src/agent_runner/taskwipe/wipe.py` `WAIT_S` (151), `RETRY_S` (153), `RETRY_MAX_S` (154), `HOLD_MAX_S` (155), `retry_delay` (691), `Wiper.attempt` (838-876), `Wiper._wait` (944), `Wiper._fail` (953); `src/agent_runner/taskwipe/guest.py` `purge` (41)
- names: `agent_runner.taskwipe.wipe:WAIT_S`, `agent_runner.taskwipe.wipe:RETRY_S`, `agent_runner.taskwipe.wipe:RETRY_MAX_S`, `agent_runner.taskwipe.wipe:HOLD_MAX_S`, `agent_runner.taskwipe.wipe:retry_delay`, `agent_runner.taskwipe.wipe:GATES`
- kind: retry-policy, threshold, schedule
- decides: that a waiting wipe checks its preconditions every 30 s; that a precondition still holding 86 400 s after the close counts as a failed attempt (`held_<gate>`); that a failed attempt waits `30 s x 2^(attempts-1)`, at most 3600 s, and is retried forever; and that the audit is written only on the first failure and on each new reason.
  Since #5835 the gate `upload` also holds the wipe while the archive of an ended subagent is not uploaded or was refused, and only a newer committed archive of the same subagent stands for a refused one; a committed checkpoint of the main session does not.
- inputs: the wipe row (`closed_at`, `attempts`, `reason`), the device's clock, the gates, the guests' purge answers.
- hub knows today: the audits `runner.task_wiped` (`ok`, or `failed` with a reason); not the waits nor the schedule.
- two devices differ: the hold counts from the time each device first saw the task closed, so the same task fails `held_*` at different times on different devices.
- verdict: moves
- why: the gates stay (they read the device's own unfinished work, and a wipe never deletes the only copy); the hold and the retry schedule are policy and come as fields of the wipe order of EA-05.
- adr538: none
- risk: low

### EB-01  The approval gate judges every open pull request of a served repository by a policy file shipped with the device release
- where: `src/agent_runner/github/approval_gate.py` `evaluate` (179), `waived` (294), `current_pull` (321), `reviews_sync` (345), `assess_sync` (410), `read_facts` (504), `publish` (691), `withdraw` (714), `withdraw_repo` (728), `release` (743), `judge` (781), `rule_of` (817), `apps` (844), `app_for` (867);
  `src/agent_runner/github/approval_policy.py` `Rule.head_allowed` (88), `Policy.serves` (133), `load` (235), `override` (259); `src/agent_runner/github/approval-policy.json`;
  the A38 guard's assessment it calls: `src/agent_cli/a38_guard.py` `assess_pull`, `collect_comments`, `fetch_pull`, `resolve_trusted_guard_config`, `select_gate_report` (3441), `choose_author_report` (684), `check_workflows_against_policy` (2146), `load_base_policy` (2995), `_active_policy` (3422); `src/agent_cli/a38.py` `load_policy` (296), `verify_report`, `MAX_TIMEOUT_S` (77);
  `src/agent_cli/pr_guard_config.py` `one_review_for`
- names: `agent_runner.github.approval_gate:evaluate`, `agent_runner.github.approval_gate:waived`, `agent_runner.github.approval_gate:current_pull`, `agent_runner.github.approval_gate:judge`, `agent_runner.github.approval_gate:release`, `agent_runner.github.approval_gate:withdraw`, `agent_runner.github.approval_gate:withdraw_repo`, `agent_runner.github.approval_gate:rule_of`,
  `agent_runner.github.approval_gate:app_for`, `agent_runner.github.approval_policy:Rule.head_allowed`, `agent_runner.github.approval_policy:Policy.serves`, `agent_runner.github.approval_policy:override`, `agent_cli.a38_guard:select_gate_report`, `agent_cli.a38_guard:choose_author_report`, `agent_cli.a38_guard:check_workflows_against_policy`, `agent_cli.a38_guard:load_base_policy`,
  `agent_cli.a38:load_policy`
- kind: policy-check, admit, choose
- decides: whether a pull request gets the `agent/approval` check run `success` (open, no draft, a policy base, a head the release rule allows, no change under `.github/workflows/` or `.github/actions/`, no shared head, `mergeable` true, every required check present and green, the A38 review rule passed or waived by the owner's line;
  for an `a38.inline` repository the guard's own assessment, judged against the tip of the base branch with a report on the tip or the recorded base and the ancestry of covering reviews after the merge base); when a success is withdrawn; when held fork runs are approved; how far a repository's override may narrow the rule; and which App record acts.
- inputs: `approval-policy.json` of this release, the override on the repository's default branch, the GitHub facts of the pull request, the legacy A38 guard code, the organization App records this device holds.
- hub knows today: nothing; no hub code reads the policy or the verdicts, which appear only as GitHub check runs.
- two devices differ: two runner releases ship two policies, so they publish different verdicts on the same head; a device holding other App records skips an owner (`no_app`).
- verdict: moves
- why: who may merge into which base is the platform's central approval policy (ADR-871, "only approval authority"); it belongs in one place as a versioned hub setting, evaluated by the central side (the hub with the central executor's GitHub reads, ADR-538 P4), never as a file inside a device release.
- adr538: P4
- risk: high

### EB-02  Where the approval gate runs: the operator's setting on a platform device, and the environment taken from the hub URL
- where: `src/agent_runner/github/approval_gate.py` `placed` (1004), `run` (1011); `src/agent_runner/github/approval_policy.py` `environment_of` (292), `Policy.enabled` (129); `src/agent_runner/config.py` `APPROVAL_GATE` (78, 302, 444-448, 626); `src/agent_runner/github/tasks.py` `TaskSpec("github_approval_gate")` (49)
- names: `agent_runner.github.approval_gate:placed`, `agent_runner.github.approval_gate:run`, `agent_runner.github.approval_policy:environment_of`, `agent_runner.github.approval_policy:Policy.enabled`, setting `APPROVAL_GATE`
- kind: elect, local-state, choose
- decides: that this device runs the gate when its operator set `APPROVAL_GATE=on` on a platform device (refused on an organization's device); that the environment is `dev` or `stg` by a `dev-` or `stg-` prefix of the hub host's first label and `prd` otherwise, an IP or `localhost` hub never running it; and that the policy's switch for that environment turns the gate on or off.
- inputs: the device's environment file, its device kind, the host name of the hub URL.
- hub knows today: nothing of which device runs the gate; the central certificate of #806 exists but is not consulted.
- two devices differ: two devices with the setting on both judge and publish on the same repositories, each from its own memory, so duplicate and conflicting check runs follow; a hub host such as `dev.example` counts as `prd`.
- verdict: moves
- why: an election (ADR-820 section 4): the hub names the one executor through the central certificate and desired-state flag of ADR-538 P1 (#806), not an operator switch with a host-name heuristic.
- adr538: P1, P4
- risk: high

### EB-03  When the approval gate judges, and what its daemon remembers
- where: `src/agent_runner/github/approval_gate.py` `SWEEP_S` (86), `REJUDGE_S` (88), `EVENT_MIN_S` (90), `QUIET_S` (92), `Gate` (617), `wake` (654), `targets_of` (875), `_swept` (902), `pause` (994), `run` (1030-1037)
- names: `agent_runner.github.approval_gate:SWEEP_S`, `agent_runner.github.approval_gate:REJUDGE_S`, `agent_runner.github.approval_gate:EVENT_MIN_S`, `agent_runner.github.approval_gate:QUIET_S`, `agent_runner.github.approval_gate:wake`, `agent_runner.github.approval_gate:targets_of`, `agent_runner.github.approval_gate:_swept`, `agent_runner.github.approval_gate:pause`,
  `agent_runner.github.approval_gate:Gate`
- kind: schedule, threshold, local-state
- decides: that a round runs 10 s after the first event of a burst; that a `check_suite` event on a commit the gate published on less than 60 s ago waits until that window ends; that a sweep runs every 600 s only over repositories an event named since the daemon started and re-judges a head only after 3600 s;
  and that a withdrawal is possible only for heads the daemon itself remembers having published.
- inputs: the webhook events of DW-02, the daemon's clock and memory (`published`, `judged`, `known`, `deferred`, bounded by `MAX_KEPT`).
- hub knows today: nothing.
- two devices differ: after a restart the memory is empty: a success published before cannot be withdrawn until the pull request is judged again, the same verdict is posted a second time, and no sweep runs until an event names the repository.
- verdict: moves
- why: the schedule and the "already judged" state of a central job belong to the hub, which holds the events (ADR-798) and the verdicts and orders a judgment as `next_at` or a job, so a restart loses nothing.
- adr538: P4
- risk: medium

### EB-04  The device checks the rule of the permitted provider families of `loki.query` over its own session rows
- where: `src/agent_runner/loki/access.py` `PERMITTED_ACCESS` (34), `permitted` (48), `check` (54); `src/agent_runner/loki/op_prechecks.py` `loki_check` (18); `src/agent_runner/loki/executors.py` `query` (57-61); `src/agent_runner/loki/reads.py` `RESUMING` (43), `task_outside` (56)
- names: `agent_runner.loki.access:check`, `agent_runner.loki.access:permitted`, `agent_runner.loki.access:PERMITTED_ACCESS`, `agent_runner.loki.op_prechecks:loki_check`, `agent_runner.loki.reads:task_outside`
- kind: admit, policy-check, local-state
- decides: `rights_denied` before registration and again before relaying, unless the session runs on `api_key` or `subscription` and no non-final session of the task on this device runs outside the permitted provider families (the first and, since the amendment of ADR-775 section 3 of 2026-12-23, the second program's family on their own kinds), on an unknown access, or is resuming.
- inputs: the `runner.session` rows of this device, `model.provision.CREDENTIAL_KINDS` of this release.
- hub knows today: everything it needs: `agent_hub.loki.service` (`outside_permitted`) applies the same rule over all of the task's sessions.
- two devices differ: a device sees only the sessions of the task it hosts, so a sibling outside the permitted families on another device passes the device check; a release with other credential kinds admits differently.
- verdict: removed
- why: a second copy of the hub's check with less knowledge; the device relays, and the hub's refusal is the visible failure (ADR-820 section 5).
- adr538: none
- risk: low

### EB-05  The device checks the time range of `loki.query` against its own clock
- where: `src/agent_runner/loki/window.py` `FUTURE_SECONDS` (25), `MAX_SPAN_SECONDS` (26), `MAX_AGE_DAYS` (28), `_bad` (49), `check` (75); `src/agent_runner/operations/checks.py` `window.check` (730)
- names: `agent_runner.loki.window:FUTURE_SECONDS`, `agent_runner.loki.window:MAX_SPAN_SECONDS`, `agent_runner.loki.window:MAX_AGE_DAYS`, `agent_runner.loki.window:check`
- kind: threshold, admit
- decides: `params_invalid` unless exactly one form is given (`since_minutes`, or `start` with `end`), `end` is at most 60 s ahead of now, `start` at most 30 days back, and the span at most 24 h.
- inputs: the operation's parameters, the device's clock.
- hub knows today: the same bounds in `agent_hub.loki.params`, checked against the hub's clock.
- two devices differ: a device whose clock is off refuses a range the hub would take, or passes one the hub refuses; a release with other bounds does the same.
- verdict: removed
- why: retention and span are policy the hub applies when it runs the query; a second check against a second clock only adds a way to disagree.
- adr538: none
- risk: low

### EB-06  Production logs stay with the permitted provider families (ADR-775 section 3 as amended on 2026-12-23): the model walk skips the platform step by a local mark and a claim at the hub
- where: `src/agent_runner/model/access.py` `ClaimUnanswered` (133), `CLAIM_UNANSWERED` (141), `logs_permitted` (563), `logs_read` (569), `kept` (582), `_claimed` (591), `refusal`, `resolve`; `src/agent_runner/model/policy.py` `logs_read` (119); `src/agent_runner/loki/reads.py` `READ_STATES` (34), `task_read` (40); `src/agent_runner/loki/claims.py` `needed` (34), `claim` (39)
- names: `agent_runner.model.access:logs_permitted`, `agent_runner.model.access:logs_read`, `agent_runner.model.access:kept`, `agent_runner.model.access:_claimed`, `agent_runner.model.policy:logs_read`, `agent_runner.loki.reads:task_read`, `agent_runner.loki.claims:needed`, `agent_runner.loki.claims:claim`
- kind: choose, fallback, local-state, policy-check
- decides: that once the task has read logs (the hub's `logs_read` mark, or a `loki.query` of the task executing or succeeded on this device) the walk leaves out the `platform` step for every start, resume and fallback; that a session left with no other step waits, ends as a subagent with `LOGS`, or fails `model_quota_exhausted` or `model_access_unavailable`;
  and that while the hub sends `outside_claims` a platform step is first claimed with the outbox position, a `read` answer skipping it and an unanswered claim aborting the walk.
- inputs: `desired.sessions[].logs_read`, `desired.outside_claims`, this device's `runner.operation` rows, the hub's claim answer.
- hub knows today: the lasting mark (`hub.log_query`) and every claim it grants under the query lock; not which step the device skipped.
- two devices differ: until the next desired state only the device that ran the query holds the mark; toward a hub without `outside_claims` another device starts a sibling outside the permitted families; an older release never skips.
- verdict: moves
- why: the hub chooses a session's access (MQ-21, WP-SUB) and already holds the mark; it leaves the accesses outside the permitted provider families out of what it sends, so the local mark and the claim protocol go; until then the device keeps refusing.
- adr538: P3
- risk: high

### EB-07  How often a start whose claim the hub did not answer is taken up again
- where: `src/agent_runner/sessions/start.py` `CLAIM_ATTEMPTS` (95), `CLAIM_PAUSE_S` (96), `_final` (139), the start loop (285-305), `Starter._claim_again` (394)
- names: `agent_runner.sessions.start:CLAIM_ATTEMPTS`, `agent_runner.sessions.start:CLAIM_PAUSE_S`, `agent_runner.sessions.start:Starter._claim_again`
- kind: retry-policy
- decides: that an unanswered claim (EB-06) is taken up 4 times, after pauses of 3, 6 and 9 s inside the start queue's turn, and the start then fails `model_access_unavailable` without reporting `claim_unanswered`; the count is kept apart from `STORE_ATTEMPTS`.
- inputs: the claim result of EB-06, the attempt counter.
- hub knows today: only the final failure; deferred starts are a log line (`start_deferred`).
- two devices differ: a device with a slower hub link fails a start another completes; a resume allows 10 attempts (SE-36), a start 4.
- verdict: moves
- why: the retry schedule of a start is the hub's (WP-06), and once the hub sends the access (EB-06) there is no claim left to retry.
- adr538: none
- risk: low

### EC-01  The device and the guest set the longest voice message that is transcribed
- where: `src/agent_runner/telegram/media.py` `VOICE_MAX_SECONDS` (32), `too_long_or_large` (68); `src/agent_guest/transcribe.py` `MAX_SECONDS` (87), `LinuxTranscriber.argv` (373), `EXIT_TOO_LONG` (143)
- names: `agent_runner.telegram.media:VOICE_MAX_SECONDS`, `agent_runner.telegram.media:too_long_or_large`, `agent_guest.transcribe:MAX_SECONDS`
- kind: threshold, admit, policy-check
- decides: that a voice message longer than 600 s by Telegram's `duration` is answered "too long" at once and never downloaded, one above Telegram's download bound "too large", and audio whose Ogg or decoded length is above 600 s is refused `voice_too_long` in the guest with a text to the person.
- inputs: Telegram's `duration` and `file_size`, the Ogg granule position, the decoded WAV length.
- hub knows today: nothing; no voice message, length or refusal reaches it.
- two devices differ: a runner and a golden of different versions can hold different bounds (only a test keeps them equal), so one refuses before downloading and the other after transcribing.
- verdict: moves
- why: how long a spoken prompt may be is a product rule (D-835-3); the bound becomes a field of the bridge's order and of the voice hand-over, which the guest applies and refuses with `decision_missing max_seconds` without (ADR-820 section 1, ADR-538 section 4a).
- adr538: P4, P7
- risk: low

### EC-02  The guest sets the time and CPU share of a transcription and decides when the outcome is final
- where: `src/agent_guest/transcribe.py` `TIMEOUT_SECONDS` (92), `THREADS` (105), `CPU_MAX_PERCENT` (107), `LinuxTranscriber.argv` (334), `LinuxTranscriber.transcribe` (400, `ran_out` 447)
- names: `agent_guest.transcribe:TIMEOUT_SECONDS`, `agent_guest.transcribe:CPU_MAX_PERCENT`, `agent_guest.transcribe:THREADS`
- kind: threshold, measure-decide
- decides: that a transcription may take 420 s and 2 of the VM's CPUs, and that a unit that ran its whole time is final (`untranscribable`, the person is asked to send again) while an earlier failure is `transcriber_unavailable` and the runner hands the message over again.
- inputs: the guest's monotonic clock, the unit's exit status.
- hub knows today: nothing.
- two devices differ: a slower or busier VM reaches 420 s sooner, so the same audio is transcribed on one VM and answered "untranscribable" on another; a golden of another version gives another CPU share.
- verdict: moves
- why: how much of the orchestrator's VM a voice message may use, and when its failure is told to the person, is policy; the hub sends the bound with the hand-over and the guest enforces it; killing the unit at that bound stays (section 3 item 1).
- adr538: none
- risk: low

### EC-03  The device spaces, budgets and ends the hand-over of a voice message by its own clock and counts
- where: `src/agent_runner/telegram/inbound.py` `VOICE_HOLD_S` (206), `VOICE_HOLD_MAX_S` (212), `MAX_VOICE_HOLDS` (219), `MAX_UNAVAILABLE_HOLDS` (225), `_VoiceWait` (276), `voice_wait` (340), `_voice_audio` (737), `_audio` (756), `_voice_busy` (784), `_hold_voice` (824), `_unavailable` (893), `_count_pass` (929), `_voice_prompt` (1001);
  `src/agent_runner/telegram/bridge.py` `_settle_updates` (287, 326); `src/agent_runner/telegram/store.py` `count_pass` (331)
- names: `agent_runner.telegram.inbound:VOICE_HOLD_S`, `agent_runner.telegram.inbound:VOICE_HOLD_MAX_S`, `agent_runner.telegram.inbound:MAX_VOICE_HOLDS`, `agent_runner.telegram.inbound:MAX_UNAVAILABLE_HOLDS`, `agent_runner.telegram.inbound:_voice_busy`, `agent_runner.telegram.inbound:_hold_voice`, `agent_runner.telegram.inbound:_unavailable`, `agent_runner.telegram.inbound:voice_wait`
- kind: retry-policy, schedule, threshold, fallback, local-state
- decides: that a voice message is downloaded and handed over again at most every 30 s; that while the guest still transcribes it or another one it waits without a word for up to `VOICE_TIMEOUT_S` + 30 s, outside the 60 passes of TG-07, and is then kept as TG-07 says; that five `transcriber_unavailable` answers in a row end it with "not delivered";
  that 81 stored passes end it whatever the memory says, a pass being counted before the download; that a `400`, a `404` or a missing `file_path` is "could not be fetched" or "too large", an unreachable Telegram kept and spaced; and that a fixed text held back for the bot's pause is owed and sent alone at the next pass.
- inputs: the guest's refusal cause, Telegram's error kind and status, the stored `attempts`, the host's monotonic clock, a dictionary of waits in the daemon's memory.
- hub knows today: only a prompt that arrives; no held, spaced or abandoned voice message.
- two devices differ: the waits and the in-a-row count live in memory, so after a restart or a move the budget starts again and only the stored passes bound it; versions with other constants give up at other times.
- verdict: moves
- why: a retry schedule and count of business work, like TG-07: the delivery order carries the spacing and the budgets, and the central executor keeps the ledger of attempts.
- adr538: P7
- risk: medium

### EC-04  The guest keeps transcripts for repeats by its own retention and count
- where: `src/agent_guest/orchestrator.py` `TRANSCRIPTS_MAX` (120), `TRANSCRIPT_KEEP_MAX_S` (125), `SETTLING_REFUSALS` (138), `Orchestrator._telegram_voice` (626), `_kept_transcript` (668), `_keep_transcript` (676), `_expire_transcripts` (690), `_forget_transcripts` (827)
- names: `agent_guest.orchestrator:TRANSCRIPT_KEEP_MAX_S`, `agent_guest.orchestrator:TRANSCRIPTS_MAX`, `agent_guest.orchestrator:SETTLING_REFUSALS`, `agent_guest.orchestrator:Orchestrator._keep_transcript`
- kind: local-state, threshold
- decides: that a transcript is reused for a repeat of the same `prompt_id` and audio for 3600 s, at most 8 are kept (oldest dropped first), and one is dropped after `id_conflict` or `request_invalid` or when the orchestrator ends or is replaced.
- inputs: the `prompt_id`, the SHA-256 of the audio, the guest's monotonic clock, the tool's refusal code.
- hub knows today: nothing.
- two devices differ: a restarted control process, or the orchestrator on another VM, transcribes the repeat again (minutes of CPU, possibly another text); the 3600 s are derived by hand from EC-03's budget, so the two drift apart when either changes.
- verdict: moves
- why: how long a person's content is kept, and its coupling to the hold budget, is policy: the voice hand-over carries the keep time from the same order as EC-03.
- adr538: P7
- risk: low

## Existing items the range extends

- MQ-08 (moves, WP-20): `ci.area:Area.capacity` (473-485) also answers `fits` for a size whose handover answer was lost (EA-04), and while the hub hints `handover_room` and the size is not held back (EA-03); the controller keeps a `handover_deferred` check queued (`controller.py` 946).
- MQ-09 (moves, WP-20): a handed check's `result` comes from the hub's listing (`Area.result` 644); one that is `gone` after it started, or no longer listed, is `not_found`, and it is pruned `KEEP_S` after its end.
- SE-45 (moves, WP-08): `handover.runs:NEAR_EXPIRY` (53), `near_expiry` (58): the target takes no handed run accepted 25 min or more before the hub's time, derived from the hub's `ACCEPTED_LIMIT`.
- WV-03 (moves, WP-19): `agent_runner.workvm.testrun:TestRuns.choose` (356): the source chooses a handed run's size as the run would, for `memory_mib` and EA-01.
- GA-47, MI-33 (moves, WP-29): `reviews.gate_facts:keep` (52) keeps verdicts and commits of a wiped task in `runner.merge_gate_fact`, which `reviews.store` `committers` (69) and `verdicts(kept=True)` (79) read for the merge gate (`merge._decide` 305); these facts exist only on the device that wiped the task.
- CT-39 (moves, WP-18): `queries.refetch:fetch` (194): a read of a wiped task asks the hub again for the marked range, keeps it only in memory and refuses `unavailable` beyond `PAGES_MAX`; `sessions/start.py` `Starter._wiped_title` (514) takes the title this way; `refetch:latest_name` (264) only takes the newest event of a name (`format`).
- GU-31 (moves, WP-29): the approval gate also calls `a38_review.evaluate_review_gate` and `readme_only.pull_markdown_and_guard_docs` on the device (`approval_gate.py` 318, 320).
- EB-01 further: the names of `agent_cli.a38_guard` and `agent_cli.a38` that the gate's path does not run (the guard's sweep reserve `SWEEP_RESERVE_FRACTION` and `_sweep_budget_low`, `ASSESS_RETRIES`, `pick_latest_author_report`, the local job runner `run_policy` and `_cmd_policy`) are filed under EB-01:
  they reach the device only with the gate's import of these modules and leave its scope when WP-29 moves EB-01; the guard client's request mechanics (`HTTP_TIMEOUT_S`, `GET_RETRIES`, `RETRY_BACKOFF_S`, `_retry_after_epoch`, `_retry_at_text`) are `transport`, and `a38:TERMINATION_GRACE_S` (the grace before a child process is killed) is `physics`.
  Of `a38_job_adapters.common`, which the job parsers use, the job runner's `CLEANUP_BUDGET_S` and `DEFAULT_LOCK_BUDGET_S` are filed under EB-01 the same way, `DEFAULT_LOCK_POLL_S` and `DIAGNOSTIC_TIMEOUT_S` are `transport` and `_print_best_effort` is `format`.
- GA-48 (moves, WP-29): `merge:app_runs_of` (393): the App's check runs count as stamped agent CI statuses, `earlier_of` (436) drops earlier check runs, and `checks_of` is `truncated` when the status total exceeds the list.
- MQ-02, MQ-06 (moves, WP-20): `ci.repos:REPORT_MODES` (65) decides per repository whether results go as statuses, check runs or both; `ci.definition:RESERVED` (39) also reserves `approval`, and the CI refuses to post `agent/approval`.
- DW-02 (removed, WP-30): `events.route` (238) also hands every routed event to `approval_gate.wake` (EB-03); the import and the call in `github/events.py` are removed with EB-03 by WP-29, as no name of a WP-30 item.
- GA-05 (moves, WP-26): `app.WANTED["github.approval_gate"]` gives the gate's token permissions.
- GA-52 (moves, WP-27): `merge_base._own_fork` (174), `OTHER_FORK` (113), `NOT_OWN` (117): a fork's head is admitted only when it is the fork the acting identity writes to and the head is among the task's own commits (#859).
- GA-42, GA-43, DW-04 (WP-28): the keeper's `FORKED` text (278; gone with the keeper, ADR-1316 P9a) asked for `github.merge_base` on the fork's branch, and `moved` (1240) covered only pull requests moved before (#859).
- SE-36 (moves, WP-07): `prompts.resume:RETRIED` (106): `claim_unanswered` counts toward the 10 attempts of a resume and fails as `model_access_unavailable`.
- SE-40 (moves, WP-08): `operations.checks.TYPES["loki.query"]` (561) adds the field ranges of `since_minutes`, `limit`, `step` and `query`.
- CT-41 (moves, WP-18): `queries.analysis_api:period` (179) takes its argument names, span and refusal as parameters, for `loki.window`.
- TG-06, TG-07, TG-08, TG-09, TG-10, TG-01, TG-02, TG-03, TG-11, TG-13, TG-14 (moves, WP-34): voice messages and files become prompts or fixed texts (`inbound._of_account`, `media.voice_of`, `media.has_file`); a batch waits `max(HOLD_S, pause, voice_wait)`; a resume uses the reason `telegram_wake`, which the journal turns `idle` on `prompt_delivering`;
  five new fixed texts and an album's text once; the download honours the bot's pause; the first `align` of a daemon unserves every row and every voice message asks the hub again (`serving`, waiting at least its `Retry-After`); a `409` naming a webhook deletes it once per owner and start; a `{"cancel": true}` ends a link request; mirror rows of a former link fail without a text.
- GU-28 (stays): leftover transcription units are stopped at start, and a second transcription is refused `state_conflict` `transcriber_busy` (an interlock of the VM's CPU and memory, section 3 item 4).
- The transport bounds of the voice path (`guestlink.client` `VOICE_TIMEOUT_S`, `TRANSCRIBE_TIMEOUT_S`, `TRANSCRIBE_GRACE_S`; `telegram.client` `DOWNLOAD_TIMEOUT_S`, `DOWNLOAD_MAX_S`; `transcribe` `GRACE_SECONDS`, `STOP_SECONDS`, `LEFTOVER_STOP_SECONDS`) are mechanics of reaching the guest, Telegram and the own unit (`transport`);
  `transcribe:OOM_SCORE_ADJUST` orders the guest's own processes under memory pressure (`physics`).
