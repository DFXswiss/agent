# Runner logic inventory: additions of Review 2

Review 2 found items with the verdict `stays` whose own reasoning named a part that is a decision, and two modules
marked `none` that decide. Each such part is split off here as an item of its own with the verdict `moves` or
`removed`; the old items keep only what is a physical necessity (ADR-820 section 3). Line numbers refer to 695b191.

## Modules

`src/agent_runner/sync/lease.py` | RV-01
`src/agent_runner/workvm/capacity.py` | RV-02
`src/agent_runner/orgs/book.py` | RV-03
`src/agent_runner/mac/manager.py` | RV-04
`src/agent_runner/doctor/checks.py` | RV-05
`src/agent_runner/github/snapshot.py` | RV-06
`src/agent_guest/orchestrator.py` | RV-07
`src/agent_guest/sessions.py` | RV-08
`src/agent_runner/subagents/turns.py` | RV-09
`src/agent_runner/workvm/manager.py` | RV-10
`src/agent_guest/profiler.py` | RV-11
`src/agent_runner/workvm/browser_helper.py` | RV-12
`src/agent_runner/workvm/browser_live.py` | RV-12

## Items

### RV-01  Failover time of the work VM lease when the hub sent none
- where: `src/agent_runner/sync/lease.py` `failover_seconds` (27), `DEFAULT_FAILOVER_SECONDS` (23)
- names: `agent_runner.sync.lease:failover_seconds`, `agent_runner.sync.lease:DEFAULT_FAILOVER_SECONDS`
- kind: fallback
- decides: that the lease lasts 300 s when the desired state names no `failover_seconds`, a malformed one, or before the first desired state.
- inputs: the desired state's `failover_seconds`, a constant of the runner version.
- hub knows today: the hub owns the value (`AGENT_HUB_DEVICE_FAILOVER_SECONDS`) and may omit it; it does not know that the device then uses 300 s.
- two devices differ: a cut-off device goes on acting outside for sessions the hub already moved when the hub's time is shorter than 300 s, or stops too early when it is longer.
- verdict: moves
- why: the hub always sends `failover_seconds` in the desired state; without a valid value the device reports `decision_missing failover_seconds` and does not hold the lease, with no default of its own. Split from CT-31 by Review 2.
- adr538: none
- risk: medium

### RV-02  Work VMs are stopped to give a workgroup VM room
- where: `src/agent_runner/workvm/capacity.py` `reclaim` (37), `RECLAIM` (44)
- names: `agent_runner.workvm.capacity:reclaim`, `agent_runner.workvm.capacity:RECLAIM`
- kind: choose, schedule
- decides: that a workgroup VM that needs memory gets it at once from the warm pool and the idle work VMs, which are stopped for it.
- inputs: the MiB the VM area asks for (`vm/lifecycle.py`), the idle ranking of WV-12.
- hub knows today: the outcome through later capacity reports and `workvm.state` events; not that a workgroup VM was the cause.
- two devices differ: a task loses its running work VM because a workgroup VM started on that device; with another idle time or release it would have been kept.
- verdict: moves
- why: which kind of VM has priority and which work VM gives way for a new VM is the hub's order (`vm_orders` of WP-01 together with `workvm_orders` `stop` of WP-03); the device stops only what is ordered and refuses a VM that does not fit loudly. This is no memory emergency, so it is not the interlock of WV-13. Split from WV-13 by Review 2.
- adr538: none
- risk: high

### RV-03  "Private organization of its sole user" and "active user member" as access rules
- where: `src/agent_runner/orgs/book.py` `user_member` (404), `private_refusal` (411)
- names: `agent_runner.orgs.book:user_member`, `agent_runner.orgs.book:private_refusal`
- kind: policy-check
- decides: whether an org is the private org of its only active user (the gate of the main orchestrator's keys and of the hosted orchestrator's model access) and whether a person is an active user member of another org whose pool or identity may then be used.
- inputs: the device's verified copy of the organization logs.
- hub knows today: the hub derives the same facts from its copy (`agent_hub/log/state.py`); it does not learn the device's answer or its reason.
- two devices differ: a device behind on the log still treats an org as private or a person as member, and grants model access or keys another device refuses.
- verdict: moves
- why: these are business rules for granting access, not reader verification: the party that issues the access (the central executor of ADR-538 for keys and model access) applies them once and the device gets the result (`orchestrators[]` entry, `sessions[].model`, `operation.github_identity`). Split from CR-49 by Review 2.
- adr538: P3, P4
- risk: high

### RV-04  Which session may use which dedicated Mac
- where: `src/agent_runner/mac/manager.py` `Macs.mac_of` (794)
- names: `agent_runner.mac.manager:Macs.mac_of`
- kind: policy-check, choose
- decides: that a subagent reaches only the Mac of its own session, and a main session its own, else the task's.
- inputs: the local session row (`parent_id`, `task_id`), `runner.mac`.
- hub knows today: nothing of the resolution.
- two devices differ: only by release; a changed rule would give a subagent the task's Mac on one device and not on another.
- verdict: moves
- why: the hub names with the allocation (`operation.mac` with `box` and `scope`) the sessions that may use the box; the device looks up the allocation that names the calling session and answers `not_found` otherwise, without a rule about parents and tasks. Split from VM-47 by Review 2.
- adr538: none
- risk: low

### RV-05  The doctor's verdict thresholds for clock skew, queue age and guest stand
- where: `src/agent_runner/doctor/checks.py` `MAX_SKEW_S` (152), `check_hub` (616), `check_workvm_queue` (286), `check_guest_stand` (435)
- names: `agent_runner.doctor.checks:MAX_SKEW_S`, `agent_runner.doctor.checks:check_workvm_queue`, `agent_runner.doctor.checks:check_guest_stand`
- kind: threshold, measure-decide
- decides: that a clock skew of 5 s or more is `fail`, a work VM request waiting longer than `SLOW_QUEUE_SECONDS` is `busy` while the queue granted a request its VM (new, pool or resumed; `runner.sync_state` `workvm_granted`) within `WORKVM_QUEUE_SECONDS` and `stuck` otherwise (ADR-953), and VMs below the runner's minimum guest stand are `guest_unsupported`.
- inputs: one signed `GET /v1/device/state` (the hub's time), the store's queue and golden rows, the `runner.sync_state` key `workvm_granted` (the newest grant of the work VM queue), constants of the runner version.
- hub knows today: nothing of the results; a device that fails keeps receiving work.
- two devices differ: releases with other thresholds call the same state ok or fail, and only the person at the terminal sees it.
- verdict: moves
- why: the device reports the facts (skew, age of the oldest request, guest stand per VM) with its measurements; the hub judges them with thresholds it holds once (the alarms of WP-03, `decisions.min_guest` of WP-02) and decides whether the device gets work; the doctor prints the hub's verdict. Split from MI-40 by Review 2.
- adr538: none
- risk: medium

### RV-06  Scratch directories are removed by age
- where: `src/agent_runner/github/snapshot.py` `sweep` (105), `SCRATCH_MAX_AGE_S` (46)
- names: `agent_runner.github.snapshot:sweep`, `agent_runner.github.snapshot:SCRATCH_MAX_AGE_S`
- kind: threshold, schedule
- decides: that a scratch directory older than 2 h is removed, before every new snapshot, checkout, bundle or merge preparation.
- inputs: file times on the device's disk, the device's clock.
- hub knows today: nothing.
- two devices differ: an operation that waits longer than 2 h (a hold decided elsewhere) loses its kept blobs on this device; the 2 h are a second constant next to the pipeline's waiting times.
- verdict: removed
- why: the scratch of the GitHub executors leaves the device with ADR-538 P4; centrally a scratch directory lives as long as its operation is open (the expiry the hub sets, WP-08), so no age constant remains. Split from GB-38 by Review 2.
- adr538: P4
- risk: low

### RV-07  The guest ends a hosted orchestrator from its own view of the session
- where: `src/agent_guest/orchestrator.py` `Orchestrator.ended` (489), `Orchestrator.check` (506)
- names: `agent_guest.orchestrator:Orchestrator.ended`, `agent_guest.orchestrator:Orchestrator.check`
- kind: local-state, admit
- decides: that the tool is stopped and its key deleted when the session is stopped or failed, or when a control process starts and the session does not run; that a claimed one of a paused session is kept.
- inputs: the guest's session states, the record in `guest_meta`.
- hub knows today: the pairing; not the guest's decision to delete the key.
- two devices differ: the guest deletes the key although the hub still counts the pairing as live (or the reverse); the person must pair again.
- verdict: moves
- why: the hub owns the pairing and orders its end through the runner (the route `orchestrator/end`, `Orchestrator.end_pairing`); the guest reports that the session does not run, refuses relays for it (`relay`, `mcp_socket` do so already) and deletes the key only on the order. Split from GU-28 by Review 2.
- adr538: P4
- risk: low

### RV-08  A start lost over a restart of the control process is given the reason `agent_start_failed`
- where: `src/agent_guest/sessions.py` `SessionManager.reattach` (1233)
- names: `agent_guest.sessions:SessionManager.reattach`
- kind: measure-decide, fallback
- decides: that a `sandbox_ready` session whose pending start was lost fails with `agent_start_failed`.
- inputs: the guest's session states, the meta file of each run.
- hub knows today: the outcome (state, reason); `agent_start_failed` also marks a restored checkpoint as a start failure at the hub.
- two devices differ: a guest of another release reports another reason for the same event; the hub then retries or blames a checkpoint differently.
- verdict: moves
- why: the guest reports the fact (`start_lost`: the control process started again and the pending start is gone) and the hub maps it to the reason and the retry, with the mapping of GU-15; watching a running agent again and finishing a recorded stop or suspend stay mechanics. Split from GU-30 by Review 2.
- adr538: none
- risk: low

### RV-09  Only one child of a task resumes at a time
- where: `src/agent_runner/subagents/turns.py` `TASK_LOCK` (82), used in `Turns._hand_over` (226) and the wake of a child (528)
- names: `agent_runner.subagents.turns:TASK_LOCK`
- kind: schedule, local-state
- decides: that resumes and wakes of the children of one task run one after another on this device.
- inputs: a lock per task in the daemon's memory.
- hub knows today: nothing.
- two devices differ: no outcome differs; a second child waits longer on a device that serializes.
- verdict: removed
- why: the lock is a local brake on the placement work of SE-35; when the hub orders each resume with its VM (`session_orders` `resume`, WP-07) the device has no placement to serialize and the lock goes. Split from SE-57 by Review 2.
- adr538: none
- risk: low

### RV-10  Time limit of a `workvm_browse` page
- where: `src/agent_runner/workvm/manager.py` `BROWSE_TIMEOUT` (266), used at 3913
- names: `agent_runner.workvm.manager:BROWSE_TIMEOUT`
- kind: threshold
- decides: that a `workvm_browse` call is ended after 120 s.
- inputs: a constant of the runner version.
- hub knows today: nothing.
- two devices differ: only between runner versions; the same slow page succeeds on one and times out on another.
- verdict: moves
- why: the time limit of a tool call is a product limit, not a transport timeout: the hub sends it with the limits of WP-03 (`decisions.workvm`, next to the time limits of a test run) and the device ends the job at that bound. Split from WV-34 by Review 2.
- adr538: none
- risk: low

### RV-11  Default duration and sampling rate of a profile
- where: `src/agent_guest/profiler.py` `DEFAULT_SECONDS` (48), `DEFAULT_RATE` (50), applied in `parse_options` (117)
- names: `agent_guest.profiler:DEFAULT_SECONDS`, `agent_guest.profiler:DEFAULT_RATE`
- kind: fallback
- decides: that a record request that names no `seconds` or `rate` runs 30 s at 100 samples per second.
- inputs: the request body, constants of the guest version (the module also runs in the runner process for a host profile).
- hub knows today: it routes and audits the device request; not the values the device filled in.
- two devices differ: the same request gives profiles of other length and resolution on guests of other releases.
- verdict: moves
- why: the hub fills in its own default when the operator named none and always sends `seconds` and `rate`; a record request without them is refused with `decision_missing`. `MAX_SECONDS`, `MAX_RATE` and the size bounds stay as bounds of the device. Found by Review 2 in a module marked `none`.
- adr538: none
- risk: low

### RV-12  Parameters of the live picture
- where: `src/agent_runner/workvm/browser_helper.py` `STREAM_FPS` (40), `STREAM_QUALITY` (41), `STREAM_WIDTH` (42), `stream_argv` (56); `src/agent_runner/workvm/browser_live.py` `MAX_FPS` (49), `DEFAULT_KBPS` (52)
- names: `agent_runner.workvm.browser_helper:STREAM_FPS`, `agent_runner.workvm.browser_helper:STREAM_QUALITY`, `agent_runner.workvm.browser_helper:STREAM_WIDTH`, `agent_runner.workvm.browser_live:MAX_FPS`, `agent_runner.workvm.browser_live:DEFAULT_KBPS`
- kind: threshold, fallback
- decides: that the live picture is captured at 5 frames per second, JPEG quality 60 and width 1280, posted at most 5 times per second, and paced at 1000 kbit/s until the hub's first answer names a rate.
- inputs: constants of the runner version.
- hub knows today: it decides the lease and the wished kbps (`src/agent_hub/stream/browser.py`); not the frame rate, quality, width or the starting rate.
- two devices differ: other picture quality and smoothness for viewers between runner versions.
- verdict: moves
- why: these are product parameters of the picture: the hub sends them with the stream's lease (`fps`, `quality`, `width` next to `kbps`), and the device starts no stream before the answer names them. `STREAM_WIDTH` as upper bound of a frame header in the answer check follows the sent width. Split from WV-35 and from a module marked `none` by Review 2.
- adr538: P7
- risk: low
