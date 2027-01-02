# Runner logic inventory: sessions, subagents, prompts and operations

## Modules

Every Python file of the group was read completely at commit `c8fe59380480b3318b192d85976796de60c4e705`.

- `src/agent_runner/admission.py` | SE-01, SE-02, SE-03, SE-04, SE-05, SE-06
- `src/agent_runner/spawner.py` | VM-58
- `src/agent_runner/supervisor.py` | SE-07
- `src/agent_runner/lifecycle.py` | none - own process lifecycle
- `src/agent_runner/service.py` | none - launchd plist only
- `src/agent_runner/sessions/__init__.py` | none - empty
- `src/agent_runner/sessions/agent_name.py` | none - formatting rule only
- `src/agent_runner/sessions/clip.py` | SE-22
- `src/agent_runner/sessions/consume.py` | SE-24
- `src/agent_runner/sessions/consumers.py` | none - verified event storage
- `src/agent_runner/sessions/desired.py` | DV-02, SE-08
- `src/agent_runner/sessions/env.py` | none - collaborator bundle
- `src/agent_runner/sessions/events.py` | DV-04, SE-13
- `src/agent_runner/sessions/extensions.py` | none - registry discovery only
- `src/agent_runner/sessions/failover.py` | none - parsing hub answer
- `src/agent_runner/sessions/failure.py` | none - formatting failure details
- `src/agent_runner/sessions/gate.py` | SE-24
- `src/agent_runner/sessions/harness.py` | SE-11
- `src/agent_runner/sessions/heartbeat.py` | none - reports own state
- `src/agent_runner/sessions/journal.py` | SE-13, SE-18, SE-19, SE-20, SE-21
- `src/agent_runner/sessions/lifetime.py` | SE-11, SE-12, SE-27
- `src/agent_runner/sessions/lookahead.py` | SE-24
- `src/agent_runner/sessions/moving.py` | SE-33, SE-34
- `src/agent_runner/sessions/profiles.py` | none - crypto and parsing
- `src/agent_runner/sessions/pull_repos.py` | SE-12
- `src/agent_runner/sessions/readwatch.py` | SE-23
- `src/agent_runner/sessions/reconcile.py` | none - hands desired state on
- `src/agent_runner/sessions/records.py` | SE-18
- `src/agent_runner/sessions/service.py` | SE-14, SE-15, SE-16
- `src/agent_runner/sessions/start.py` | SE-08, SE-09, SE-10, SE-11, SE-12, SE-13, SE-24
- `src/agent_runner/sessions/stop.py` | AS-02
- `src/agent_runner/sessions/tasks.py` | none - task wiring only
- `src/agent_runner/subagents/__init__.py` | none - empty
- `src/agent_runner/subagents/controller.py` | DV-05, SE-15, SE-27, SE-52, SE-53, SE-55, SE-56, SE-59
- `src/agent_runner/subagents/executors.py` | none - executor wiring only
- `src/agent_runner/subagents/extensions.py` | none - registry discovery only
- `src/agent_runner/subagents/guest_features.py` | SE-12
- `src/agent_runner/subagents/instructions.py` | SE-57
- `src/agent_runner/subagents/journal.py` | none - parsing guest record
- `src/agent_runner/subagents/limits.py` | SE-12, SE-54
- `src/agent_runner/subagents/op_prechecks.py` | SE-54
- `src/agent_runner/subagents/query_tools.py` | none - tool wiring only
- `src/agent_runner/subagents/reconcile.py` | none - step wiring only
- `src/agent_runner/subagents/results.py` | AS-01
- `src/agent_runner/subagents/rules.py` | SE-11, SE-55
- `src/agent_runner/subagents/session_request.py` | none - amender wiring only
- `src/agent_runner/subagents/session_state.py` | none - bookkeeping of turns
- `src/agent_runner/subagents/store.py` | AR-04, SE-54
- `src/agent_runner/subagents/target_checks.py` | SE-40
- `src/agent_runner/subagents/tasks.py` | none - task wiring only
- `src/agent_runner/subagents/turns.py` | RV-09, SE-27, SE-31, SE-56, SE-57, SE-58
- `src/agent_runner/subagents/vm_retire.py` | SE-58
- `src/agent_runner/prompts/__init__.py` | none - empty
- `src/agent_runner/prompts/attachments.py` | none - crypto and transport
- `src/agent_runner/prompts/consumers.py` | SE-26
- `src/agent_runner/prompts/deliver.py` | SE-25, SE-26, SE-27, SE-28, SE-29, SE-30, SE-31, SE-39
- `src/agent_runner/prompts/first.py` | none - wiring only
- `src/agent_runner/prompts/hints.py` | none - parsing hub hints
- `src/agent_runner/prompts/hub_queue.py` | none - parsing hub answer
- `src/agent_runner/prompts/queue.py` | SE-25
- `src/agent_runner/prompts/reconcile.py` | none - step wiring only
- `src/agent_runner/prompts/release.py` | SE-33, SE-34
- `src/agent_runner/prompts/resume.py` | SE-29, SE-35, SE-36, SE-37, SE-38
- `src/agent_runner/prompts/retention.py` | MI-19
- `src/agent_runner/prompts/session_prompt.py` | none - wiring only
- `src/agent_runner/prompts/session_state.py` | SE-13
- `src/agent_runner/prompts/speaker.py` | SE-12, SE-32
- `src/agent_runner/prompts/tasks.py` | none - task wiring only
- `src/agent_runner/prompts/verify.py` | SE-26
- `src/agent_runner/prompts/vm_retire.py` | none - hook wiring only
- `src/agent_runner/operations/__init__.py` | none - empty
- `src/agent_runner/operations/checks.py` | SE-40
- `src/agent_runner/operations/cli.py` | SE-51
- `src/agent_runner/operations/consumers.py` | SE-41, SE-48
- `src/agent_runner/operations/dedupe.py` | SE-50
- `src/agent_runner/operations/drain.py` | SE-51
- `src/agent_runner/operations/executors.py` | SE-48
- `src/agent_runner/operations/extensions.py` | SE-42
- `src/agent_runner/operations/journal.py` | SE-33
- `src/agent_runner/operations/pipeline.py` | SE-40, SE-42, SE-43, SE-44, SE-45, SE-46, SE-47, SE-48, SE-49, SE-51
- `src/agent_runner/operations/records.py` | SE-50
- `src/agent_runner/operations/register.py` | SE-50
- `src/agent_runner/operations/results.py` | SE-48
- `src/agent_runner/operations/rules.py` | SE-40
- `src/agent_runner/operations/settings.py` | SE-41
- `src/agent_runner/operations/stored.py` | none - crypto only
- `src/agent_runner/operations/tasks.py` | none - listener wiring only
- `src/agent_runner/assignments/__init__.py` | none - empty
- `src/agent_runner/assignments/reconcile.py` | SE-60
- `src/agent_runner/assignments/tasks.py` | SE-60
- `src/agent_runner/assignments/teardown.py` | SE-60
- `src/agent_runner/catchup/__init__.py` | none - empty
- `src/agent_runner/catchup/plan.py` | SE-61
- `src/agent_runner/catchup/reconcile.py` | SE-61
- `src/agent_runner/reconcile/__init__.py` | none - empty
- `src/agent_runner/reconcile/connect.py` | none - connect hook wiring; lets the inbox ask for the wraps again
- `src/agent_runner/reconcile/engine.py` | SE-63
- `src/agent_runner/reconcile/hints.py` | none - wakes the engine and the inbox's pull and lets the inbox ask for the wraps again
- `src/agent_runner/reconcile/logs.py` | SE-62
- `src/agent_runner/reconcile/reconcile.py` | none - step wiring only
- `src/agent_runner/reconcile/state.py` | none - fetches desired state
- `src/agent_runner/reconcile/tasks.py` | none - task wiring only
- `src/agent_runner/reconcile/wire.py` | none - parsing hub answers
- `src/agent_runner/reconcile/wraps.py` | SE-62
- `src/agent_runner/startguard/__init__.py` | none - docstring only
- `src/agent_runner/startguard/counts.py` | none - metric counter only
- `src/agent_runner/startguard/liveness.py` | SE-17
- `src/agent_runner/startguard/reconcile.py` | SE-09, SE-37
- `src/agent_runner/startguard/tasks.py` | none - task wiring only
- `src/agent_runner/requests/__init__.py` | none - empty
- `src/agent_runner/requests/hints.py` | none - parsing hub hint
- `src/agent_runner/requests/reconcile.py` | none - step wiring only
- `src/agent_runner/requests/service.py` | SE-42, SE-62, SE-64
- `src/agent_runner/requests/shape.py` | none - the form of a `claude.login` response as its contract states it (format)
- `src/agent_runner/requests/tasks.py` | none - task wiring only
- `src/agent_runner/terminal/__init__.py` | none - docstring only
- `src/agent_runner/terminal/attached.py` | AR-05, SE-27, SE-33
- `src/agent_runner/terminal/requests.py` | SE-14, SE-39

## Items

### SE-01  The device admits or refuses every VM start
- where: `src/agent_runner/admission.py` `Admission.judge` / `Admission._judge` / `Admission.short` (501-540)
- names: agent_runner.admission:Admission.judge, agent_runner.admission:Admission._judge, agent_runner.admission:Admission.short, agent_runner.admission:Admission.cpu_ok, agent_runner.admission:Demand, agent_runner.admission:Device, agent_runner.admission:REASONS
- kind: admit, measure-decide
- decides: whether a session, work, browser, test or CI VM may start on this device now, and with which refusal reason (`cpu`, `memory`, `disk`, `macos`, `turn`).
- inputs: free RAM above the host reserve, idle cores, disk free, macOS VM count, the waiting requests ahead, and the starts booting now.
- hub knows today: the inputs in part (heartbeat `memory_free_mib`, `memory_queued_mib`, `vms_queued`, the `vm_queue` report) and the outcome (`capacity_exhausted`, after which it places the session elsewhere: `src/agent_hub/scheduler/core.py`, `src/agent_hub/sessions/retry.py`); the hub does not decide the same thing.
- two devices differ: the same session is admitted on one device and refused on another with the same real room; the hub places by figures it did not decide with, so placement ping-pongs or a person's session is refused.
- verdict: moves
- why: the hub should decide the placement from the reported measurements and send "start this VM here"; the device keeps only a last-line check of physical room that refuses loudly and reports.
- adr538: none
- risk: high

### SE-02  Order between the kinds and RAM kept for waiting requests
- where: `src/agent_runner/admission.py` `Admission.ahead_mib`, `Admission.reserving` (404-452)
- names: agent_runner.admission:Admission.ahead_mib, agent_runner.admission:Admission.reserving, agent_runner.admission:Admission.active, agent_runner.admission:Admission.counters, agent_runner.admission:Ticket
- kind: rank, schedule
- decides: which waiting request goes first when session, work and CI VMs compete (fewest active instances of its kind on this device, then the older ticket), and how much RAM a new request must leave for those ahead.
- inputs: active instances per kind and group on this device, ticket ages, RAM of the waiting tickets.
- hub knows today: the queue report (`vm_queue` entries with reason `turn`) and the queued RAM; not the rule.
- two devices differ: the priority between a person's session, a work VM and CI differs by the mix on each device; the hub cannot predict which start a device serves next.
- verdict: moves
- why: priority between kinds of work is a platform policy; the hub should order the starts (or send the ranking) and the device should serve them in that order.
- adr538: none
- risk: medium

### SE-03  A refused session keeps a hold on RAM for 120 s
- where: `src/agent_runner/admission.py` `Admission.refused`, `Admission.hold`, `Admission.placed` (301-342)
- names: agent_runner.admission:Admission.refused, agent_runner.admission:Admission.hold, agent_runner.admission:Admission.placed, agent_runner.admission:Admission.started, agent_runner.admission:REFUSAL_HOLD_S, agent_runner.admission:requesting
- kind: local-state, threshold
- decides: that the RAM of a refused session start stays reserved for that task for `REFUSAL_HOLD_S`, in case the hub's next attempt comes back to this device.
- inputs: the refusal, the task of the start, the admission's own clock.
- hub knows today: the hold as an entry of the queue report (`hold: true`); the hub places the next attempt by itself and does not know whether it will come back.
- two devices differ: a device keeps room for an attempt the hub already placed elsewhere, while other work waits (`turn`); the hold is memory of the daemon and is gone after a restart.
- verdict: removed
- why: once the hub decides the placement and reserves the room it placed, the device needs no guess about the hub's next attempt.
- adr538: none
- risk: medium

### SE-04  CPU bounds, boot bookings and the CPU measurement fallback
- where: `src/agent_runner/admission.py` `host_cpu_sample` (124-148), `Admission.cpu_numbers` / `cpu_ok` (470-495), `cpu_load_max` (571)
- names: agent_runner.admission:host_cpu_sample, agent_runner.admission:Admission.cpu_numbers, agent_runner.admission:Admission.cpu_ok, agent_runner.admission:Admission.starting, agent_runner.admission:Admission.booting, agent_runner.admission:cpu_load_max, agent_runner.admission:START_CORES, agent_runner.admission:START_S, agent_runner.admission:SESSION_CORES, agent_runner.admission:CPU_SAMPLE_S,
  agent_runner.admission:TOP_TIMEOUT_S
- kind: threshold, measure-decide, fallback, local-state
- decides: how many idle cores a start needs, how long a booting VM counts (1 core for 30 s), the reserve work VMs leave for sessions, and which CPU source is used (`top`, else cores less the 1-minute load).
- inputs: `top` idle share, load average, the device setting `AGENT_RUNNER_CPU_LOAD_MAX_PERCENT` (default from `vm.capacity.host_cpu_ratio`), the recent starts.
- hub knows today: nothing of the bounds; the refusal numbers appear in the device log, the reason in the queue report.
- two devices differ: with different `CPU_LOAD_MAX_PERCENT`, or with the fallback source on one device, the same load admits on one and refuses on the other; the fallback lags a minute (the incident named in the module docstring).
- verdict: moves
- why: the measurement stays on the device, but the bounds are policy and should be one hub setting sent to every device; pull request #819 replaces them with one load score.
- adr538: none
- risk: high

### SE-05  Estimate of how long a queued start still waits
- where: `src/agent_runner/admission.py` `Admission.estimate_s` (362)
- names: agent_runner.admission:Admission.estimate_s, agent_runner.admission:RATE_WINDOW_S
- kind: estimate
- decides: the predicted wait of a queued request, extrapolated from this device's admissions of the last 30 minutes.
- inputs: admission times per kind since the daemon started.
- hub knows today: nothing; the estimate is used by the work VM area (other group) for what a session is told.
- two devices differ: the figure differs per device and starts empty after a restart (unsure how far it drives a decision rather than a display; listed for that reason).
- verdict: moves
- why: a wait estimate belongs to whoever orders the queue (SE-02); with the hub ordering, the hub estimates.
- adr538: none
- risk: low

### SE-06  At most two macOS VMs per Mac
- where: `src/agent_runner/admission.py` `Admission.short` (532-540)
- names: agent_runner.admission:MACOS_VMS_MAX, agent_runner.admission:Admission.short
- kind: threshold, admit
- decides: that a third macOS VM is refused (`macos`).
- inputs: the macOS VMs running on this Mac.
- hub knows today: the outcome only.
- two devices differ: no difference; the bound is the same on every Mac.
- verdict: stays
- why: a physical and licence bound of the hardware (Virtualization.framework); it is a last-line interlock that refuses and reports.
- adr538: none
- risk: low

### SE-07  Restart policy of the daemon's own tasks
- where: `src/agent_runner/supervisor.py` `Supervisor._keep` (210-264), `SupervisorPolicy` (64-76)
- names: agent_runner.supervisor:Supervisor._keep, agent_runner.supervisor:Supervisor.restart, agent_runner.supervisor:SupervisorPolicy, agent_runner.supervisor:BACKOFF_BASE_S, agent_runner.supervisor:BACKOFF_CAP_S, agent_runner.supervisor:RESTART_LIMIT, agent_runner.supervisor:RESTART_WINDOW_S, agent_runner.supervisor:LONG_LIMIT, agent_runner.supervisor:LONG_WINDOW_S,
  agent_runner.supervisor:EXIT_RESTART
- kind: retry-policy, threshold
- decides: when a failing daemon task is restarted (1 s doubling to 30 s), when the alarm `task_failing` is raised, and that the daemon ends itself for a new process when its own limits refuse it.
- inputs: failures of its own tasks, its own clocks.
- hub knows today: nothing directly (log lines and metrics).
- two devices differ: only the device itself is affected; a device with a failing task keeps taking work the hub places.
- verdict: stays
- why: only the device can supervise its own processes; the alarm should be reported (it is a log line today), which is reporting, not a decision.
- adr538: none
- risk: low

### SE-08  The device chooses the VM of a new session
- where: `src/agent_runner/sessions/start.py` `Starter._ensure_vm` (392-421), `Starter._origin_vm` (383)
- names: agent_runner.sessions.start:Starter._ensure_vm, agent_runner.sessions.start:Starter._origin_vm, agent_runner.sessions.desired:vm_choice, agent_runner.sessions.start:VM_REASONS
- kind: choose, fallback
- decides: on which VM the session runs: the hub's `vm_id_pref` (an operator's choice, else the running VM the hub named with the placement, ADR-3028), then the VM of the parent or `resume_from` session, then the VM manager's order (running VM with room, stopped one, pool, clone).
- inputs: `vm_id_pref` of the desired state (only a preference), the session's agent program, local VM rows, room per VM (`vm.lifecycle.ensure_vm`, other group), `vm_dedicated`.
- hub knows today: its own preference (`src/agent_hub/sessions/device_state.py`; `hub.session.join_vm_id`, judged by the same room formula) and the outcome (`vm_id` from `vm_ready` on); the hub does not make the final choice.
- two devices differ: the hub's chosen VM is overridden silently; sessions of one task end up on VMs the hub did not expect, and its picture of room per VM is wrong.
- verdict: moves
- why: the hub should name the VM (or "new VM of size X") as an instruction; the device creates or starts exactly that and reports when it cannot.
- adr538: none
- risk: high
- since #5920 (2027-01-02, rule E-110, ADR-5880): closed. `Starter.named_vm` takes the VM of the order; an order without one is refused `decision_missing sessions.vm`.

### SE-09  A stalled agent start is set up again on another VM, then reported as `capacity_exhausted`
- where: `src/agent_runner/startguard/reconcile.py` `agent_start_timeout`, `_start_again`, `_reason`; `src/agent_runner/sessions/start.py` `Starter.restart` (317-354)
- names: agent_runner.startguard.reconcile:agent_start_timeout, agent_runner.startguard.reconcile:_start_again, agent_runner.startguard.reconcile:_reason, agent_runner.startguard.reconcile:_restarted, agent_runner.startguard.reconcile:AGENT_START_TIMEOUT_S, agent_runner.startguard.reconcile:AGENT_START_MAX_S, agent_runner.startguard.reconcile:RETRY_REASON,
  agent_runner.sessions.start:Starter.restart
- kind: threshold, measure-decide, fallback, retry-policy, choose, local-state
- decides: when a start counts as stalled (120 s without CPU progress, 1800 s in all), that it is set up once more on another VM chosen by the device, and with which reason it ends otherwise (`capacity_exhausted` for a main session so that the hub retries, `agent_start_failed` for a subagent).
- inputs: CPU time of the session's sandbox from the guest, watch times and the "restarted once" set in the daemon's memory.
- hub knows today: nothing of the first retry (the session stays `agent_starting`); then the outcome.
  The hub retries on `capacity_exhausted` (`src/agent_hub/sessions/retry.py`).
- two devices differ: a start is retried twice in two places (device, then hub); the reason `capacity_exhausted` is used as a signal although capacity was not short; after a daemon restart the counts start again, so the same session is restarted once more.
- verdict: moves
- why: the device should report "no progress since T" (a measurement); the hub decides whether and where the start is repeated.
- adr538: none
- risk: high
- since #5920 (2027-01-02, rule E-110, ADR-5880): the choice of another VM is removed: the start is set up again on the VM the hub names now, and ends when that is the same one (`vm_unchanged`). `_reason` is removed: a subagent ends `capacity_exhausted` like a main session, and the hub decides on its next attempt. When a start counts as stalled, and that it is set up again once, is still decided here.

### SE-10  Model access, model and credential are resolved on the device at start
- where: `src/agent_runner/sessions/start.py` `Starter._model` (431-437); wiring in `src/agent_runner/sessions/service.py` `build_env` (410-447)
- names: agent_runner.sessions.start:Starter._model, agent_runner.sessions.service:build_env, agent_runner.sessions.env:SessionEnv.catalog, agent_runner.sessions.env:SessionEnv.strategies, agent_runner.sessions.env:SessionEnv.platform_key
- kind: choose, fallback, local-state
- decides: which access kind (subscription, API key, operator pool, platform key), which model and which credential the session gets (`model.access.resolve`, other group).
- inputs: the owner's preference of the desired state, the device's own model catalog file (`AGENT_RUNNER_MODEL_CATALOG`), the strategies of the installed code, the credentials cached on this device.
- hub knows today: the preference it sent and the outcome (`model_access`, `model_id` in the transition); not the choice itself.
- two devices differ: different catalogs or cached credentials give a different model or access for the same task, or `model_access_unavailable` on one device only; cost and billing differ.
- verdict: moves
- why: the hub (with the central executor) should choose the subscription and model and send the choice; this is pull request #818.
- adr538: P3
- risk: high

### SE-11  Harness context and resource limits of a session are set by the device
- where: `src/agent_runner/sessions/start.py` `Starter._context` / `_request` (439-491); `src/agent_runner/sessions/harness.py` `MAIN_LIMITS` (62), `session_context` (135); `src/agent_runner/sessions/lifetime.py` `limits`
- names: agent_runner.sessions.start:Starter._context, agent_runner.sessions.start:Starter._request, agent_runner.sessions.harness:MAIN_LIMITS, agent_runner.sessions.harness:session_context, agent_runner.sessions.harness:rights, agent_runner.sessions.harness:github_login, agent_runner.sessions.harness:UNKNOWN, agent_runner.sessions.start:REFRESH_TIMEOUT_S,
  agent_runner.subagents.rules:child_limits, agent_runner.subagents.rules:harness_line, agent_runner.sessions.lifetime:limits
- kind: threshold, fallback, local-state
- decides: the limits of every session (4 GiB, 200 % CPU, 256 tasks, 8 h runtime; no runtime for the main session the hub marks `orchestrator_kept`, the hosted orchestrator, ADR-320 section 4), and what the agent is told about its context: names shown as `unknown` when the profile event has not arrived within 0.5 s, the owner's rights, the GitHub line from the locally cached credential.
- inputs: constants of the installed code, locally stored profile events, the verified log, the credential cache, the hub's mark `orchestrator_kept` in the device state, the guest changes of the session's VM.
- hub knows today: nothing of the limits beyond its mark `orchestrator_kept`, which takes the runtime from the main session of the hosted orchestrator; the hub sends only the subagent limits.
- two devices differ: two releases give sessions different memory and runtime limits; a session started on a device without the cached `github` record is told "not connected" while another device says "connected".
- verdict: moves
- why: session limits are a platform setting the hub should send with the start; the context text should be composed where the data is (ADR-538 moves the GitHub line and personal rules to the central executor).
- adr538: P4
- risk: medium

### SE-12  Fallbacks for older guests in the device's own VMs
- where: `src/agent_runner/subagents/guest_features.py` `current_guest`, `answer_for` (146-173); `src/agent_runner/sessions/start.py` `without_speaker` (99); `src/agent_runner/prompts/speaker.py` `register` (328); `src/agent_runner/sessions/lifetime.py` `limits`, `LIFETIME`
  For the model rule also: `src/agent_runner/subagents/guest_features.py` `KNOWN_CHANGES` (802), `holds_change` (809-818); `src/agent_runner/sessions/start.py` `known_model` (195-220), `model_body` (223-251).
- names: agent_runner.subagents.guest_features:current_guest, agent_runner.subagents.guest_features:answer_for, agent_runner.subagents.guest_features:supports, agent_runner.subagents.guest_features:VERSION_GATES, agent_runner.sessions.start:without_speaker, agent_runner.prompts.speaker:register, agent_runner.prompts.speaker:unsupported, agent_runner.prompts.deliver:Deliverer._holds_while_working,
  agent_runner.prompts.deliver:WAITING_TERMINAL, agent_runner.subagents.limits:context_limits, agent_runner.subagents.limits:old_guest_depth_refusal, agent_runner.sessions.lifetime:limits, agent_runner.sessions.lifetime:LIFETIME
- kind: fallback, choose
- decides: which form of a request or answer the guest of a VM gets, by the guest version of the VM's golden (for example a request once more without the sender line, an answer without newer fields, no hand-over while working, the former limits of the hosted orchestrator's start for a guest without `ORCHESTRATOR-LIFETIME`).
  By the hub's rule `decisions.model_guest_changes` (decisions/CLI-355.md decision 9, amendment of 2026-12-23) it also decides a visible failure for a required or bound model the program of the VM's golden does not know - a role model is bound with the session's first order - or a start without `--model` for such a model that is an unbound preference.
  That failure never counts against a restored checkpoint (`sessions.failure.model_step`).
- inputs: `runner.golden.guest_version` and `guest_changes` of the VM, the guest's refusal.
  For the model also the hub's `model_guest_changes` and the session's `model_required`.
- hub knows today: the outcome only where it is reported (alert `speaker_unsupported`).
- two devices differ: behaviour differs by the golden of each VM, not by device policy; an old VM gets less.
- verdict: stays
- why: only the device knows the guest contract of each of its VMs at the moment of the call; this is a transport mechanic towards its own VMs.
  The cure is the minimum guest stand (ADR-538 P3 raises it), not moving the gates.
- adr538: none
- risk: low

### SE-13  The device classifies failures into the reason the hub acts on
- where: `src/agent_runner/sessions/start.py` `Starter._failed` (410), `_check_guest` (477), `_ensure_vm` (446-452); `src/agent_runner/sessions/journal.py` `session_state` (204-228); `src/agent_runner/prompts/session_state.py` `_failed`; `src/agent_runner/sessions/events.py` `fail`
- names: agent_runner.sessions.start:Starter._failed, agent_runner.sessions.start:Starter._check_guest, agent_runner.sessions.start:UNEXPECTED, agent_runner.sessions.start:HEALTH_TIMEOUT_S, agent_runner.sessions.journal:UNREADABLE, agent_runner.sessions.journal:session_state, agent_runner.prompts.session_state:_failed, agent_runner.sessions.events:fail, agent_runner.sessions.events:reports_restore
- kind: fallback, threshold, policy-check
- decides: which closed failure reason a failed step becomes (any unexpected error is `agent_start_failed`, an unreadable guest report is `guest_unreachable`, a refused first prompt in the start chain fails the whole session `delivery_failed`), and that a failed start marks its checkpoint as not to be restored again.
- inputs: the exception of the step, a 5 s health timeout, the guest's report, the hub flag `restore_reports`.
- hub knows today: the reason (it retries or not by it: `src/agent_hub/sessions/retry.py`, `src/agent_hub/sessions/recovery.py`) and, when it sent `restore_reports`, the checkpoint (`src/agent_hub/contexts/start_failures.py`).
- two devices differ: the same fault is reported under different reasons by two releases, and the hub retries one and fails the other.
- verdict: moves
- why: the device should report the fact (step, code, status); the mapping to "what happens next" is the hub's.
- adr538: none
- risk: medium

### SE-14  The device acts only for an owner and workgroup its verified log shows
- where: `src/agent_runner/sessions/service.py` `SessionService.reconcile`, `_owner_member`, `_refuse_owner` (145-203); `src/agent_runner/terminal/requests.py` `readable` (129)
- names: agent_runner.sessions.service:SessionService.reconcile, agent_runner.sessions.service:SessionService._owner_member, agent_runner.sessions.service:SessionService._refuse_owner, agent_runner.sessions.service:OWNER_REFUSED, agent_runner.terminal.requests:readable
- kind: policy-check, admit
- decides: that a session the hub lists is not started when the workgroup is not assigned to this device or the owner has no explicit access in the verified membership log, and that a terminal request is refused for a person who cannot read the workgroup.
- inputs: the verified org log, the desired session, the request's user.
- hub knows today: the outcome (audit `runner.inbound_rejected` with `owner_not_member`); the hub applies the same rights on its side.
- two devices differ: only when their verified log copies differ in time; the refusal is loud and audited.
- verdict: stays
- why: a cryptographic check that protects the device from the hub (zero trust, boundary B2): the hub must not be able to run a session for someone outside the workgroup.
- adr538: none
- risk: low

### SE-15  What happens to a start cut short, a session the store lost and a child nobody started
- where: `src/agent_runner/sessions/service.py` `_interrupted` (236), `store_lost` (205); `src/agent_runner/subagents/controller.py` `Subagents.reconcile`, `_orphan`, `_interrupted` (846-918)
- names: agent_runner.sessions.service:SessionService._interrupted, agent_runner.sessions.service:SessionService.store_lost, agent_runner.sessions.service:INTERRUPTED, agent_runner.sessions.service:NO_LOCAL, agent_runner.subagents.controller:Subagents.reconcile, agent_runner.subagents.controller:Subagents._orphan, agent_runner.subagents.controller:Subagents._interrupted,
  agent_runner.subagents.controller:FRESH_S, agent_runner.subagents.controller:ORPHAN_REASON
- kind: fallback, threshold, local-state
- decides: that a start interrupted by a daemon restart fails `device_shutdown` (only a child whose request is still executing is taken up again, ADR-3021), that a session the hub lists but the store does not know is reported `failed` or `stopped`, that an unstarted child fails `agent_start_failed`, and that a child the hub does not list yet is not stopped for 60 s.
- inputs: local session rows and start tasks, the desired state, the device wall clock.
- hub knows today: the outcome; it then starts a successor by its own rules.
- two devices differ: the outcome of a restart depends on the device release; the 60 s rule guesses at a stale desired state by the device clock.
- verdict: moves
- why: the device should report what it has (which sessions it runs, which starts were cut); the hub decides whether to continue, fail or replace them.
- adr538: none
- risk: medium

### SE-16  The device decides whether sessions of a lost or stopped VM are suspended or failed
- where: `src/agent_runner/sessions/service.py` `vm_unreachable`, `vm_lost`, `vms_lost`, `vms_stopped` (295-378)
- names: agent_runner.sessions.service:SessionService.vm_unreachable, agent_runner.sessions.service:SessionService.vm_lost, agent_runner.sessions.service:SessionService.vms_lost, agent_runner.sessions.service:SessionService.vms_stopped, agent_runner.sessions.service:RESTING, agent_runner.sessions.service:STRANDED, agent_runner.sessions.service:STRANDED_START,
  agent_runner.sessions.service:DEVICE_RESTART, agent_runner.sessions.service:VM_LOST
- kind: fallback, policy-check
- decides: the fate of each session when its VM is unreachable, gone or found stopped: left as it is (a session that rests), `suspended` (to continue from a checkpoint) or `failed` with `guest_unreachable` / `device_shutdown`, by state and depth; on an unreachable VM, until its handling ended, every session fails that is not suspended or being resumed.
- inputs: VM rows after the VM reconciliation, session state and depth, and whether the VM is being handled as unhealthy (`VmManager.handles_unhealthy`, VM-25).
- hub knows today: the resulting transitions; its state machine (`src/agent_hub/sessions/derive.py`) accepts them and `src/agent_hub/sessions/recovery.py` and the failover area act on them.
- two devices differ: the same VM loss suspends a session on one release and fails it on another; whether work continues from a checkpoint or restarts depends on the device.
- verdict: moves
- why: the device should report "VM x is gone/stopped/unreachable" with the sessions on it; the hub derives each session's state and its successor.
- adr538: none
- risk: high

### SE-17  A session whose agent unit is missing three times is failed
- where: `src/agent_runner/startguard/liveness.py` `run_once`, `_end`
- names: agent_runner.startguard.liveness:run_once, agent_runner.startguard.liveness:_end, agent_runner.startguard.liveness:TICK_S, agent_runner.startguard.liveness:MISSES, agent_runner.startguard.liveness:WATCHED, agent_runner.startguard.liveness:REASON
- kind: measure-decide, threshold, schedule
- decides: that a session ends `failed` / `agent_exited` when its agent unit is absent at 3 reads 10 s apart.
- inputs: the active units of each VM (`limactl shell ... systemctl`), miss counts in memory.
- hub knows today: the outcome; it restarts the session with the unanswered instruction (`src/agent_hub/sessions/recovery.py`).
- two devices differ: the time to notice and the tolerance differ by release; counts restart with the daemon.
- verdict: moves
- why: reading the units stays (only the device can look into its VM); the report "unit absent since T" should go to the hub, which decides when the session counts as ended.
- adr538: none
- risk: medium

### SE-18  The session transition table and the failure reasons exist a second time on the device
- where: `src/agent_runner/sessions/records.py` `allowed` (138), `check_reason` (230), `FAILURE_REASONS` (49)
- names: agent_runner.sessions.records:allowed, agent_runner.sessions.records:check_reason, agent_runner.sessions.records:START_CHAIN, agent_runner.sessions.records:FAILURE_REASONS, agent_runner.sessions.records:STATES, agent_runner.sessions.journal:GUEST_ERROR_CODES
- kind: policy-check
- decides: which state changes are transitions at all and which failure reasons exist; anything else is dropped locally and never reaches the hub.
- inputs: the local session state, the new state and reason.
- hub knows today: the hub decides the same thing with its own table (`src/agent_hub/sessions/derive.py` `TRANSITIONS`, `contracts/enums/session-states.json`); a test compares the two.
- two devices differ: a device one release behind refuses a reason or transition the hub knows; the session stays `working` for ever (incident HOT-51 named in the code).
- verdict: removed
- why: once the device only reports and the hub's table decides, the second table is not needed; the device keeps only the idempotence of its own row.
- adr538: none
- risk: medium

### SE-19  Which failure reasons a guest may claim
- where: `src/agent_runner/sessions/journal.py` `_state_fields` (185-201)
- names: agent_runner.sessions.journal:_state_fields, agent_runner.sessions.journal:GUEST_FAILURES, agent_runner.sessions.journal:REFUSED_REASONS, agent_runner.sessions.journal:STATE_SPECIAL
- kind: policy-check
- decides: that a guest's `failed` report is accepted only with a reason of a closed list; a guest claiming `capacity_exhausted` or the like is refused (and the session then fails `guest_unreachable`).
- inputs: the guest journal record.
- hub knows today: nothing; it cannot tell a guest's report from the device's own.
- two devices differ: a reason added to the guest but not to an older runner turns a real failure into `guest_unreachable`.
- verdict: moves
- why: the device should pass the report on marked as "from the guest of VM x"; the hub holds the list of what a guest may claim (unsure: this is also a trust boundary towards the VM, which the device enforces today because only it knows the origin).
- adr538: none
- risk: low

### SE-20  Whether a turn counts as a delivered prompt of a person
- where: `src/agent_runner/sessions/journal.py` `turn_reason`, `platform_prompt`, `_apply_state` (307-413)
- names: agent_runner.sessions.journal:turn_reason, agent_runner.sessions.journal:platform_prompt, agent_runner.sessions.journal:_apply_state, agent_runner.sessions.journal:PLATFORM_TURN, agent_runner.sessions.journal:TYPED_TURN, agent_runner.sessions.journal:TURN_ENDS, agent_runner.sessions.records:TERMINAL_WAKE
- kind: policy-check, local-state
- decides: the reason of each `working` transition (`platform_prompt`, `typed_prompt` or none), and that a session woken for a terminal becomes `idle` instead of entering the start chain.
- inputs: the local tables `runner.platform_prompt`, `runner.prompt_delivery`, `runner.subagent_instruction`, `runner.operation`; `resume_reason` on the row.
- hub knows today: the reason; it counts only transitions without it as delivered prompts (`src/agent_hub/sessions/prompts.py`).
- two devices differ: after a store wipe or a move the local tables are empty, so a delivered prompt is reported as `typed_prompt` and the hub delivers it again, or the other way round.
- verdict: moves
- why: the device should report the accepted `prompt_id`; the hub knows which prompts it routed and which the platform wrote and classifies the turn itself.
- adr538: none
- risk: medium

### SE-21  A lost gateway credential is provisioned again at once
- where: `src/agent_runner/sessions/journal.py` `guest_error` (413-427)
- names: agent_runner.sessions.journal:guest_error, agent_runner.model.gateways:credential_missing
- kind: fallback
- decides: that on the guest error `credential_missing` the session's credential is put into the VM again without asking anyone.
- inputs: the guest journal record, the session's recorded access.
- hub knows today: the event `session.error {credential_missing}` only.
- two devices differ: none beyond SE-10; listed because it repeats that choice silently.
- verdict: removed
- why: with the central model relay the VM holds a session grant, not a credential; the renewal of a grant is the central executor's.
- adr538: P3
- risk: low

### SE-22  How much of a tool call or output is kept in an event
- where: `src/agent_runner/sessions/clip.py` `cap`, `clip`
- names: agent_runner.sessions.clip:cap, agent_runner.sessions.clip:clip, agent_runner.sessions.clip:FIELD_CAP, agent_runner.sessions.clip:MAX_BODY, agent_runner.sessions.clip:CAPPED, agent_runner.sessions.clip:FIELDS
- kind: threshold, policy-check
- decides: that tool input and result keep at most 8192 characters, and how an oversized body is cut to fit the 256 KiB event bound.
  Not part of this item: the reduction of a `session.tool` or `session.file` record to metadata before the cap (`agent_guest.contentfree`, owner decision of 2026-12-12), which is the contract's form of the record, applied alike by every guest and runner of the release - a file change has no patch to cap.
- inputs: the guest record, constants of the installed code.
- hub knows today: nothing (the content is sealed).
- two devices differ: the task history shows more or less of the same action depending on the device release.
- verdict: moves
- why: the cap is a platform setting; the hub should send it, and the party that seals the content applies it (the guest under ADR-538 section 4a).
- adr538: P7
- risk: low

### SE-23  When a slow read raises an alarm
- where: `src/agent_runner/sessions/readwatch.py` `ReadWatch._observe`
- names: agent_runner.sessions.readwatch:ReadWatch._observe, agent_runner.sessions.readwatch:ALARM_S, agent_runner.sessions.readwatch:REPEAT_S, agent_runner.sessions.readwatch:MEMORY
- kind: threshold, measure-decide
- decides: that a call picked up or answered after more than 30 s is an alert, audited at most once per session in 10 minutes.
- inputs: the record time (guest clock) against the device wall clock.
- hub knows today: the audit `runner.alert read_slow` with the value.
- two devices differ: alert volume differs by release; the comparison of two clocks differs by clock skew.
- verdict: moves
- why: the device should report the measured delay; the alert rule and its rate belong to central monitoring.
- adr538: none
- risk: low

### SE-24  Local order of work: start queue, journal priority lane, store retries
- where: `src/agent_runner/sessions/gate.py` `StartGate.turn`; `src/agent_runner/sessions/lookahead.py` `Lookahead.look` / `dispatch`; `src/agent_runner/sessions/start.py` `Starter._start` (270-289)
- names: agent_runner.sessions.gate:StartGate.turn, agent_runner.sessions.gate:StartGate.at_once, agent_runner.sessions.lookahead:FAST_KINDS, agent_runner.sessions.lookahead:BARRIER_KINDS, agent_runner.sessions.lookahead:DISPATCH_MAX_S, agent_runner.sessions.lookahead:MAX_DEFERRED, agent_runner.sessions.consume:PART_RECORDS, agent_runner.sessions.start:STORE_ATTEMPTS
- kind: schedule, retry-policy
- decides: that starts and resumes run all at once (a bound exists only as a brake, unset), that calls a session waits for overtake the rest of the VM's journal, and that a start is taken up again 3 times when the store gave no connection.
- inputs: the daemon's own queues and store pool.
- hub knows today: nothing; queue gauges go to metrics.
- two devices differ: latency only; no outcome differs unless someone sets the brake `at_once` in code.
- verdict: stays
- why: the order in which a device works off its own journal and store is the mechanics of its own processes; it carries out what was ordered and changes no outcome.
- adr538: none
- risk: low

### SE-25  Order, waiting and staleness of prompts are decided again on the device
- where: `src/agent_runner/prompts/deliver.py` `Deliverer.advance`, `_head`, `_checked_prompt` (550-640); `src/agent_runner/prompts/queue.py` `route`, `adopt_delivered`, `handed_after`, `earlier_unrouted`
- names: agent_runner.prompts.deliver:Deliverer.advance, agent_runner.prompts.deliver:Deliverer._head, agent_runner.prompts.deliver:Deliverer._checked_prompt, agent_runner.prompts.deliver:HOLD_S, agent_runner.prompts.deliver:SENDABLE, agent_runner.prompts.deliver:WORKING, agent_runner.prompts.queue:route, agent_runner.prompts.queue:adopt_delivered, agent_runner.prompts.queue:handed_after,
  agent_runner.prompts.queue:earlier_unrouted, agent_runner.prompts.verify:STALE
- kind: schedule, rank, threshold, policy-check, local-state
- decides: which routed prompt is handed over next (strict `scope_seq` order), that a prompt waits up to 60 s for an earlier one that is stored but not routed, that a prompt older than one already handed over is refused as stale, that a row stays with its old session until that session ended, and that the hub's "delivered" list does not override a local `pending`.
- inputs: the hub's routing, local delivery rows, stored prompt events, session states.
- hub knows today: the routing it sent and the outcome (`accepted`, audits `prompt_stale`); the hub keeps its own queue and delivered list (`src/agent_hub/sessions/prompts.py`).
- two devices differ: after a move the new device lacks the delivery rows, so the stale and hold rules judge differently; a prompt is refused on one device and delivered on the other.
- verdict: moves
- why: the hub owns the queue; it should send "deliver event E to session S now" in its order, and the device should hand over exactly that.
  The device keeps only the write-ahead row that prevents a double hand-over to its guest.
- adr538: none
- risk: medium

### SE-26  Prompts and routings are verified against the signed event
- where: `src/agent_runner/prompts/verify.py` `check_route`, `open_prompt`; `src/agent_runner/prompts/consumers.py` `keep_prompt`; `src/agent_runner/prompts/deliver.py` `route_one`, `_unverified` (328-409)
- names: agent_runner.prompts.verify:check_route, agent_runner.prompts.verify:open_prompt, agent_runner.prompts.consumers:keep_prompt, agent_runner.prompts.deliver:Deliverer.route_one, agent_runner.prompts.deliver:Deliverer._unverified, agent_runner.prompts.deliver:UNVERIFIED
- kind: policy-check
- decides: that a prompt reaches a session only when the stored event is signed by an author with `wg:write`, addresses the task, and the hub's routing names a main session of exactly that task, workgroup and position.
- inputs: the verified event, the verified log, the hub's routing.
- hub knows today: the outcome (audits `prompt_misrouted`, `prompt_unverified`, `author_not_writer`).
- two devices differ: only by the age of their verified log copy; refusals are audited.
- verdict: stays
- why: a cryptographic check that protects the device and the session from the hub (zero trust): the hub may only route, never make a session read another task's prompt.
- adr538: P7
- risk: low

### SE-27  When an idle session is suspended
- where: `src/agent_runner/prompts/deliver.py` `Deliverer.suspend_idle`, `_suspend_held` (895-970); `src/agent_runner/subagents/controller.py` `Subagents._full` (488); `src/agent_runner/subagents/turns.py` `Turns.due`, `_suspend`; `src/agent_runner/terminal/attached.py`; `src/agent_runner/sessions/lifetime.py` `marked_ids`
- names: agent_runner.prompts.deliver:Deliverer.suspend_idle, agent_runner.prompts.deliver:Deliverer._suspend_held, agent_runner.prompts.deliver:Deliverer.idle_since, agent_runner.prompts.deliver:SUSPENDABLE, agent_runner.subagents.controller:Subagents._full, agent_runner.subagents.controller:IDLE_S, agent_runner.subagents.turns:Turns.due, agent_runner.subagents.turns:Turns._suspend,
  agent_runner.terminal.attached:touched, agent_runner.config:Config.session_idle_seconds, agent_runner.sessions.lifetime:marked_ids
- kind: schedule, threshold, local-state
- decides: that a main session or subagent idle for `AGENT_RUNNER_SESSION_IDLE_SECONDS` (default 1800) is suspended, with exceptions (open prompt, the orchestrator's session, the main session the hub marks `orchestrator_kept` also before its pairing, an attached terminal, an older guest).
- inputs: idle times and attach counts kept in the daemon's memory, the device setting, local delivery rows, the hub's mark `orchestrator_kept` in the device state.
- hub knows today: the outcome (`suspended`); the hub has no idle setting of its own (no match for it in `src/agent_hub`).
- two devices differ: devices with different settings free memory at different times, so their capacity and the hub's placement differ; after a daemon restart every idle time starts again.
- verdict: moves
- why: when a session gives up its place is a platform policy; the hub should hold the idle time (it sees the `idle` transition) and order the suspend, with the device reporting "terminal attached".
- adr538: none
- risk: medium
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.idle.session_s`; `SESSION_IDLE_SECONDS` is not read.

### SE-28  The device switches a running session to another model
- where: `src/agent_runner/prompts/deliver.py` `Deliverer._new_model`, `_switch_target`, `_send_ready` (642-710)
- names: agent_runner.prompts.deliver:Deliverer._new_model, agent_runner.prompts.deliver:Deliverer._switch_target, agent_runner.prompts.deliver:Deliverer._send_ready, agent_runner.prompts.deliver:Deliverer.switched, agent_runner.prompts.deliver:DEFAULT_TARGET
- kind: choose, local-state, fallback
- decides: that an idle session is suspended and resumed on another model when the task's model changed or was cleared, and which model that is.
- inputs: `model_required` / `model_id_pref` of the desired state, the device's model catalog (`selection.choose_model`), the last resolution kept in the daemon's memory (`access.provisions(...).models`), the `switched` memory.
- hub knows today: the task's model it sent; the outcome through the next transition's `model_id`.
- two devices differ: after a daemon restart the memory is empty and a cleared task model is not applied; with different catalogs the "default" resolves to different models.
- verdict: moves
- why: the hub knows the task's model and the session's model; it should order "resume session S on model M" (pull request #818); `develop` #791 removed the switch of a running session, so of this code only `Deliverer._send_ready` is left, and the item closes with the package that names the model of a resumed session.
- adr538: P3
- risk: medium

### SE-29  Retries of a prompt hand-over to the guest
- where: `src/agent_runner/prompts/deliver.py` `Deliverer.backoff` (261, renamed by develop #706, which also calls it from `telegram.inbound`), `_head` (596-602), `_guest_refused` (877), `loop` (1065); `src/agent_runner/prompts/resume.py` `Resumer.rest`
- names: agent_runner.prompts.resume:Resumer.rest, agent_runner.prompts.resume:REST_S, agent_runner.prompts.deliver:Deliverer.backoff, agent_runner.prompts.deliver:Deliverer._guest_refused, agent_runner.prompts.deliver:BACKOFF_MIN_S, agent_runner.prompts.deliver:BACKOFF_MAX_S, agent_runner.prompts.deliver:TYPED_RETRY_S,
  agent_runner.prompts.deliver:PERIOD_S, agent_runner.prompts.deliver:REFRESH_TIMEOUT_S, agent_runner.prompts.deliver:GUEST_REFUSED
- kind: retry-policy, fallback
- decides: when a hand-over is sent again (1-30 s backoff, again after 150 s without a result), what the guest's refusal means (`state_conflict` kept, `not_found` routable again, anything else refused for good as `prompt_guest_refused`), and that a session whose prompt fell away reports its agent as ready (`idle`) or not running (`suspended`) after 30 s with nothing to hand over.
- inputs: guest answers (also the agent's ready report), row ages, the session's backoff state in memory.
- hub knows today: the outcome of a final refusal (audit).
- two devices differ: timing only; a repeat never delivers twice (the guest keys by `prompt_id`).
- verdict: stays
- why: a transport mechanic between the device and its own VM, made idempotent by the prompt ID; only the final refusal is an outcome and it is reported.
- adr538: none
- risk: low

### SE-30  Whether an interrupt the hub lists is still carried out
- where: `src/agent_runner/prompts/deliver.py` `Deliverer.interrupts` (436-460)
- names: agent_runner.prompts.deliver:Deliverer.interrupts, agent_runner.prompts.deliver:Deliverer.interrupted, agent_runner.prompts.queue:last_accepted, agent_runner.sync.hints:MAX_SKEW_S
- kind: policy-check, local-state, threshold
- decides: that an `interrupt_at` of the desired state is skipped when this daemon interrupted the session since, the guest accepted a prompt since (within the accepted clock skew), or the session no longer works.
- inputs: `interrupt_at` (hub time), the device wall clock, the last interrupt in memory, local delivery rows.
- hub knows today: its own `interrupt_at` (`src/agent_hub/sessions/controls.py`) and the later `idle` transition; not whether the device skipped it.
- two devices differ: with clocks apart by more than the skew, an interrupt hits the next turn or is dropped.
- verdict: moves
- why: the hub should name the turn to interrupt (the prompt that started it); the device then carries it out only for that turn, with no clock comparison.
- adr538: none
- risk: low

### SE-31  A prompt or instruction waits while the organization's credit is used up
- where: `src/agent_runner/prompts/deliver.py` `_resume_then_send` (729), `_send` (747), `wake_session` (983); `src/agent_runner/subagents/turns.py` `wake_child`
- names: agent_runner.prompts.deliver:Deliverer._resume_then_send, agent_runner.prompts.deliver:Deliverer._send, agent_runner.prompts.deliver:Deliverer.wake_session, agent_runner.subagents.turns:Turns.wake_child, agent_runner.billing.pause:deferred
- kind: admit
- decides: that a prompt is not handed over and a session is not woken while `billing.pause.deferred` says the credit is used up (the rule itself is in the billing area, other group).
- inputs: the credit state the device holds from the desired state.
- hub knows today: the credit itself; the hub decides the pause too and routes the prompt anyway.
- two devices differ: a device with a stale credit state holds a prompt back that another would deliver.
- verdict: moves
- why: the hub knows the credit; it should not route (or should route with "hold") instead of the device deciding per delivery.
  Listed here only as the place of use.
- adr538: none
- risk: medium

### SE-32  The sender line of a prompt is composed on the device
- where: `src/agent_runner/prompts/speaker.py` `for_prompt`, `person_line`, `previous_author`, `name_shared`, `imitates`, `for_child`
- names: agent_runner.prompts.speaker:for_prompt, agent_runner.prompts.speaker:person_line, agent_runner.prompts.speaker:previous_author, agent_runner.prompts.speaker:name_shared, agent_runner.prompts.speaker:imitates, agent_runner.prompts.speaker:IMITATIONS, agent_runner.prompts.speaker:for_child, agent_runner.prompts.speaker:child_line, agent_runner.prompts.speaker:clean_name
- kind: policy-check, local-state
- decides: what the session is told about who speaks: the name, "another member uses the same name", "the person instructing you changed" and the imitation warning.
- inputs: the verified author, profile events stored on this device, the previous accepted prompt of the task on this device, a fixed list of look-alike markers.
- hub knows today: nothing (only `via_agent`, which it sends).
- two devices differ: after a move the new device does not know the previous author, so "the person changed" is missing; a device with fewer stored profiles omits the same-name note; a newer marker list warns where an older one does not.
- verdict: moves
- why: the line is a security statement of the platform and must be the same everywhere; it should be made by the party that verifies and seals the prompt (ADR-538 section 4a), with the previous author from the task's history, not from one device's store.
- adr538: P7
- risk: medium

### SE-33  The device answers a release or cut request with `releasing`, `cutting` or `busy`
- where: `src/agent_runner/prompts/release.py` `Releaser._release`, `_between_turns`, `_cut`, `_cuttable`, `_take`, `_leave` (334-650); `src/agent_runner/sessions/moving.py` `Moves`
- names: agent_runner.prompts.release:Releaser.handle, agent_runner.prompts.release:Releaser._release, agent_runner.prompts.release:Releaser._between_turns, agent_runner.prompts.release:Releaser._cut, agent_runner.prompts.release:Releaser._cuttable, agent_runner.prompts.release:Releaser._common, agent_runner.prompts.release:Releaser._workvm_busy, agent_runner.prompts.release:Releaser._leave,
  agent_runner.prompts.release:JOBS_S, agent_runner.prompts.release:WITHDRAW_S, agent_runner.prompts.release:WITHIN_MAX, agent_runner.sessions.moving:Moves.closed, agent_runner.sessions.moving:Moves.refuses, agent_runner.sessions.moving:session_moving, agent_runner.sessions.moving:MOVING
- kind: admit, policy-check, local-state, threshold
- decides: whether a main session can leave this device now without losing work, and from then on refuses new calls and operations of the leaving sessions.
- inputs: the hub's request (`within_s`, `cut`, `prompt_event_id`), its own locks, running calls, jobs and browser actions, open operations, the turn it saw begin (memory), attach counts (memory), the device clock since it first read the request.
- hub knows today: the hub decides the move and asks (`capacity_move`, or `queue_move` for the move of a task whose work VM start is stuck (waited 600 s, before the runner's time-out of 900 s), ADR-953 decision 4: the device answers either alike, `release.answers`); it gets the outcome (`session_release`, `src/agent_hub/outbox/handlers_release.py`) but not the reason of a `busy`.
- two devices differ: none in policy as long as the list of SE-34 is equal; after a daemon restart the turn is unknown and every cut answers `busy` until the next turn.
- verdict: stays
- why: only the device can look, in one step and under its own locks, whether something runs in its VMs right now; it is a last-line interlock on a hub instruction that refuses loudly (`busy`) and reports.
  The reason of the refusal should be reported to the hub as well (today it is only a log line).
- adr538: none
- risk: medium

### SE-34  Which operations and tools count as an effect outside the platform
- where: `src/agent_runner/prompts/release.py` `READ_TYPES`, `START_TYPES` (112-135), `Releaser._effect_operations` (579); `src/agent_runner/sessions/moving.py` `NO_EFFECT_TOOLS`, `effect_of`
- names: agent_runner.prompts.release:READ_TYPES, agent_runner.prompts.release:START_TYPES, agent_runner.prompts.release:Releaser._effect_operations, agent_runner.sessions.moving:NO_EFFECT_TOOLS, agent_runner.sessions.moving:effect_of
- kind: policy-check
- decides: which operation types and work VM tools make a turn uncuttable because it may have changed something outside (every type not in the list counts as an effect).
- inputs: lists in the installed code (a test compares `READ_TYPES` with `contracts/ops/classes.json`).
- hub knows today: the classes exist as a contract; the hub does not send them.
- two devices differ: a new read type is an "effect" on an older device, so the same turn is cut on one device and answered `busy` on the other.
- verdict: moves
- why: the class of an operation is a platform fact; the hub should send it with the accepted operation (or the list in the desired state) so every device judges with the same list.
- adr538: none
- risk: medium

### SE-35  The device chooses the VM a session resumes on, or makes it wait
- where: `src/agent_runner/prompts/resume.py` `Resumer._place` (289-298), `_resume_once` (226-243)
- names: agent_runner.prompts.resume:Resumer._place, agent_runner.prompts.resume:Resumer._resume_once, agent_runner.prompts.resume:VM_FULL, agent_runner.prompts.resume:VM_REASONS, agent_runner.prompts.resume:Resumer.waiting, agent_runner.vm.lifecycle:Bond
- kind: choose, admit, fallback
- decides: whether a suspended session resumes on its own VM, moves to another VM of the workgroup (when its checkpoint is complete), or waits without any transition because its VM is full (`vm_full`) or, for a wake nothing of the hub follows, because the device has no room for its VM (`capacity_exhausted`).
- inputs: the session's VM, `vm_id_pref`, room per VM, the completeness of the checkpoint (`vm.lifecycle`, other group).
- hub knows today: nothing while the resume waits (no transition is written; only the hub's watchdog of undelivered prompts bounds it); afterwards the new `vm_id`.
- two devices differ: a prompt waits silently on a full VM while the hub shows the session `suspended` and has room elsewhere it could have used.
- verdict: moves
- why: where a session continues is placement; the hub should order "resume on VM x" or move the task, and the device should report "no room" instead of waiting on its own.
- adr538: none
- risk: high
- since #5920 (2027-01-02, rule E-110, ADR-5880): closed. The resume takes the VM the hub names or fails with the fact; nothing waits for room.

### SE-36  How often a resume is tried before the session fails
- where: `src/agent_runner/prompts/resume.py` `Resumer._resume_once` (258-277), `_store_busy` (209)
- names: agent_runner.prompts.resume:MAX_ATTEMPTS, agent_runner.prompts.resume:Resumer.attempts, agent_runner.prompts.resume:Resumer._store_busy, agent_runner.prompts.resume:Resumer._fail, agent_runner.prompts.resume:UNEXPECTED
- kind: retry-policy, threshold, local-state
- decides: that a resume whose guest is unreachable is tried 10 times and then fails the session with that reason; any other failure fails it at once.
- inputs: guest errors, the attempt count in the daemon's memory.
- hub knows today: `resuming` and the final outcome.
- two devices differ: the count restarts with the daemon; the number differs by release.
- verdict: moves
- why: the device should report each failed attempt; how long the platform keeps trying before it gives the task another place is the hub's.
- adr538: none
- risk: medium

### SE-37  Model preference when the hub does not list the session
- where: `src/agent_runner/prompts/resume.py` `desired_of` (118-145), `child_model` (148, at fc9d22e; #778 replaced `Resumer._child_model`), called from `Resumer._resume_once` (243) and from `src/agent_runner/startguard/reconcile.py` `_start_again` (160)
- names: agent_runner.prompts.resume:desired_of, agent_runner.prompts.resume:listed, agent_runner.prompts.resume:child_model, agent_runner.startguard.reconcile:_start_again, agent_runner.subagents.instructions:requested_model, agent_runner.model.policy:preference, agent_runner.model.policy:task_model
- kind: fallback, choose
- decides: which access preference and model a resumed session takes when the desired state has no entry for it: that of another entry of the same task and owner, else the recorded access, else `auto`; a child keeps the model its request named as a required model.
- inputs: the last desired state, the local session row, the local operation row of the `subagent.request`.
- hub knows today: nothing of the fallback.
- two devices differ: a resume between two desired states takes a guessed preference; the result differs from the hub's intent.
- verdict: moves
- why: a default the device uses because the hub sent none; the hub should send the preference and required model with the resume order (pull request #818).
- adr538: P3
- risk: medium

### SE-38  Whether a session continues an earlier one, and how
- where: `src/agent_runner/prompts/resume.py` `Resumer._resume` (300-348), `restarted` (382-394)
- names: agent_runner.prompts.resume:Resumer._resume, agent_runner.prompts.resume:restarted, agent_runner.prompts.resume:RESTART_LINE, agent_runner.prompts.queue:earlier_of_task
- kind: fallback, policy-check, local-state
- decides: that a session resumed on another VM is restored from a checkpoint by the amenders (or gets the emergency line "read the earlier messages"), that a child never moves (`vm_start_failed`), and whether a new session counts as "restarted" (from `resume_from`, or from the prompts stored on this device).
- inputs: the VM chosen, the hub's `resume_from`, locally stored prompt events (pruned after 24 h except the first accepted one).
- hub knows today: `resume_from` it sent; the outcome of a failed restore when it sent `restore_reports`.
- two devices differ: "restarted" judged from local prompts differs on a device that never saw the earlier prompts.
- verdict: moves
- why: the hub knows the task's history; it should say "continue from session L with checkpoint C" or "start fresh", and the device should carry that out (the restore itself is in the contexts area, other group).
- adr538: none
- risk: medium
- since #5920 (2027-01-02, rule E-110, ADR-5880): the VM is the hub's; the rest of the item is unchanged.

### SE-39  Opening a terminal wakes a suspended session
- where: `src/agent_runner/terminal/requests.py` `ready`, `wake`, `_attach` (145-187, 410); `src/agent_runner/prompts/deliver.py` `wake_session` (972)
- names: agent_runner.terminal.requests:ready, agent_runner.terminal.requests:wake, agent_runner.terminal.requests:WAKE_SECONDS, agent_runner.terminal.requests:PANE_STATES, agent_runner.terminal.requests:HOST_KEY_SECONDS, agent_runner.prompts.deliver:Deliverer.wake_session, agent_runner.prompts.resume:Resumer.wake
- kind: schedule, threshold, choose
- decides: that a suspended session is resumed (with the VM choice of SE-35) when a person's window asks for it, how long its pane is awaited (180 s from the start of the request, the resume included), and that it goes back to `suspended` when the wake could not be sent.
- inputs: the device request (the hub cannot read its body), local session state.
- hub knows today: the request's header and, later, the `resuming` transition with `terminal_wake`; the hub checks the person's right only at the pairing, after the wake.
- two devices differ: none in policy; the resume uses capacity the hub did not place.
- verdict: moves
- why: a resume is placement like any other; the hub should order it when it accepts the terminal request (it knows the session and the person's right), and the device then attaches.
- adr538: none
- risk: low
- since #5920 (2027-01-02, rule E-110, ADR-5880): the wake takes the VM the hub names; that a window wakes the session, and for how long, is unchanged.

### SE-40  Formal checks and target checks of every operation run on the device
- where: `src/agent_runner/operations/pipeline.py` `Pipeline._check` (500-540); `src/agent_runner/operations/checks.py` `check`, `effective`, `TYPES` (236-729); `src/agent_runner/operations/rules.py`; `src/agent_runner/subagents/target_checks.py`
- names: agent_runner.operations.pipeline:Pipeline._check, agent_runner.operations.checks:check, agent_runner.operations.checks:effective, agent_runner.operations.checks:TYPES, agent_runner.operations.checks:TRAILER_RE, agent_runner.operations.checks:PROTECTED_FIELD, agent_runner.operations.rules:protected, agent_runner.operations.rules:COMMIT_LIMITS,
  agent_runner.operations.rules:PULL_REQUEST_LIMITS, agent_runner.operations.rules:SECRET_PATTERNS, agent_runner.subagents.target_checks:instruct_check, agent_runner.subagents.target_checks:stop_check
- kind: policy-check, threshold, fallback
- decides: whether a requested operation is valid at all: parameter rules per type, the workgroup's repository allow-list, protected branches, no author trailers in a commit message, a push only of the task's own commit, the target of `subagent.instruct`/`stop`; it also fills defaults (`draft` from the settings).
  A subagent's model against the device's model catalog left the device on 2026-12-22 (ADR-1882 amendment of that day): the hub's check H4b alone decides it, the device checks the model ID's form only.
- inputs: the plaintext parameters (the hub cannot read them), the workgroup settings stored on this device, local operation rows, constants of the installed code.
- hub knows today: only `local_check` `passed`/`rejected` with the error code; the hub runs its own checks H1-H5 on metadata (`src/agent_hub/operations/register.py`, `src/agent_hub/operations/limits.py`).
- two devices differ: two releases accept different parameters, sizes or secret patterns; a device with older workgroup settings allows a repository or branch another refuses.
  This is a rights difference between devices.
- verdict: moves
- why: one party must check with one rule set; ADR-538 moves the GitHub pre-checks to the central executor (P4) and the formal checks of sealed parameters into the guest with their outcome as metadata (P7).
- adr538: P4, P7
- risk: high

### SE-41  Which workgroup settings apply, and the defaults without any
- where: `src/agent_runner/operations/settings.py` `keep`, `load`, `signed_in_time`, `DEFAULTS`, `UNREADABLE`; `src/agent_runner/operations/consumers.py` `keep_settings`
- names: agent_runner.operations.settings:keep, agent_runner.operations.settings:load, agent_runner.operations.settings:signed_in_time, agent_runner.operations.settings:DEFAULTS, agent_runner.operations.settings:UNREADABLE, agent_runner.operations.rules:DEFAULT_PROTECTED, agent_runner.operations.consumers:keep_settings
- kind: rank, fallback, threshold
- decides: which `settings.workgroup` event is the current one (latest signed time, then event ID; an event signed more than 120 s after the hub received it is refused), and what holds without one (every repository, no protected branch, pull requests as drafts) or with an unreadable one (no repository).
- inputs: verified events as they arrived on this device, the database clock.
- hub knows today: the events in ciphertext and their order; it cannot read them.
- two devices differ: a device that has not pulled the newest event checks with older settings (or the defaults); two devices allow different repositories for the same workgroup at the same moment.
- verdict: moves
- why: with the checks of SE-40 moved, the party that checks reads the settings once; until then the hub should at least tell the device which settings event is current (ID and position) so a device behind refuses instead of using an old list.
- adr538: P7
- risk: medium

### SE-42  Which operation types and request kinds exist is decided by the installed code
- where: `src/agent_runner/operations/pipeline.py` `Pipeline.enabled` (419), `_check` (523, 537); `src/agent_runner/operations/extensions.py` `NEEDS_PRECHECK`; `src/agent_runner/requests/service.py` `RequestService.start` (587-591)
- names: agent_runner.operations.pipeline:Pipeline.enabled, agent_runner.operations.extensions:NEEDS_PRECHECK, agent_runner.operations.extensions:OPERATION_ERROR_CODES, agent_runner.operations.extensions:known_code, agent_runner.requests.service:RequestService.start
- kind: admit, local-state
- decides: that an operation type without an executor (or required pre-check) on this device is rejected `unknown_type`, that a request kind without a handler is answered `upstream_error`, and that an error code unknown here becomes `upstream_error`.
- inputs: the executors, pre-checks and handlers discovered in the installed package.
- hub knows today: the outcome; the hub has its own type list (`src/agent_hub/operations/types.py`) but does not know what a device can do.
- two devices differ: during a rollout the same operation works on one device and is "unknown" on the other; a session that moved devices loses a tool.
- verdict: moves
- why: the device should report its abilities (types, kinds, version) and the hub should route work only to a device that has them, or refuse centrally with one message.
- adr538: P1
- risk: medium

### SE-43  Operations wait on the device for a GitHub connection or access
- where: `src/agent_runner/operations/pipeline.py` `Pipeline._hold`, `_start_hold`, `_waiting`, `_hold_reason`, `_access_wait` (645-819)
- names: agent_runner.operations.pipeline:Pipeline._hold, agent_runner.operations.pipeline:Pipeline._start_hold, agent_runner.operations.pipeline:Pipeline._waiting, agent_runner.operations.pipeline:Pipeline._hold_reason, agent_runner.operations.pipeline:Pipeline._access_wait, agent_runner.operations.pipeline:HOLD_S, agent_runner.operations.pipeline:HOLD_MAX,
  agent_runner.operations.pipeline:WAITING_EVERY_S, agent_runner.operations.pipeline:HOLD_CODES, agent_runner.operations.pipeline:ACCESS_RECHECK_S, agent_runner.operations.pipeline:SESSION_ENDED
- kind: schedule, threshold, admit, local-state
- decides: that a `github.*` operation whose check fails for a missing connection or access is held unregistered for 15 minutes, at most 3 per session, announced at most once a minute, checked again every 30 s or when a credential arrives on this device.
- inputs: the check's error code, the credential generation on this device, the device wall clock, local rows.
- hub knows today: nothing of the operation while it is held (it is not registered); only the `session.status` `waiting` event in ciphertext.
- two devices differ: the hold ends on the device that has the new credential cached and not on another; the hub cannot show or end a held operation.
- verdict: moves
- why: with the GitHub operations at the central executor the wait for a connection is central too; the hub should know the operation from its request on.
- adr538: P4
- risk: medium

### SE-44  Waiting for GitHub's quota, and background work gives way
- where: `src/agent_runner/operations/pipeline.py` `Pipeline._noted_check` (597-627), `_quota_wait` (653), `_attempts` (1153-1166); `github_waiting` (823) was removed by ADR-1316 work package P9a (pull request #1965), its only caller was the branch keeper
- names: agent_runner.operations.pipeline:Pipeline._noted_check, agent_runner.operations.pipeline:Pipeline._quota_wait, agent_runner.operations.pipeline:Pipeline._quota_until, agent_runner.operations.pipeline:QUOTA_HOLD_S, agent_runner.operations.pipeline:QUOTA_MARGIN_S, agent_runner.operations.pipeline:QUOTA_MIN_WAIT_S,
  agent_runner.operations.pipeline:UNAVAILABLE_RECHECK_S, agent_runner.operations.pipeline:TRANSIENT_CODES, agent_runner.operations.pipeline:GITHUB_WAITS
- kind: retry-policy, schedule, threshold, local-state
- decides: that an operation waits up to 2 hours for the quota's reset (not counted as an attempt) and is checked again 30 s after GitHub failed; until ADR-1316 P9a also that the branch keeper left GitHub alone meanwhile.
- inputs: the quota note of this device's GitHub client, the device wall clock, a map in the daemon's memory.
- hub knows today: the earliest end of a session's quota wait (`session_wait`, when the hub takes it); not the rule.
- two devices differ: two devices using the same GitHub account each wait and retry by their own view of one shared quota; after a daemon restart the map is empty.
- verdict: moves
- why: one account's quota is one shared resource; one party (the central executor) should schedule against it.
- adr538: P4
- risk: medium

### SE-45  When an operation expires
- where: `src/agent_runner/operations/pipeline.py` `Pipeline._register` (942-959), `_expire` (1064), `_accepted_age` (631), `process` (487)
- names: agent_runner.operations.pipeline:EXPIRY_S, agent_runner.operations.pipeline:ACCEPTED_EXPIRY_S, agent_runner.operations.pipeline:KEY_WAIT_S, agent_runner.operations.pipeline:Pipeline._expire, agent_runner.operations.pipeline:Pipeline._accepted_age, agent_runner.operations.pipeline:Pipeline._since_start
- kind: threshold
- decides: that an operation without a hub decision after 10 minutes ends `expired` / `hub_unreachable`, and that an accepted one older than 29 minutes is not executed any more.
- inputs: the row's age, the guest's `requested_at`, the device clocks.
- hub knows today: the hub decides the second one too: it expires an accepted operation after 30 minutes (found by search in `src/agent_hub/operations/jobs.py`, not read); the device copies that figure less a minute.
- two devices differ: if the hub's figure changes, a device with the old copy executes what the hub already expired, or drops what the hub still expects (the incident of 2026-12-07 named in the code was of this kind).
- verdict: moves
- why: both bounds should be sent by the hub (the first as a parameter the device applies while the hub is unreachable); the copy of the hub's own bound is not needed once the decision names its deadline.
- adr538: none
- risk: medium

### SE-46  Retries of a failed executor
- where: `src/agent_runner/operations/pipeline.py` `Pipeline._attempts` (1119-1171)
- names: agent_runner.operations.pipeline:Pipeline._attempts, agent_runner.operations.pipeline:RETRY_DELAYS, agent_runner.operations.pipeline:RETRY_AFTER_MAX_S
- kind: retry-policy, threshold
- decides: that a retryable failure is tried 3 more times after 2 s, 8 s and 30 s, and not at all when the service asks for more than 60 s.
- inputs: the executor's failure, its `retry_after`.
- hub knows today: `executing` and the final outcome; not the attempts.
- two devices differ: the same transient failure ends differently by release.
- verdict: moves
- why: how often the platform repeats an action against an outside service is policy; it should come with the accepted operation or sit with the central executor for the types it runs.
- adr538: P4
- risk: medium

### SE-47  An operation found `executing` after a restart fails, with or without the right to retry
- where: `src/agent_runner/operations/pipeline.py` `_interrupted` (179), `process` (491)
- names: agent_runner.operations.pipeline:_interrupted, agent_runner.operations.pipeline:INTERRUPTED_ACTIONS, agent_runner.operations.pipeline:INTERRUPTED
- kind: fallback, policy-check
- decides: that such an operation ends `failed` / `timeout` and is never run twice, but for `test.run`, `subagent.request` and `subagent.instruct`, which are taken up again (ADR-3021); retryable for most types and not retryable for the types of a fixed list (the Pages deploy and rollback types).
- inputs: the local row's state, a list in the installed code.
- hub knows today: the outcome.
- two devices differ: a new type with an outside effect is "retryable" on a device whose list does not name it yet, so the agent repeats a deployment.
- verdict: moves
- why: the device reports the fact "interrupted while executing"; whether a type may be repeated is the same class fact as SE-34 and should come from the hub.
- adr538: none
- risk: medium

### SE-48  The device does not execute what it rejected, and trusts only signed results
- where: `src/agent_runner/operations/pipeline.py` `Pipeline._contradicted` (1048); `src/agent_runner/operations/executors.py` `ask_person`, `book_done`; `src/agent_runner/operations/results.py` `original_outcome`, `_attested_results`; `src/agent_runner/operations/consumers.py` `keep_result`
- names: agent_runner.operations.pipeline:Pipeline._contradicted, agent_runner.operations.executors:ask_person, agent_runner.operations.executors:book_done, agent_runner.operations.results:original_outcome, agent_runner.operations.results:_attested_results, agent_runner.operations.results:own_commits, agent_runner.operations.records:shaped, agent_runner.operations.consumers:keep_result
- kind: policy-check
- decides: that an operation registered as rejected is never executed even when the hub answers `accepted`, that a subagent may not ask a person or book the task even when the hub accepted it, and that a duplicate's original or another device's commit counts only with the matching dedupe tag and the signed result event.
- inputs: the hub's decision, signed `operation.result` events, the dedupe tag.
- hub knows today: the outcome (`hub_contradiction` is a log line; the operation ends `failed`).
- two devices differ: no policy difference; the checks are cryptographic.
- verdict: stays
- why: checks that protect the device and the session from the hub (zero trust, boundary B2); they refuse loudly.
- adr538: none
- risk: low

### SE-49  Delivery of an operation's answer to the guest
- where: `src/agent_runner/operations/pipeline.py` `Pipeline._deliver`, `_gone` (1289-1351), `_duplicate` (1252)
- names: agent_runner.operations.pipeline:Pipeline._deliver, agent_runner.operations.pipeline:Pipeline._gone, agent_runner.operations.pipeline:ANSWER_ATTEMPTS, agent_runner.operations.pipeline:ANSWER_GIVE_UP_S, agent_runner.operations.pipeline:ANSWER_WINDOW_S, agent_runner.operations.pipeline:PENDING_AFTER_S, agent_runner.operations.pipeline:MCP_WAIT_S,
  agent_runner.operations.pipeline:DUPLICATE_POLL_S
- kind: retry-policy, threshold
- decides: how long and how often an answer is offered to the guest, and when it is given up (VM not running, session ended or moved, guest unreachable for 120 s).
- inputs: VM and session rows, guest errors, the pipeline clock.
- hub knows today: nothing; the operation's result is already at the hub.
- two devices differ: timing only; the result is not affected.
- verdict: stays
- why: a transport mechanic between the device and its own VM; the outcome was reported before.
- adr538: none
- risk: low

### SE-50  An idempotency key reused for other content is judged from the device's own rows
- where: `src/agent_runner/operations/register.py` `build` (230-239); `src/agent_runner/operations/records.py` `key_conflict` (219); `src/agent_runner/operations/dedupe.py` `WINDOWS`
- names: agent_runner.operations.register:build, agent_runner.operations.records:key_conflict, agent_runner.operations.dedupe:WINDOWS, agent_runner.operations.dedupe:dedupe_slot, agent_runner.operations.dedupe:SESSION_FIELD_TYPES
- kind: policy-check, local-state, threshold
- decides: that a request is rejected `params_invalid` when the task used the same key for another request of the type within the type's window, and which fields form the dedupe tag.
- inputs: `runner.operation` rows of this device, window lengths copied from `contracts/ops/dedupe-fields.json`, the workgroup key.
- hub knows today: the hub decides duplicates itself by tag and window (`src/agent_hub/operations/dedupe.py`, check H5); it does not see the key.
- two devices differ: after a task moved devices the earlier rows are missing, so the same key passes on the new device.
- verdict: moves
- why: the hub holds the slots of every device; the key (as a keyed tag) should be part of what the hub compares, so the rule holds across devices.
  Computing the tag stays with whoever holds the key.
- adr538: P7
- risk: medium

### SE-51  A drain set on the device holds every accepted operation but a new test run
- where: `src/agent_runner/operations/drain.py` `hold`, `holding`, `begin`, `end`; `src/agent_runner/operations/cli.py` `cmd_drain`, `cmd_resume`; `src/agent_runner/operations/pipeline.py` `Pipeline._execute` (1104-1114)
- names: agent_runner.operations.drain:hold, agent_runner.operations.drain:holding, agent_runner.operations.drain:begin, agent_runner.operations.drain:end, agent_runner.operations.drain:DRAIN_KEY, agent_runner.operations.drain:MAX_DRAIN_S, agent_runner.operations.cli:cmd_drain, agent_runner.operations.cli:cmd_resume, agent_runner.operations.cli:WAIT_S, agent_runner.operations.cli:MAX_WAIT_S
- kind: local-state, schedule, threshold
- decides: that no executor but that of a new test run starts on this device while a marker in its store is younger than 20 minutes; an operator sets and removes it with `agent-runner operations drain|resume` on the device.
- inputs: the marker `operations_drain` in `runner.sync_state`, the device wall clock.
- hub knows today: nothing; the operation stays `accepted` at the hub, which keeps placing sessions on the device and expires the operation after 30 minutes.
- two devices differ: a device left draining looks healthy to the hub while every new operation of its sessions but a test run hangs.
- verdict: moves
- why: a release is orchestrated centrally; the hub should mark the device as draining (stop placing, tell the device to start no executor) so the state is visible and ends centrally.
  The transaction lock that makes the drain exact stays on the device.
- adr538: none
- risk: medium

### SE-52  A subagent is started on the parent's device, on a VM the device chooses
- where: `src/agent_runner/subagents/controller.py` `Subagents.start_child` (313-356), `_in_task_vm` (367)
- names: agent_runner.subagents.controller:Subagents.start_child, agent_runner.subagents.controller:Subagents._in_task_vm, agent_runner.subagents.controller:child_desired, agent_runner.subagents.controller:ChildSpec, agent_runner.subagents.controller:Subagents.forget_started
- kind: choose
- decides: that the child runs on the device that executed the `subagent.request`, with the parent's VM as first preference and otherwise by the device's VM rules; a child of a test workgroup stays in the task's own VM.
- inputs: the hub's `child_session_id`, the parent's VM, room per VM on this device.
- hub knows today: that it accepted the request and named the child; it lists the child only in a later desired state and never chooses its device or VM.
- two devices differ: every subagent adds load to the parent's device whatever the load elsewhere; the hub's placement of new tasks reckons with room the children then take.
- verdict: moves
- why: a subagent is a session; the hub should place it like one (device and VM) when it accepts the request.
  This belongs to pull request #819.
- adr538: none
- risk: high
- since #5920 (2027-01-02, rule E-110, ADR-5880): closed for the VM: `child_vm` names it. The device of a child is the hub's already (ADR-1284).

### SE-53  Model access and model of a subagent
- where: `src/agent_runner/subagents/controller.py` `child_desired` (200-230), `model_refusal` (233-242)
- names: agent_runner.subagents.controller:child_desired, agent_runner.subagents.controller:model_refusal, agent_runner.model.access:walk, agent_runner.model.access:refusal
- kind: choose, fallback
- decides: the child's access preference (the parent's entry in the desired state, else the parent's recorded access) and model (the requested one as required, else the task's, else the parent's), and refuses the request when no access on this device serves the model.
- inputs: the desired state, the parent's row, the device's catalog and cached credentials.
- hub knows today: the task's model and the owner's preference; not the child's choice until its transition.
- two devices differ: as SE-10; a `subagent.request` with a model fails `model_not_allowed` on one device and runs on another.
- verdict: moves
- why: the same choice as SE-10 for a child; the hub should send it with the child's start (pull request #818).
- adr538: P3
- risk: medium

### SE-54  The subagent limits are checked on the device before the hub checks them
- where: `src/agent_runner/subagents/op_prechecks.py` `limits`; `src/agent_runner/subagents/limits.py` `depth_refusal`, `total_refusal`; `src/agent_runner/subagents/store.py` `counts`; `src/agent_runner/subagents/controller.py` `start_child` (320)
- names: agent_runner.subagents.op_prechecks:limits, agent_runner.subagents.limits:depth_refusal, agent_runner.subagents.limits:total_refusal, agent_runner.subagents.limits:of, agent_runner.subagents.store:counts, agent_runner.subagents.store:in_flight, agent_runner.model.gateways:platform_budget_spent
- kind: admit, policy-check, local-state
- decides: that a `subagent.request` is rejected locally (`limit_exceeded`) for depth or for the number of children of the task known on this device, and (`budget_exceeded`) when the device thinks the daily platform budget is spent.
- inputs: the `limits` section of the last desired state, local session and operation rows, the budget state on the device.
- hub knows today: the hub decides the same thing bindingly (check H4, `src/agent_hub/operations/limits.py`); a request that passes here may still be denied.
- two devices differ: the local count misses children started on another device; a device with an older desired state applies old limits.
- verdict: removed
- why: the hub decides the limits; the local pre-check only repeats them with less knowledge.
  The message naming the limit can come from the hub's denial.
- adr538: none (the budget part: P3)
- risk: medium

### SE-55  The runtime limit of a subagent is enforced on the device
- where: `src/agent_runner/subagents/controller.py` `Subagents.tick`, `_runtime_exceeded` (459-519); `src/agent_runner/subagents/rules.py` `child_limits`
- names: agent_runner.subagents.controller:Subagents._runtime_exceeded, agent_runner.subagents.controller:Subagents.tick, agent_runner.subagents.rules:child_limits, agent_runner.subagents.controller:TICK_S
- kind: threshold, schedule
- decides: that a child running longer than the hub's `subagent_max_runtime_seconds` since its creation is failed `runtime_exceeded` and stopped; the unit's own `RuntimeMaxSec` is the second line.
- inputs: the hub's setting (0 = none), the device wall clock, the child's creation time.
- hub knows today: the setting it sent and the outcome.
- two devices differ: only by clock and tick (1 s); when the hub sends no limit, the 8 h default of SE-11 applies.
- verdict: stays
- why: the device carries out a parameter the hub sent on its own processes (stopping a unit is something only the device can do); the default without a hub value is SE-11.
- adr538: none
- risk: low

### SE-56  A subagent whose turn ended is ended or failed by the device
- where: `src/agent_runner/subagents/controller.py` `Subagents._finish` (521); `src/agent_runner/subagents/turns.py` `Turns._turn_ended` (425)
- names: agent_runner.subagents.controller:Subagents._finish, agent_runner.subagents.controller:GRACE_S, agent_runner.subagents.turns:Turns._turn_ended, agent_runner.subagents.results:turn_end, agent_runner.subagents.controller:SETTLE_S, agent_runner.subagents.controller:SETTLE_MAX_S
- kind: policy-check, threshold, fallback
- decides: that a child on an older guest is stopped 2 s after its first turn ended, and that any child whose turn ended with `StopFailure` is failed `agent_exited`; also when a turn counts as settled (2 s, at most 30 s).
- inputs: the child's hook records read from the local outbox, the guest journal head, the daemon's clock.
- hub knows today: the outcome.
- two devices differ: the end rule depends on the guest version of the VM and the device release.
- verdict: moves
- why: the device should report the turn's end and how it ended; whether that ends the child is the hub's rule (the settling of the journal is a mechanic and stays).
- adr538: none
- risk: low

### SE-57  Order in which instructions reach a subagent
- where: `src/agent_runner/subagents/turns.py` `Turns.instruct`, `_hand_over` (182-262); `src/agent_runner/subagents/instructions.py` `ahead`, `LIVE`
- names: `agent_runner.subagents.turns:Turns.instruct`, `agent_runner.subagents.turns:Turns._hand_over`, `agent_runner.subagents.turns:HANDABLE`, `agent_runner.subagents.turns:WAIT_S`, `agent_runner.subagents.instructions:ahead`, `agent_runner.subagents.instructions:LIVE`
- kind: schedule
- decides: that instructions are handed over one per turn in the order their operations were created, and that a suspended child is resumed first (placement: SE-35).
- inputs: local instruction rows, the child's state, a lock per task.
- hub knows today: each `subagent.instruct` as an accepted operation and its result; not the queue.
- two devices differ: no outcome differs; the order is fixed by the operations' creation times.
- verdict: stays
- why: the device carries out operations the hub accepted, in their order, on its own VM, at the moment only it can see (the child's turn ended).
  The one-resume-per-task lock was split off as RV-09 by Review 2.
- adr538: none
- risk: low

### SE-58  Children end with their parent, and resting children end when their VM moves
- where: `src/agent_runner/subagents/turns.py` `Turns.parent_ended`, `rests`, `_rests`, `release`, `_release`, `kept_parents` (96-370); `src/agent_runner/subagents/vm_retire.py`
- names: agent_runner.subagents.turns:Turns.parent_ended, agent_runner.subagents.turns:Turns.rests, agent_runner.subagents.turns:Turns._rests, agent_runner.subagents.turns:Turns.release, agent_runner.subagents.turns:Turns._release, agent_runner.subagents.turns:kept_parents, agent_runner.subagents.turns:continued, agent_runner.subagents.store:parents_ended
- kind: policy-check, schedule
- decides: that a child is stopped once its parent ended, and that a suspended child of a resting parent is ended for good when its VM is switched to a new golden (it has no checkpoint and cannot move).
  For a parent without a session row on the device the hub decides whether it rests (`parent_rests` of the device state, ADR-093 addendum PR-4761).
  A job running in a work VM the child's end would delete keeps the child (ADR-093 addendum PR-5102), and so does one below it on any device (addendum PR-5503).
- inputs: local session rows of the whole line of ancestors, open prompts and pauses on this device, locks.
- hub knows today: the outcome (`stopped`); it does not order either end.
- two devices differ: none in policy; but a subagent is ended because of a maintenance step of the device, which the hub learns only afterwards.
- verdict: moves
- why: ending a session is the hub's order; the hub knows the parent ended and can order the children's stop, and a VM switch that costs a child should be asked for, not done.
- adr538: none
- risk: medium

### SE-59  How many reads of a session run at once
- where: `src/agent_runner/subagents/controller.py` `Subagents._query`, `_enter`, `_admit`, `_place` (672-764)
- names: agent_runner.subagents.controller:Subagents._admit, agent_runner.subagents.controller:Subagents._place, agent_runner.subagents.controller:MAX_READS_PER_SESSION, agent_runner.subagents.controller:PLACE_WAIT_S, agent_runner.subagents.controller:MAX_WAITING_READS_PER_SESSION, agent_runner.subagents.controller:WAITING_TOOLS, agent_runner.subagents.controller:RECORD_WAIT_S,
  agent_runner.subagents.controller:MAX_WAIT_S
- kind: admit, threshold
- decides: that a session has 4 places for reads (a fifth waits 5 s, then is refused) and 16 for waiting reads.
- inputs: counters in the daemon's memory.
- hub knows today: nothing (a refused read is only a log line; the audit records answered reads).
- two devices differ: an agent is refused "too many reads" on one release and not on another.
- verdict: moves
- why: a rate limit of the platform's tools; ADR-538 moves the read tools to the central executor, where the limit then sits.
- adr538: P7
- risk: low

### SE-60  The device ends a workgroup or itself only on verified evidence
- where: `src/agent_runner/assignments/teardown.py` `removals`, `stale_keys`, `apply_assignments`, `revoke`; `src/agent_runner/assignments/tasks.py` `run_revocation`; `src/agent_runner/assignments/reconcile.py` `gate`
- names: agent_runner.assignments.teardown:removals, agent_runner.assignments.teardown:stale_keys, agent_runner.assignments.teardown:apply_assignments, agent_runner.assignments.teardown:revoke, agent_runner.assignments.teardown:removed_everywhere, agent_runner.assignments.tasks:run_revocation, agent_runner.assignments.tasks:CONFIRM_S, agent_runner.assignments.reconcile:gate
- kind: policy-check, threshold
- decides: that sessions are stopped, VMs deleted and keys removed only when the verified log shows the unassignment, archive, removal or decertification, or when the hub refused the device's key for at least 60 s of repeated probes.
- inputs: verified org and platform logs, signed hub refusals, the host clock.
- hub knows today: the log entries (it stores them) and the resulting transitions.
- two devices differ: only in when each has verified the entry.
- verdict: stays
- why: a cryptographic check that protects the device from the hub: one wrong hub answer must never delete VMs and keys.
  The key deletion itself goes with the keys (ADR-538 P6, P7).
- adr538: P6, P7 (the keys only)
- risk: low

### SE-61  Each device plans which key wraps it creates for whom
- where: `src/agent_runner/catchup/plan.py` `plan`, `Memory`; `src/agent_runner/catchup/reconcile.py` `catch_up`, `upload`
- names: agent_runner.catchup.plan:plan, agent_runner.catchup.plan:Memory, agent_runner.catchup.plan:MAX_WRAPS, agent_runner.catchup.plan:RETRY_AFTER_S, agent_runner.catchup.plan:_cred_owners, agent_runner.catchup.reconcile:catch_up, agent_runner.catchup.reconcile:upload
- kind: choose, schedule, retry-policy, local-state
- decides: for which recipients and epochs this device wraps the keys it holds (at most 200 per run), and when a slot the hub refused is offered again (15 minutes or a new log head).
- inputs: the verified logs, the keys held, a memory of done and refused slots per daemon.
- hub knows today: the hub computes the same plan with the same functions (`crypto.log.catchup`, `GET /v1/orgs/{org}/catch-up`) and ignores wraps it already has.
- two devices differ: every key-holding device uploads the same wraps (harmless duplicates); a device on another release may plan wraps the hub refuses.
- verdict: removed
- why: after the strip a runner device holds no `cred` keys (P6) and no organization or workgroup keys (P7), so it has nothing to wrap; key holders are the clients and the central executor.
- adr538: P6, P7
- risk: low

### SE-62  Logs, key wraps and device requests are verified before anything is acted on
- where: `src/agent_runner/reconcile/logs.py` `sync_logs`, `refresh_org`, `_divergence`; `src/agent_runner/reconcile/wraps.py` `check`, `sync_wraps`; `src/agent_runner/requests/service.py` `RequestService.verify`, `judge` (383-548)
- names: agent_runner.reconcile.logs:sync_logs, agent_runner.reconcile.logs:refresh_org, agent_runner.reconcile.logs:_divergence, agent_runner.reconcile.logs:current_offer, agent_runner.reconcile.wraps:check, agent_runner.reconcile.wraps:sync_wraps, agent_runner.reconcile.wraps:former_agent, agent_runner.reconcile.wraps:REFRESH_TRIES, agent_runner.requests.service:RequestService.verify,
  agent_runner.requests.service:RequestService.judge, agent_runner.requests.service:EXPIRY_S, agent_runner.requests.service:EXPIRY_BY_KIND, agent_runner.requests.service:FUTURE_SKEW_S, agent_runner.requests.service:REFRESH_INTERVAL_S, agent_runner.requests.service:REFRESH_TRIES
- kind: policy-check, threshold
- decides: that an org stops acting on a log rollback or fork, that a wrap or request is refused unless the verified log entitles its author and this device, and that a request older than its life (15 minutes; 12 hours for a terminal) or more than 120 s in the future is refused.
- inputs: signed log entries, wraps and request envelopes; the device wall clock.
- hub knows today: the outcome (audits `runner.log_rollback`, `runner.log_fork`, `runner.inbound_rejected`); the request lifetimes exist at the hub as well (`src/agent_hub/requests/store.py` `TTL_BY_KIND`).
- two devices differ: a clock more than 120 s off refuses valid requests on that device; the copied lifetimes can drift from the hub's.
- verdict: stays
- why: cryptographic checks that protect the device from the hub (zero trust); they refuse loudly and audit.
  The lifetimes are a copied figure the hub could send, but the check itself must stay.
- adr538: P6, P7 (the wraps part goes with the keys)
- risk: low

### SE-63  When the device asks the hub for its instructions
- where: `src/agent_runner/reconcile/engine.py` `Engine.loop`, `Engine.run_once`
- names: agent_runner.reconcile.engine:Engine.loop, agent_runner.reconcile.engine:Engine.run_once, agent_runner.reconcile.engine:PERIOD_S
- kind: schedule
- decides: that the desired state is fetched every 30 s, on every hint and after every reconnect, and in which order the steps run (a failed step halts the run).
- inputs: the host clock, hints, the registered steps.
- hub knows today: each request for the state.
- two devices differ: latency of every hub decision (up to 30 s when a hint is lost); no outcome differs.
- verdict: stays
- why: a transport mechanic to reach the hub; the device has to pull because the hub is not trusted to push content.
- adr538: none
- risk: low

### SE-64  Which of two device requests of one person wins
- where: `src/agent_runner/requests/service.py` `RequestService.start` (570-596), `listed` (327), `process` (377-380)
- names: agent_runner.requests.service:RequestService.start, agent_runner.requests.service:RequestService.listed, agent_runner.requests.service:SLOTS, agent_runner.requests.service:MAX_SLOTS, agent_runner.requests.service:MISSING_LIMIT, agent_runner.requests.service:Incoming.slot
- kind: admit, rank, threshold, local-state
- decides: that at most one flow per owner, kind and slot runs (the newer request replaces the older, an older one is answered `busy`), that at most 200 flows of one owner and kind run, that a flow is abandoned when the hub did not list it twice in a row, and that a request active before a daemon restart is answered `device_shutdown`.
- inputs: the slot named in the decrypted body, header times, flows in the daemon's memory.
- hub knows today: the request headers; it fails the older chain of a kind itself but cannot read the slot.
  `MAX_SLOTS` copies `MAX_SUBSCRIPTIONS` of `src/agent_hub/credentials/records.py`.
- two devices differ: for kinds any device may answer, two devices each run "the one" flow of a slot; the copied bound can drift.
- verdict: moves
- why: the hub should arbitrate with the slot as request metadata, so one rule holds for all devices; for the credential kinds this arrives with the routing to the central executor.
- adr538: P1, P2 (the login kinds)
- risk: low

### SE-65  When a child that waits for the next try of a refused turn is suspended
- where: `src/agent_runner/subagents/turns.py` `Turns.expires`, `rest_waiting`, `_waits`; `src/agent_runner/subagents/controller.py` `Subagents._full`
- names: agent_runner.subagents.turns:RESTS_AHEAD_S, agent_runner.subagents.turns:RESTS_AT, agent_runner.subagents.turns:Turns.expires, agent_runner.subagents.turns:Turns.rest_waiting
- kind: schedule, threshold
- decides: that an idle child whose refused turn waits for its next try is suspended once its unit has used 7 of 8 parts of its runtime, and that it is not suspended when that try is due within 120 s.
- inputs: the runtime limit of the child's unit (`rules.child_limits` of the hub's subagent limits), the time of the newest resume this daemon made or of the child's creation, the host clock, the due time of the try in `runner.turn_retry`, an attached terminal.
- hub knows today: the try and its time, which it orders (`model.retry`), and the suspension once it is reported; not when the unit on the device started.
- two devices differ: no outcome differs; a restarted daemon counts from the child's creation and suspends a waiting child at most once too early.
- verdict: stays
- why: the limit is the runtime of the device's own unit, which ends the child with every queued instruction whatever the hub ordered; the device keeps its own process from doing that and changes nothing the hub decided: the turn stays open, and the hub's try resumes the child.
- adr538: none
- risk: low

### SE-66  When the end of a resting child for a move is held back for a job
- where: `src/agent_runner/subagents/turns.py` `Turns._ends_with`, asked in `rests` and `_release`, and `Turns._end`; `src/agent_runner/workvm/manager.py` `WorkVms.under_way`, `end_begins`, `end_marks`, `_held_for_jobs`, `_settle_unsure`, `_forget_ended`, `older_job`, `_runs_unknown`, `_leaves_out`, `_busy`, `OLDER_AGAIN_SECONDS`
- names: agent_runner.subagents.turns:JOBS_S, agent_runner.subagents.turns:Turns._ends_with, agent_runner.workvm.manager:OLDER_AGAIN_SECONDS, agent_runner.workvm.manager:WorkVms.older_job
- kind: local-state, threshold
- decides: that a resting child is not ended for the move of its VM while a job runs or starts for it or for a session below it, and that no answer of the work VMs within 5 s, or an unreadable one, counts as a running job.
  It also decides that no job starts any more for a session whose end for the move has begun, and that the task VM stays after such an end while a job runs in it.
  After a restart of the daemon it asks the work VMs every 5 s for the jobs of the daemon before, for the report to the hub (ADR-093 addendum PR-5608).
  A job list that may leave a running job out counts as one, and the rows of the work VMs keep the hold over a restart (addendum PR-5764).
- inputs:
  - the sessions below the child on this device (`store.below`), which end with it;
  - the state of the task's other sessions on this device: one that is `stopping` or has ended does not stay, so the task VM goes with the child (`records.staying`, which locks the row of the session that stays);
  - the jobs of this daemon with the session and the VM of each (`WorkVms.runs`), the calls under way that may start one (`WorkVms.job_calls`, `calls`) and the starts and requests in flight (`WorkVms.under_way`);
  - the work VMs the child's end would delete (`WorkVms.ending_with`) and their answer to the question for running jobs (`WorkVms.jobs_running`);
  - the hub's word that a job runs below the child on any device (`jobs_below` of the device state, ADR-093 addendum PR-5503).
- hub knows today: the jobs the device reports for a child whose parent runs elsewhere and for the sessions below that child, also over a restart of the daemon; not which work VMs an end deletes.
- two devices differ: no outcome differs; a child stays only on the device whose work VM runs the job.
- verdict: stays
- why: the fact is the state of the device's own work VMs directly before the end, which the hub's word is older than; the device only holds back an end that would destroy running work, and the decision to end the child for the move (SE-58) moves.
- adr538: none
- risk: low

### SE-67  Until when the answer about a child whose refused turn waits names the time of its next try
- where: `src/agent_runner/subagents/retries.py` `STARTS_S` (96), `turn_refused` (269-296)
- names: agent_runner.subagents.retries:STARTS_S
- kind: threshold
- decides: that the answer of `get_subagent_result` about a local child whose refused turn waits names the time of the next try only until 60 s after that time, and none afterwards.
- inputs: the time of the next try and of a hold behind another session's answer in `runner.turn_retry`, the host clock.
- hub knows today: the time of the try, which the device reports (`session_wait` with the cause `model_retry`); it applies the same bound itself for a parent on another device (`agent_hub.sessions.child_wait.wait_of` with `derive.RETRY_STARTS_S`).
  `STARTS_S` copies that value.
- two devices differ: the copied bound can drift from the hub's, so a parent on the child's device and one on another device are told different things about the same wait.
- verdict: moves
- why: the bound is a rule about what a session is told, not a property of the device, and the hub already holds it; the hub should name the wait of a local child as it names the one of a child on another device.
  The decision exists on `develop` since 9bf092c5 (#5063), and the inventory had missed it.
- adr538: none
- risk: low

## Notes

**Which items belong to the two running tasks**

- Pull request #818 (the hub chooses the subscription of a session): SE-10, SE-28, SE-37, SE-53; SE-21 falls away with it.
  The device's model catalog (`AGENT_RUNNER_MODEL_CATALOG`) was also read by the formal check of `subagent.request` (SE-40); since the ADR-1882 amendment of 2026-12-22 that check reads it no more, the hub's check H4b decides the model.
- Pull request #819 (one load score per device): SE-01, SE-02, SE-03, SE-04, SE-05, SE-08, SE-35, SE-52; SE-09 and SE-39 re-place sessions on the device and must use the same decision.

**The device chooses a VM in five places**

- Start (SE-08), start set up again (SE-09), resume (SE-35), subagent start (SE-52) and terminal wake (SE-39) all call `vm.lifecycle.VmManager.ensure_vm`, which is in another group's inventory.
  If only the start gets a hub-named VM, the other four keep overriding the hub's placement.
  Implement them together.

**One package: "the device reports facts, the hub derives the session state"**

- SE-13, SE-15, SE-16, SE-17, SE-18, SE-19, SE-20, SE-36 and SE-56 are the same change seen from nine places.
- The hub already has the state machine and the follow-up rules (`src/agent_hub/sessions/derive.py`, `retry.py`, `recovery.py`, `prompts.py`); what is missing is a report item for facts ("VM gone", "unit absent since", "start interrupted", "no progress since") instead of finished transitions.
- SE-18 can only be removed after that.

**Memory of the daemon that changes behaviour and is lost on restart**

- Idle times and attach counts (SE-27), the model-switch memory and last resolutions (SE-28), turns and effects for a cut (SE-33), resume attempts (SE-36), start watches and the "restarted once" set (SE-09), liveness misses (SE-17), quota waits (SE-44), admission holds and the rate window (SE-03, SE-05), catch-up memory (SE-61), carried-out interrupts (SE-30).
- Any item moved to the hub removes one of these; none of them is reported today.

**Lists and figures copied from contracts or from the hub into runner code**

- The transition table and failure reasons (SE-18), `READ_TYPES` (SE-34), the dedupe windows (SE-50), `ACCEPTED_EXPIRY_S` (SE-45), `EXPIRY_BY_KIND` and `MAX_SLOTS` (SE-62, SE-64), the operation error codes (SE-42), the parameter rules (SE-40).
- Tests compare most of them, which protects one release, not two devices on different releases during a rollout.

**Device settings that change behaviour across devices in this group**

- `AGENT_RUNNER_SESSION_IDLE_SECONDS` (SE-27), `AGENT_RUNNER_CPU_LOAD_MAX_PERCENT` (SE-04), `AGENT_RUNNER_MODEL_CATALOG` (SE-10, SE-28, SE-40, SE-53).
- `STORE_CONNECTIONS` only sizes the device's own store pool (no item).

**Transport mechanics and own-store housekeeping without an item**

- Reconnect and backoff towards the hub or the device's own VMs: the journal reader backoff of 1-30 s (`sessions/service.py`), the journal page protocol check (`sessions/consume.py`), the registrar backoff of 1-30 s (`operations/register.py`), `LISTEN_RETRY_S` (`operations/tasks.py`), `RESPOND_DELAYS` (`requests/service.py`),
  the transient hub codes of the attachment download (`prompts/attachments.py`).
- Housekeeping of the device's own store: `RETAIN_S` (24 h) and `PRUNE_BATCH` of `prompts/retention.py`; the store pool size and the exit watchdog of `lifecycle.py`.
- `sessions/agent_name.py` is the third copy of the automatic-name rule (also in the browser and the agent tool); it formats and decides nothing.
- `subagents/results.py` derives an instruction's result text from the local outbox only; `subagents/store.py` counts children known on this device only (used by SE-54).

**Dependencies on ADR-538**

- SE-40, SE-41, SE-50 and SE-59 need the party that reads plaintext (guest or central executor, P7) to exist before they can move; until then only the settings version (SE-41) and the class lists (SE-34, SE-47) can be sent by the hub.
- SE-43, SE-44 and SE-46 move with the GitHub operations (P4) and should not be rebuilt on the runner first.
- SE-61 and the key parts of SE-60 and SE-62 end with P6 and P7.

**Items marked as unsure**

- SE-05: display or decision.
- SE-19: trust boundary towards the VM against a hub-held list.
- SE-57: the per-task resume lock.
- SE-31 is only the place of use; the rule is in `billing/pause.py`, outside this group.
  The same holds for `model.access`, `model.policy`, `model.gateways`, `vm.lifecycle`, `vm.room` and `contexts.restore`, which this group calls but does not contain.

**Not verified in the hub**

- Whether the hub already receives the device's catalog version or abilities (relevant for SE-42).
- The exact hub file of the 30-minute expiry of an accepted operation: found by search (`src/agent_hub/operations/jobs.py`), not read.

Since WP-00 (2026-12-21, #1966) the settings of `config.MOVED_TO_HUB` named in this group are the hub's `decisions` (`hub.device_decision`, ADR-820); the device reads none of them.
