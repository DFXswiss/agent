# Runner logic inventory: work packages

The 487 items with the verdict `moves` or `removed` (the ten area files and the fourteen files `additions-*.md`) are cut into 35 packages plus the two that exist as tasks of their own (WP-SUB, WP-LOAD); the 95 `stays` items are in none.
The cut follows the files, not the item prefixes: every file under `src/agent_runner`, `src/agent_guest`, `src/agent_hub` and `contracts/` is named by exactly one package, and each package is one pull request.
WP-00 is the foundation: it owns the shared hub files (the composer of the desired state, the session entries, the registration answer of an operation, their contracts and enums) and adds three registries, so that every later package only adds files of its own area (`<area>/decisions.py`, `<area>/session_decisions.py`, `<area>/operation_decisions.py`) and consumes the rest.
Where an item names a function in a file that another package owns, the item's package makes that edit itself, after the owner's package is merged, and removes the item's names from its own allow-list file in the same pull request;
it lists the owner under `depends on`, so two packages edit the same file only one after the other, never at the same time (the complete list is at the end of "Order and parallel lanes").
`config.py` follows one rule of its own: WP-00 removes every deciding runner setting from `config.NAMES` and serves it from the hub's `decisions`, also the settings of items of other numbered packages, and its allow-list file holds their entries (the four settings of MI-02 stay with WP-LOAD, #819, as said below);
the credential settings that ADR-538 section 6 refuses at the strip are removed by WP-32 (after P6), whose file holds theirs; no other package edits `config.py`.
Items whose move is already part of ADR-538 name its package (P1-P7) under `depends on`: the function moves with that package, and the package here adds only what rule E-76 asks beyond it - one decision made centrally instead of one per device.
The guard `tests/platform/test_runner_decisions.py` exists already (ADR-820 section 6); its allow-list is one file per package, `tests/platform/runner_decisions/<package>.json` with the package's own `ceiling`, so every package removes only the entries of its own file and lowers only its own ceiling, and no two packages edit the same file or line of the guard.
A package changes only its own rows of the inventory as well (its items' rows and its row in the package table); the figures of the inventory are those of its date and are not updated by the packages.
Every package also meets one acceptance criterion beyond its own list: each decision record (ADR) that placed one of its items on the device gets the status note "Amended by ADR-820" in the package's pull request (ADR-820 section 7).
The order is WP-00 first, then the packages without an ADR-538 dependency, then each remaining package as soon as the ADR-538 package it names is live.

## Packages

### WP-00  Foundation: the `decisions` of the desired state, and the device settings that become its fields
- items: MI-01, MI-03, MI-04, MI-05, MI-06, MI-07, MI-08, MI-10
- files: `src/agent_runner/cli.py`, `src/agent_runner/config.py`, `src/agent_runner/decisions/__init__.py` (new), `src/agent_runner/decisions/reconcile.py` (new), `src/agent_runner/lifecycle.py`, `src/agent_runner/login/profile.py`, `src/agent_runner/doctor/cli.py`, `src/agent_runner/selfcheck/check.py`, `src/agent_runner/runner_raises/ADR-820.json` (the raise),
  `src/agent_runner/vm/pool.py`,
  `src/agent_runner/vm/lifecycle.py`, `src/agent_runner/vm/cli_pool.py`,
  `src/agent_runner/subagents/controller.py`, `src/agent_runner/subagents/turns.py`, `src/agent_runner/enroll/org.py`, `src/agent_runner/enroll/platform.py`, `src/agent_hub/device/state.py`, `src/agent_hub/device/decisions.py` (new), `src/agent_hub/device/enroll.py`, `src/agent_hub/device/runner_version.py`, `src/agent_hub/runner_raises/ADR-820.json`,
  `src/agent_hub/platform/routes.py` (the two routes), `src/agent_hub/registry.py`,
  `src/agent_hub/sessions/device_state.py`, `src/agent_hub/operations/register.py`,
  `src/agent_hub/audit/actions.py`, `src/agent_hub/audit/detail_schemas.py`, `src/agent_hub/backup/tables.py`, `src/agent_hub/storage/bounds.py`, `src/agent_hub/storage/history.py`, `src/agent_hub/outbox/bodies.py` (`runner.alert` `names`), one call in `src/agent_hub/outbox/handlers_audit.py` (WP-12's file, edited before it:
  the carry of a former operator root), `contracts/api/device-state.response.json`,
  `contracts/api/device-operations.response.json`, `contracts/api/platform-decision.request.json`, `contracts/api/platform-decision.response.json`, `contracts/api/org-device-operator-root.request.json`, `contracts/api/org-device-operator-root.response.json`, `contracts/api/INDEX.json`, `contracts/audit/device.decision.json`, `contracts/audit/runner.alert.json`, `contracts/outbox/objects.json`,
  `contracts/enums/error-codes.json`, `contracts/enums/audit-actions.json`,
  one new hub migration (`device_decision`: platform default, default per device kind and override per device), the E2E orchestrator's runner settings (`e2e/platform/orchestrator`)
- hub decides: the hub stores every former device setting per device (platform default, default per device kind, override per device) and sends the values in the desired-state field `decisions` next to the flag of ADR-538 P1:
  `vm_size` (`cpus`, `memory_mib`, `disk_gib`),
  `idle` (`session_s`, `vm_s`, `workvm_s`, `workvm_keep_stopped_s` (no decision any more since ADR-5898 step 3), `browser_s`, `mac_s`, `mac_lost_s`), `queue` (`workvm_s`, `mac_s`), `pool` (`session`, `workvm`), `workvm` (`max_size`), `context` (`interval_s`, `workspace_mib`, `transcript_mib`, `wait_s`), `log_max_mib`, `browser` (`live_max_kbps`, `search_url`),
  `guest_operator_root`; it also adds the three registries every later package uses instead of editing a shared file - `<area>/decisions.py` (fields of `decisions`),
  `<area>/session_decisions.py` (fields of a `sessions[]` entry) and `<area>/operation_decisions.py` (fields of an operation's registration answer) - declares the fields of all packages in the two contracts as optional, adds the code `decision_missing` to the enums, and gives the device one reader, `agent_runner.decisions.require(field)`;
  a platform operator sets a value per platform, kind or device and an organisation's device admin sets `guest_operator_root` of their own device, both audited (`device.decision`)
- depends on: none
- acceptance: `config.py` no longer reads the moved variables and holds no default for them; a set one changes nothing and is named once at the daemon's start (`runner.config_moved name=<NAME>`), never `config_invalid` - the installation wrote `GUEST_OPERATOR_ROOT` into every platform device's service environment (`service install --profile`), so a refusal would stop every daemon at the update;
  `Config` serves the values of the last verified desired state through `decisions.require`, read where a value is used, so a VM manager without a value keeps running VMs alive; two devices with different `runner.env` files run with the same values;
  a desired state without `decisions` leaves running work alone and refuses new work with `decision_missing decisions`; no other package's allow-list file or ceiling is changed except the move of MI-14's entries to WP-02, which keeps their count; a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own;
  the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-00.json` and its `ceiling` is lowered by the same count, and `CONTEXT_CACHE_MIB` moves to `tests/platform/runner_decisions/not-decisions.json` (a bound of the device's own disk, no decision);
  a device keeps an explicit former `GUEST_OPERATOR_ROOT` that differs from its kind's default (`on` on an organisation's device, `off` on a platform device): its runner reports it once per start (`runner.alert guest_operator_root_on` or `guest_operator_root_off`) and the hub writes the device's override once while the device has none, audited with the device as actor

### WP-01  The hub names the VM of a session and orders the life cycle of session VMs
- items: VM-06, VM-08, VM-09, VM-10, VM-11, VM-12, VM-13, VM-14, VM-15, VM-16, VM-17, VM-18, VM-19, VM-21, VM-24, VM-25, VM-26, VM-37, VM-57
- files: `src/agent_runner/threads.py`, `src/agent_runner/vm/capacity.py`, `src/agent_runner/vm/cli_cordon.py`, `src/agent_runner/vm/cli_replace.py`, `src/agent_runner/vm/lifecycle.py`, `src/agent_runner/vm/lima.py`, `src/agent_runner/vm/pool.py`, `src/agent_runner/vm/records.py`, `src/agent_runner/vm/room.py`, `src/agent_runner/vm/tasks.py`, `src/agent_hub/placement/service.py`,
  `src/agent_hub/placement/routes.py`, `src/agent_hub/placement/vm_orders.py` (new), `src/agent_hub/outbox/handlers_vm.py`
- hub decides: the hub keeps the VMs of every device as rows and decides from the reported measurements: `sessions[].vm` (the VM a new, resumed or child session runs on, or `wait` with its reason), the desired-state list `vm_orders` (`create` with size and golden, `stop`, `restart`, `rebuild`, `delete`, `cordon`, `replace`, each with an ID the device reports back), which idle VM gives room,
  the pool VMs as ordinary `create` orders, and the retry schedule of clone and restart as fields of the order (`attempts`, `backoff_s`); `guest_operator_root` and `vm_size` come from WP-00
- depends on: WP-00, WP-LOAD
- acceptance: the device creates, stops and deletes a VM only on an order and reports each outcome with the order ID; it chooses no VM, no size and no victim and keeps no cordon or set-aside state of its own; a hypervisor that cannot carry an order fails it visibly (`vm_order_failed` with the cause), never by taking another VM; `agent-runner vm cordon` and `vm replace` become requests to the hub;
  a session entry without `vm` is refused with `decision_missing sessions.vm`; a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-01.json` and its `ceiling` is lowered by the same count

### WP-02  The hub names the image version, orders golden switches and updates of the device
- items: VM-30, VM-31, VM-32, VM-33, VM-34, VM-36, VM-38, VM-39, MI-14, MI-35, MI-36, MI-37
- files: `src/agent_runner/install/daemons.py`, `src/agent_runner/install/preflight.py`, `src/agent_runner/install/root.py`, `src/agent_runner/install/runnerctl.py`, `src/agent_runner/install/state.py`, `src/agent_runner/install/update.py`, `src/agent_runner/vm/cli.py`, `src/agent_runner/vm/demand.py`, `src/agent_runner/vm/extensions.py`, `src/agent_runner/vm/golden.py`,
  `src/agent_runner/vm/golden_cleanup.py`, `src/agent_runner/vm/golden_switch.py`, `src/agent_runner/vm/guest_stand.py`, `src/agent_runner/vm/on_demand.py`, `src/agent_runner/vm/reconcile.py`, `src/agent_hub/vmswitch/service.py`, `src/agent_hub/vmswitch/device_state.py`, `src/agent_hub/vmswitch/routes.py`, `src/agent_hub/vmswitch/images.py` (new)
- hub decides: `decisions.image` (the digest of the golden and of the work image every device must run, and which older images are kept), `vm_switch[]` entries that name per VM the moment, the sessions to pause, the children to end and the sessions that may move without state (`forced`, `outgrown`) with the retry schedule (`attempts`, `retry_s`), `decisions.min_guest` (the minimum guest stand,
  used by the hub before it places a session), `decisions.runner_release` (the release an own device updates to and whether it rolls back), `decisions.build` (build a golden or work image now) and the minimum hardware of a device as a check of the hub at enrollment
- depends on: WP-00, WP-01
- acceptance: `GOLDEN_TEMPLATE` and `WORKVM_TEMPLATE` (MI-14) name no source of the device's own (they are paths the installer and the release update write: the hub's `decisions.image` decides the version); the device builds, switches, updates and deletes an image only when the desired state names it and reports version, progress and checkpoint facts;
  no device timer starts a switch, an update or a rollback; a VM does not go away while the hub lists a final checkpoint of it as open;
  an image digest the device cannot build from its signature-checked sources fails loudly (`image_unavailable`); a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own;
  the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-02.json` and its `ceiling` is lowered by the same count

### WP-03  Work VMs: the hub owns the queue, the sizes, the scope and the life cycle
- items: WV-01, WV-02, WV-04, WV-05, WV-06, WV-07, WV-08, WV-09, WV-12, WV-15, WV-16, WV-17, WV-23, WV-24, WV-26, WV-27, WV-28, WV-37, WV-44, RV-02, RV-10
- files: `src/agent_runner/workvm/cli.py`, `src/agent_runner/workvm/image.py`, `src/agent_runner/workvm/manager.py`, `src/agent_runner/workvm/reconcile.py`, `src/agent_runner/workvm/records.py`, `src/agent_runner/workvm/service.py`, `src/agent_runner/workvm/session_state.py`, `src/agent_runner/workvm/testrun.py`, `src/agent_hub/workvm/queue.py` (new), `src/agent_hub/workvm/decisions.py` (new),
  `src/agent_hub/workvm/operation_decisions.py` (new), `src/agent_hub/monitoring/vm_queue.py`, one new hub migration (`workvm_request`)
- hub decides: the hub keeps the queue of `workvm.request` and of implicit starts for all devices (order, deadline, wait estimate, place kept or not) and sends with each operation the result:
  `operation.workvm` (`vm`, `size`, `scope`, `image`, `replace`, `evict`), the size catalogue and default size as `decisions.workvm.sizes`, idle stop, keep time and deletion as `workvm_orders` (`stop`, `delete`), the credit stop per VM, which VMs and test runs are continued after a daemon restart, what happens to a failed start or resume (`delete`, `keep`, `retry` with `attempts`),
  the time limits and log size of a test run as fields of `test.run`, and the alarm thresholds as `decisions.workvm.alarms`
- depends on: WP-00, WP-04, WP-LOAD
- acceptance: a tool call starts no VM by itself: the device asks the hub and carries out the answer; the device holds no queue, evicts nothing and stops or deletes a work VM only on an order; the same request gets the same size and the same deadline on every device; a size the hardware cannot start fails loudly instead of being shrunk;
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-03.json` and its `ceiling` is lowered by the same count

### WP-04  Browser VMs and screen connections: start, idle time, restart and record limits from the hub
- items: WV-30, WV-31, WV-32, WV-33, VM-56, RV-12
- files: `src/agent_runner/vnc/requests.py`, `src/agent_runner/workvm/browser.py`, `src/agent_runner/workvm/browser_live.py`, `src/agent_hub/vnc/routes.py`, `src/agent_hub/vnc/decisions.py` (new), `src/agent_runner/workvm/browser_helper.py`
- hub decides: whether a `browser_*` call may open a browser implicitly and its idle time as fields of the operation (`operation.browser`: `open`, `idle_s`), the search URL from `decisions.browser.search_url` of WP-00 (absent means the tool answers `decision_missing`, not "switched off"), the restart of a lost browser VM as an order of the hub, what the browser record keeps (`record`:
  `frames`, `text_chars`) and the time limits of a screen connection as fields of the device request (`vnc.open`: `idle_s`, `max_s`)
- depends on: WP-00, ADR-538 P7 (WV-33)
- acceptance: the device restarts no browser VM and opens none without the field; idle teardown follows the sent time; two devices keep the same record for the same action; a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own;
  the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-04.json` and its `ceiling` is lowered by the same count

### WP-05  Dedicated Macs: the hub holds the stock, the queue and every release
- items: VM-41, VM-42, VM-43, VM-44, VM-45, VM-46, VM-48, VM-50, VM-52, VM-55, MI-12, RV-04
- files: `src/agent_runner/mac/cli.py`, `src/agent_runner/mac/manager.py`, `src/agent_runner/mac/mdm.py`, `src/agent_runner/mac/reconcile.py`, `src/agent_runner/mac/records.py`, `src/agent_runner/mac/requests.py`, `src/agent_runner/mac/restore.py`, `src/agent_runner/mac/service.py`, `src/agent_runner/mac/session_state.py`, `src/agent_runner/mac/tasks.py`, `src/agent_hub/mac/stock.py` (new),
  `src/agent_hub/mac/queue.py` (new), `src/agent_hub/mac/decisions.py` (new), `src/agent_hub/mac/routes.py` (new), `src/agent_hub/requests/purposes.py`, one new hub migration (`mac_box`, `mac_request`)
- hub decides: the hub keeps the boxes of all devices and the queue of `mac.request`: `operation.mac` (`box`, `scope`, `duration_s`), the release orders (`mac_orders`: `release` for expiry, idleness, a lost box, an ended session or task, used-up credit;
  `erase` with `method` `mdm` or `dfu`), and the right to `mac.restore` from the platform role in the verified log, refused by the hub before it routes the request (the device still verifies the role in its own log copy as zero-trust check, with no list of its own)
- depends on: WP-00, ADR-538 P4 (VM-48, VM-50, VM-55)
- acceptance: a Mac is assigned, released and erased only on the hub's order; a session or task that ended on another device releases the box as well; `AGENT_RUNNER_MAC_OPERATORS` is refused with `config_invalid`; a device that cannot carry out the ordered erase method reports `erase_failed` and does not fall back to the other method by itself;
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-05.json` and its `ceiling` is lowered by the same count

### WP-06  Session start, failure classes and recovery are decided by the hub
- items: SE-08, SE-09, SE-11, SE-13, SE-16, SE-17, SE-18, SE-19, SE-20, SE-21, SE-22, SE-23, MI-30, AS-02, EB-07
- files: `src/agent_runner/prompts/session_state.py`, `src/agent_runner/rules/session_request.py`, `src/agent_runner/sessions/clip.py`, `src/agent_runner/sessions/events.py`, `src/agent_runner/sessions/harness.py`, `src/agent_runner/sessions/journal.py`, `src/agent_runner/sessions/readwatch.py`, `src/agent_runner/sessions/records.py`, `src/agent_runner/sessions/service.py`,
  `src/agent_runner/sessions/start.py`, `src/agent_runner/startguard/liveness.py`, `src/agent_runner/startguard/reconcile.py`, `src/agent_runner/subagents/rules.py`, `src/agent_hub/sessions/starts.py`, `src/agent_hub/sessions/transitions.py`, `src/agent_hub/sessions/recovery.py`, `src/agent_hub/sessions/derive.py`, `src/agent_hub/sessions/session_decisions.py` (new),
  `src/agent_hub/credentials/personal_rules.py`, `contracts/enums/session-failure-reasons.json`, `src/agent_runner/sessions/stop.py`, `src/agent_runner/sessions/desired.py`
- hub decides: every `sessions[]` entry carries the result of the start: `vm` (WP-01), `limits` (the resource limits of the session unit), `harness` (which context blocks the session gets;
  their text sealed by the central executor of ADR-538 P4, including the personal rules or the explicit statement `rules: none`), `start` (`deadline_s`, `attempts`, what follows a stalled start: `retry_on` another VM or `fail` with the reason), `clip` (how much of a tool call, output or patch an event keeps) and `read_alarm_s`;
  the device reports facts only (`vm_lost`, `vm_stopped`, `unit_missing` with its count, `start_cut_short`, the guest's raw end record) and the hub derives the state, the failure reason and the successor from the one transition table
- depends on: WP-00, WP-01, WP-SUB, ADR-538 P3 (SE-21), ADR-538 P4 (SE-11, MI-30), ADR-538 P7 (SE-22)
- acceptance: the device holds no copy of the transition table and of the failure reasons and maps no cause to a reason; the same VM loss gives the same session state whichever release the device runs; a session never starts silently without its owner's personal rules (the entry says `rules: none` or the start fails with `rules_unavailable`);
  a start whose entry lacks `limits` or `harness` is refused with `decision_missing`; a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-06.json` and its `ceiling` is lowered by the same count

### WP-07  Prompt order, idle suspend, resume and subagents follow the hub's orders
- items: SE-15, SE-25, SE-27, SE-28, SE-30, SE-31, SE-32, SE-34, SE-35, SE-36, SE-38, SE-39, SE-52, SE-54, SE-56, SE-58, SE-59, AR-04, AS-01, RV-09, DV-05, DX-01
- files: `src/agent_hub/operations/children.py`, `src/agent_hub/operations/limits.py`, `src/agent_hub/outbox/handlers_child_prompt.py`, `src/agent_hub/sessions/controls.py`, `src/agent_hub/sessions/lifecycle.py`, `src/agent_hub/sessions/prompts.py`, `src/agent_runner/prompts/deliver.py`, `src/agent_runner/prompts/queue.py`, `src/agent_runner/prompts/release.py`,
  `src/agent_runner/prompts/resume.py`, `src/agent_runner/prompts/speaker.py`, `src/agent_runner/prompts/verify.py`, `src/agent_runner/sessions/moving.py`, `src/agent_runner/subagents/controller.py`, `src/agent_runner/subagents/limits.py`, `src/agent_runner/subagents/op_prechecks.py`, `src/agent_runner/subagents/remote.py`, `src/agent_runner/subagents/results.py`,
  `src/agent_runner/subagents/store.py`, `src/agent_runner/subagents/turns.py`, `src/agent_runner/subagents/vm_retire.py`, `src/agent_runner/sync/hints.py`, `src/agent_runner/terminal/attached.py`, `src/agent_runner/terminal/requests.py`
- hub decides: the hub's `prompt_queue` is the only order: each entry carries `deliver` (now, or held with `hold`: `credit`, `interrupt_first`, `stale`) and the sealed sender line of the party that verified the prompt (ADR-538 P7);
  `session_orders` name `suspend` (the hub applies `decisions.idle.session_s` to the idle time the device reports), `resume` with `vm`, `continue_from` and `attempts`, `interrupt` (carried out or answered `not_running`, never dropped silently), `switch_model`, and `end` for children whose parent ended or whose VM moves;
  a subagent is a `sessions[]` entry with `vm` and its effective limits, checked once at the hub; the list of operation types and tools that count as an effect outside the platform is `decisions.outside_effects`;
  the hub says which ends of a child's turns are still owed to the parent (no watch window on the device), and which message is the result of an instruction is named by the party that may read the events (ADR-538 P7)
- depends on: WP-00, WP-01, WP-06, WP-SUB, ADR-538 P3 (SE-28), ADR-538 P7 (SE-32, SE-59, AS-01)
- acceptance: the device re-orders, holds and drops no prompt on its own judgement and composes no sender line; it suspends, resumes and ends a session only on an order and resumes on the VM the order names; the subagent limits are checked only at the hub; opening a terminal asks the hub to resume and does not wake the session locally;
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-07.json` and its `ceiling` is lowered by the same count

### WP-08  Operations: checks, settings, expiry and retry schedule arrive with the operation
- items: SE-40, SE-41, SE-42, SE-43, SE-44, SE-45, SE-46, SE-47, SE-50, SE-51, SE-64, CR-58, EA-01, EA-02, EB-05
- files: `src/agent_runner/crypto/dedupe.py`, `src/agent_runner/operations/checks.py`, `src/agent_runner/operations/cli.py`, `src/agent_runner/operations/consumers.py`, `src/agent_runner/operations/dedupe.py`, `src/agent_runner/operations/drain.py`, `src/agent_runner/operations/extensions.py`, `src/agent_runner/operations/pipeline.py`, `src/agent_runner/operations/records.py`,
  `src/agent_runner/operations/register.py`, `src/agent_runner/operations/rules.py`, `src/agent_runner/operations/settings.py`, `src/agent_runner/requests/service.py`, `src/agent_runner/subagents/target_checks.py`, `src/agent_hub/operations/steps.py`, `src/agent_hub/operations/types.py`, `src/agent_hub/operations/dedupe.py`, `src/agent_hub/operations/jobs.py`,
  `src/agent_hub/operations/operation_decisions.py` (new), `src/agent_hub/requests/store.py`, `src/agent_runner/loki/window.py`, `src/agent_runner/handover/runs.py`
- hub decides: the registration answer of every operation carries what the device decided so far: `checks` (the outcome of the formal and target checks made by the party that may read the parameters, ADR-538 P7), `settings` (the effective workgroup settings, never a device default), `expires_at`, `retry` (`attempts`, `backoff_s`, `after_restart`:
  `fail` or `retry`), `wait` (for a GitHub connection, access or quota: the hub or the central executor holds the operation, the device holds nothing), `duplicate_of` (the join by idempotency key and dedupe fields, judged across devices) and `drain` (a drain is an order of the hub per device);
  the catalogue of operation types and request kinds comes from the hub with the flag of ADR-538 P1, and of two device requests of one person the hub names the winner
- depends on: WP-00, WP-07, ADR-538 P1 (SE-42, SE-64), ADR-538 P4 (SE-40, SE-43, SE-44, SE-46), ADR-538 P7 (SE-41, SE-50, CR-58)
- acceptance: an operation whose answer lacks `expires_at` or `retry` is refused with `decision_missing operation.<field>`; the device keeps formal checks only as protection of its own executor (shape and size of what it must carry out); an idempotency key reused on another device is recognised; an operation found `executing` after a restart follows `retry.after_restart`;
  `agent-runner operations drain` becomes a request to the hub; a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-08.json` and its `ceiling` is lowered by the same count

### WP-09  Rights profiles: the hub sends the effective profile, a missing one fails closed
- items: MI-31, MI-32, WV-40
- files: `src/agent_runner/profiles/check.py`, `src/agent_runner/profiles/model.py`, `src/agent_runner/profiles/reconcile.py`, `src/agent_runner/profiles/state.py`, `src/agent_runner/workvm/journal.py`, `src/agent_hub/profiles/device_state.py`, `src/agent_hub/profiles/store.py`, `src/agent_hub/profiles/model.py`, `src/agent_hub/profiles/session_decisions.py` (new),
  `src/agent_hub/profiles/operation_decisions.py` (new)
- hub decides: `sessions[].profile` holds the effective profile of every session (also of a child, computed by the hub at its registration) as the full allow-list (`operations`, `tools`, `reads`), and every operation's registration answer repeats the hub's verdict `profile: allowed` or the refusal; the device applies the list it was sent and keeps no inheritance walk and no stored section
- depends on: WP-00, ADR-538 P7 (MI-32)
- acceptance: a session without `profile` may request nothing (`decision_missing sessions.profile`) instead of everything; a desired state without the entry never widens a right; a tool call of a work VM is checked against the same sent list; two devices with different releases refuse the same requests;
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-09.json` and its `ceiling` is lowered by the same count

### WP-10  The guest takes its tools, rights, limits and rules from the session start
- items: GU-01, GU-02, GU-03, GU-06, GU-07, GU-15, GU-16, GU-20, GU-22, GU-24, GU-25, AG-01, GU-34, RV-08, AG-02
- files: `src/agent_guest/api_routes/mcp.py`, `src/agent_guest/config.py`, `src/agent_guest/control_routes/context.py`, `src/agent_guest/control_routes/draft_pr.py`, `src/agent_guest/control_routes/hooks.py`, `src/agent_guest/control_routes/pending.py`, `src/agent_guest/delivery.py`, `src/agent_guest/draftpr.py`, `src/agent_guest/driver.py`, `src/agent_guest/harness.py`,
  `src/agent_guest/hook_addons/draft_pr.py`, `src/agent_guest/mcp.py`, `src/agent_guest/mcp_tools/_forward/__init__.py`, `src/agent_guest/mcp_tools/dfx_debug.py`, `src/agent_guest/mcp_tools/request_operation.py`, `src/agent_guest/policy.py`, `src/agent_guest/profiles.py`, `src/agent_guest/sandbox/settings.py`, `src/agent_guest/sandbox/unit.py`, `src/agent_guest/sessions.py`,
  `src/agent_hub/sessions/guest_policy.py` (new), `contracts/guest/sessions-create.request.json`, `contracts/guest/sessions-create.response.json`, `contracts/guest/profile.request.json`
- hub decides: the session start order carries, for the guest: `tools` (the tool set, one list instead of four copies in the golden, with `web_search` decided by the hub), `profile` (the allow-list of WP-09, not a profile name the guest resolves), `rules` (the session rules text of the release the hub runs, sealed by the central executor of ADR-538 P4), `unit` (the resource limits),
  `read_rate` (the rate limit of the platform read tools), `waits` (how long a read tool, a work VM tool and `request_operation` wait for their answer), `keep_ended_s` and `restart_on_missing_tools` (`attempts`); the guest's local rejection of an operation is a pre-check only - the binding answer is the hub's;
  the guest reports the raw end of a session (exit code, signal, last record) and whether a draft pull request is known comes from the hub's links, not from a per-VM record
- depends on: WP-00, WP-06, WP-09, ADR-538 P4 (GU-22, GU-24), ADR-538 P7 (GU-06, GU-07, AG-01)
- acceptance: a guest of this stand refuses a session start that lacks `tools`, `profile` or `rules` with `decision_missing`; the same session gets the same tools and rules on VMs of two goldens; an older guest keeps its built-in values until its VM moves (the hub knows the guest stand and sends accordingly);
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-10.json` and its `ceiling` is lowered by the same count

### WP-11  Checkpoints and restores: the hub holds the ledger and names the object
- items: CT-01, CT-03, CT-04, CT-05, CT-07, CT-08, CT-09, CT-11, CT-12, CT-13, CT-14, CT-15, CT-16, CT-17, CT-18, CT-20, CT-24, GU-35, DV-04, DW-05
- files: `src/agent_runner/contexts/archive.py`, `src/agent_runner/contexts/checkpoint.py`, `src/agent_runner/contexts/env.py`, `src/agent_runner/contexts/gitpart.py`, `src/agent_runner/contexts/gittree.py`, `src/agent_runner/contexts/logs.py`, `src/agent_runner/contexts/restore.py`, `src/agent_runner/contexts/session_state.py`, `src/agent_runner/contexts/store.py`,
  `src/agent_runner/contexts/vm_retire.py`, `src/agent_hub/contexts/store.py`, `src/agent_hub/contexts/start_failures.py`, `src/agent_hub/contexts/routes.py`, `src/agent_hub/contexts/jobs.py`, `src/agent_hub/contexts/decisions.py` (new), `src/agent_hub/contexts/session_decisions.py` (new), `contracts/api/device-context-commit.request.json`, `contracts/api/device-context-commit.response.json`,
  `src/agent_guest/contexts.py`
- hub decides: the hub sends when a checkpoint is due (`sessions[].checkpoint`: `due`, `period_s`, `attempts`, `backoff_s`) and the size limits (`decisions.context` of WP-00); the commit answer names the disposition of an upload (`again`, `new_object`, `final`) instead of codes the device interprets;
  the hub keeps the checkpoint state of every session (attempts, guest refusals, complete or not) and answers whether a VM may go (`vm_orders` of WP-01 carry `checkpoint: ok`);
  for a restore the entry names the object (`restore`: `object`, or `fresh` with the reason and the sealed sentence for the agent), chosen also among the local-only objects the device reported (ID, session, time, transcript version), started only once the source's final checkpoint is committed; which cached objects may be deleted is `context_keep`;
  the rules of what a checkpoint leaves out and the archive checks run in the guest (ADR-538 P7) from a list the hub sends
- depends on: WP-06, WP-00, ADR-538 P4 (CT-24), ADR-538 P7 (CT-07, CT-08, CT-09, CT-11, CT-17, CT-18, CT-20)
- acceptance: the device waits for no final checkpoint and ranks no objects: a start without `restore` is refused with `decision_missing sessions.restore`; it reports every failed export attempt and never gives a checkpoint up by itself; no VM is replaced while the hub's ledger holds an open checkpoint of it; the same task restores from the same object on every device;
  a fresh start instead of a restore happens only on the hub's word; a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-11.json` and its `ceiling` is lowered by the same count

### WP-12  Working-mode drivers and pings run at the hub
- items: MI-17, MI-25, MI-26, MI-27, MI-28, MI-29, ED-01
- files: `src/agent_runner/modes/drivers.py`, `src/agent_runner/modes/op_prechecks.py`, `src/agent_runner/modes/quote.py`, `src/agent_runner/modes/reconcile.py`, `src/agent_runner/modes/state.py`, `src/agent_runner/pings/note.py`, `src/agent_runner/pings/op_finished.py`, `src/agent_runner/pings/send.py`, `src/agent_runner/pings/subagent_finished.py`, `src/agent_runner/pings/wake.py`,
  `src/agent_runner/prompts/wake.py`, `src/agent_hub/modes/store.py`, `src/agent_hub/modes/signals.py`, `src/agent_hub/modes/device_state.py`, `src/agent_hub/modes/drivers.py` (new), `src/agent_hub/modes/jobs.py` (new), `src/agent_hub/notifications/pings.py`, `src/agent_hub/notifications/device_state.py`, `src/agent_hub/outbox/handlers_audit.py`,
  `contracts/api/device-task-mode-driver-put.request.json`, `contracts/api/device-task-mode-driver-put.response.json`
- hub decides: the hub runs the step machine of every driver on its own clock and sends the device only results: an operation to request for a named session, and a wake as a platform prompt in the one `prompt_queue` (WP-07), so order, hold and resume follow the prompt path; the rate budget per GitHub identity is held once (by the central executor from ADR-538 P4);
  the quote check of `task.mode` is made by the party that verifies the prompt (P7) and its outcome arrives with the operation; `pings` lists all three kinds as durable `session_ping` rows the device only delivers; the section `task_modes` is mandatory
- depends on: WP-00, WP-07, ADR-538 P4 (MI-26), ADR-538 P7 (MI-28)
- acceptance: the device holds no driver state, no `next_at` and no rate window; two devices with a live session of one task cause one step, not two; an undelivered ping or wake survives the move of a session to another device; a desired state without `task_modes` is refused with `decision_missing task_modes` and switches nothing off; the route that stored the device's driver state is removed;
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-12.json` and its `ceiling` is lowered by the same count

### WP-13  Hosted orchestrator: the hub judges every relayed request and owns the pairing's exemptions
- items: MI-22, MI-24, MI-45, RV-03, RV-07, EC-02, EC-04
- files: `src/agent_runner/orchestrator/journal.py`, `src/agent_runner/orchestrator/moves.py`, `src/agent_runner/orchestrator/store.py`, `src/agent_runner/orchestrator/vm_retire.py`, `src/agent_runner/orchestrator/work.py`, `src/agent_hub/agents/orchestrator.py`, `src/agent_hub/agents/device_state.py`, `src/agent_hub/agents/scope.py`,
  `src/agent_hub/agents/hosted.py`, `src/agent_runner/orgs/book.py`, `src/agent_guest/orchestrator.py`, `src/agent_guest/transcribe.py`
- hub decides: the device forwards every signed request of an orchestrator unchanged and the hub alone refuses (ADR-1528);
  the entry of `orchestrators` carries `never_suspend` and `never_checkpoint` as properties of the session and the order to move the state (`move_to` with the VM), the state itself travelling sealed through the central executor (ADR-538 P4);
  the takeover bound of a parked orchestrator and the time its row and kept state are forgotten are the hub's (`TAKEOVER_BOUND_SECONDS`, `expire_restores`): it orders the takeover and the forgetting, and the device's copy `TAKEOVER_SECONDS` is removed (MI-45)
- depends on: WP-00, ADR-538 P4 (MI-22, MI-24)
- acceptance: a session that continues on another device keeps its orchestrator without a new approval; the exemption from idle suspend and checkpoints follows the hub's pairing, not a local row; an `orchestrators` entry without the two properties is refused with `decision_missing`;
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-13.json` and its `ceiling` is lowered by the same count

### WP-14  Billing: the hub attributes runtime and orders every credit stop
- items: CR-36, CR-37, CR-38, WV-36, VM-53
- files: `src/agent_runner/billing/meter.py`, `src/agent_runner/billing/pause.py`, `src/agent_runner/billing/reconcile.py`, `src/agent_runner/mac/billing_vms.py`, `src/agent_runner/workvm/billing_vms.py`, `src/agent_hub/billing/binding.py`, `src/agent_hub/billing/credit.py`, `src/agent_hub/billing/device_state.py`, `src/agent_hub/billing/session_decisions.py` (new),
  `src/agent_hub/sessions/attribution.py`
- hub decides: the device reports raw runtime per VM (session VM, work VM, dedicated Mac) with the sessions present in each interval; the hub attributes it to sessions, tasks and persons by one rule; on used-up credit the hub sends a directive per session and VM (`sessions[].credit`: `pause`, `run`; `continue` with the prompt after a credit), which the device carries out with the guest
- depends on: WP-00
- acceptance: the device computes no share and applies no `charged` rule; the same interval is billed to the same task whichever device ran it; a `billing` section without the directive of a session listed as running is refused with `decision_missing sessions.credit`; a continued session after a credit is ordered by the hub once, also when it moved to another device;
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-14.json` and its `ceiling` is lowered by the same count

### WP-15  The acting person of a turn is stamped by the party that verifies the prompt
- items: CR-01, CR-02, CR-03, CR-04, AR-05
- files: `src/agent_runner/credentials/acting.py`, `src/agent_runner/credentials/session_state.py`, `src/agent_hub/sessions/acting.py` (new), `src/agent_hub/sessions/acting_decisions.py` (new)
- hub decides: every turn and every operation carries `acting` (the user, and whether they still write in the workgroup) stamped by the party that verified the prompt; whose GitHub record an operation opens and who may be named as co-author are answers of the central executor (ADR-538 P4), which is handed the stamp;
  for a typed turn, which has no verified prompt, the device reports the turn and its time, and the hub names its writer from the write connections it paired and holds the window (AR-05)
- depends on: WP-00, WP-07 (AR-05), ADR-538 P4 (CR-03, CR-04), ADR-538 P7 (the prompt is verified centrally)
- acceptance: the device keeps no `turn_actor` and re-checks no write right from its log copy; it keeps no writer window of a typed turn (`GRACE_SECONDS`); a session that moved to another device attributes its operations to the same person; an operation without `acting` is refused with `decision_missing operation.acting` instead of `NO_ACTOR` or a guess;
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-15.json` and its `ceiling` is lowered by the same count

### WP-16  Telemetry: the device reports raw measurements, the hub judges them
- items: CT-34, CT-35, CT-37, AR-03, RV-05, RV-11
- files: `src/agent_runner/metrics/counters.py`, `src/agent_runner/metrics/memory.py`, `src/agent_runner/metrics/sampler.py`, `src/agent_runner/metrics/tasks.py`, `src/agent_runner/metrics/textfile.py`, `src/agent_runner/metrics/vmdisk.py`, `src/agent_runner/metrics/workvm.py`, `src/agent_hub/telemetry/store.py`, `src/agent_hub/telemetry/views.py`, `src/agent_hub/telemetry/judge.py` (new),
  `src/agent_hub/platform/fleet.py`, `src/agent_hub/monitoring/rollup.py`, `src/agent_runner/doctor/checks.py`, `src/agent_guest/profiler.py`
- hub decides: the hub computes the memory light (`ok`, `tight`, `full`), its alarms, the reserve and the minimum free disk of a VM from the raw values with thresholds it holds once (`decisions.vm_health`: `free_fraction`, `tight_factor`, `oom_window_s`, `disk_free_min_mib` only where the device must act as last-line interlock); the sampling interval is `decisions.sampling_s`;
  the sampler exports no credential figures any more
- depends on: WP-00, ADR-538 P6 (CT-37)
- acceptance: the device sends `mem_*` and disk values without a judged state; fleet and web show the hub's judgement; an OOM seen before a daemon restart still counts because the hub keeps the window; a device without the interlock threshold reports `decision_missing decisions.vm_health`;
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-16.json` and its `ceiling` is lowered by the same count

### WP-17  Outbox and sync: the hub orders every repair; sealing remnants leave the device
- items: CT-10, CT-26, CT-29, CT-30, CT-32, AR-02, RV-01, EA-05, EA-06
- files: `src/agent_runner/sync/outbox.py`, `src/agent_runner/sync/push.py`, `src/agent_runner/sync/reconcile.py`, `src/agent_runner/sync/seal.py`, `src/agent_runner/sync/ws.py`, `src/agent_hub/outbox/routes.py`, `src/agent_hub/outbox/outbox.py`, `src/agent_hub/outbox/pacing.py`, `src/agent_hub/device/features.py`, `contracts/api/device-outbox.response.json`, `src/agent_runner/sync/lease.py`,
  `src/agent_runner/taskwipe/guest.py`, `src/agent_runner/taskwipe/hubstate.py`, `src/agent_runner/taskwipe/reconcile.py`, `src/agent_runner/taskwipe/wipe.py`
- hub decides: on `origin_seq_gap` or `origin_seq_conflict` the hub answers with the repair to perform (`repair`: `resume_at`, `renumber_from`, `lost` with the item range) instead of codes the device interprets;
  with ADR-538 P7 the device seals nothing, so the epoch choice, the scope queues and the discard by the device's own log copy are removed, the capabilities for GitHub connect ways are no longer announced from local settings, and the heartbeat interval is `decisions.heartbeat_s`, sent next to the hub's failover time
- depends on: WP-00, WP-11, ADR-538 P4 and P6 (CT-32), ADR-538 P7 (CT-10, CT-29, CT-30)
- acceptance: the device declares no item lost and adopts no position without the hub's `repair`; a conflict without a `repair` answer stops with the existing interlock and reports it in the heartbeat; no event waits on the device for a key; a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own;
  the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-17.json` and its `ceiling` is lowered by the same count

### WP-18  Platform read tools: scope, projection and limits are decided centrally
- items: CT-38, CT-39, CT-40, CT-41, CT-42, CT-43, AS-03
- files: `src/agent_runner/queries/analysis_api.py`, `src/agent_runner/queries/common.py`, `src/agent_runner/queries/consumers.py`, `src/agent_runner/queries/device_api.py`, `src/agent_runner/queries/projection.py`, `src/agent_runner/queries/rights.py`, `src/agent_runner/queries/tools/get_context.py`, `src/agent_runner/queries/tools/get_metrics.py`,
  `src/agent_runner/queries/tools/get_operation.py`, `src/agent_runner/queries/tools/get_task.py`, `src/agent_runner/queries/tools/get_task_messages.py`, `src/agent_runner/queries/tools/get_usage.py`, `src/agent_runner/queries/tools/get_whiteboard.py`, `src/agent_runner/queries/tools/list_audit.py`, `src/agent_runner/queries/tools/list_members.py`,
  `src/agent_runner/queries/tools/list_operations.py`, `src/agent_runner/queries/tools/list_tasks.py`, `src/agent_runner/queries/tools/list_workgroup_operations.py`, `src/agent_runner/queries/tools/list_workgroups.py`, `src/agent_runner/session_api/journal.py`, `src/agent_hub/tasks/read.py`, `src/agent_hub/operations/read.py`, `src/agent_hub/workgroups/read.py`,
  `src/agent_runner/queries/refetch.py`
- hub decides: the answer of every platform read tool is made by the central executor under the session key (ADR-538 P7): the read scope of the session, the member and workgroup lists, the limits and filters, the operations of a task across all devices, and the name, handles and limits of `get_context`; the hub adds the filters it can apply on metadata, so the device carries bytes only;
  the device passes every refused tool call on as a fact and the hub decides which of them becomes an audit row
- depends on: WP-00, ADR-538 P7
- acceptance: the device keeps no projection of chat and whiteboards and derives no list from its log copy; `list_operations` and `get_operation` show operations of every device the task ran on; two devices give the same answer to the same read; a read without the central route is refused with `decision_missing central.reads`;
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-18.json` and its `ceiling` is lowered by the same count

### WP-19  Checks of work VM content: the declared size and the test-run holds are reported as metadata
- items: WV-03, WV-38, WV-39, WV-42
- files: `src/agent_runner/workvm/full_suite.py`, `src/agent_runner/workvm/op_prechecks.py`, `src/agent_runner/workvm/a38_command.py`, `src/agent_runner/workvm/resources.py`, `src/agent_runner/workvm/sync.py`, `src/agent_hub/operations/holds.py` (new)
- hub decides: the checks run where the content may be read (the guest, ADR-538 P7) and hand their outcome as metadata: the size of a script's `agent-resources` declaration, `review1_posted` (the hold of the full suite) and the workspace mirror's merge outcome;
  the hub decides from that metadata and sends the result with the operation (`operation.workvm.size`, `operation.hold`)
- depends on: WP-00, WP-03, ADR-538 P7
- acceptance: the device parses no script and reads no comment record to decide a hold; the same script gets the same size and the same hold on every device; an operation without the metadata is refused with `decision_missing operation.hold`;
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-19.json` and its `ceiling` is lowered by the same count

### WP-20  CI: the central side holds the open heads and hands a device single jobs
- items: MQ-01, MQ-02, MQ-03, MQ-04, MQ-05, MQ-06, MQ-07, MQ-08, MQ-09, MQ-11, MQ-12, MQ-13, MQ-14, MQ-15, MQ-16, MQ-17, MQ-18, MQ-20, DW-01, EA-03, EA-04, ED-02, EE-01, EE-02, EE-03, EE-04
- files: `src/agent_runner/ci/aggregate.py`, `src/agent_runner/ci/area.py`, `src/agent_runner/ci/attribution.py`, `src/agent_runner/ci/bounds.py`, `src/agent_runner/ci/controller.py`, `src/agent_runner/ci/definition.py`, `src/agent_runner/ci/github.py`, `src/agent_runner/ci/install.py`, `src/agent_runner/ci/links.py`, `src/agent_runner/ci/migrations.py`, `src/agent_runner/ci/repos.py`,
  `src/agent_runner/ci/setup.py`, `src/agent_runner/ci/tasks.py`, `src/agent_hub/ci/jobs.py` (new), `src/agent_hub/ci/settings.py` (new), `src/agent_hub/ci/placement.py` (new), `src/agent_hub/ci/device_state.py` (new), `src/agent_hub/ci/routes.py` (new), `contracts/api/device-ci-handovers-post.request.json`, `contracts/api/device-ci-handovers-room.request.json`, one new hub migration (`ci_job`,
  `ci_repository`), `src/agent_runner/handover/ci.py`, `src/agent_runner/handover/objects.py`, `src/agent_runner/handover/reconcile.py`
- hub decides: the repositories with CI, their fixed task, status mode, release rules and merge-gate setting are settings of the hub; the central executor (ADR-538 P4) polls GitHub, attributes each pull request (owner named once, P7), parses `.agent/ci.json`, answers `reviewed`, sets and re-posts the statuses and the aggregate, opens release pull requests and assesses migration numbers;
  the hub places every check like any VM order (the device with the lowest load, WP-LOAD) and sends it as `ci_jobs[]` (`job` with a stable ID issued centrally, `head` archive, `command`, `size`, `timeout_s`, `cancel`); the job record is central, so a job lost with a device is ordered again
- depends on: WP-00, WP-LOAD, ADR-538 P4, ADR-538 P7 (MQ-03, MQ-04, MQ-05, MQ-07)
- acceptance: no controller process polls GitHub on a device and `ci/area.json` and the controller's configuration file are gone; a second pool device with free room runs checks; a restart of a device turns no status red for good; `github.merge` is gated by the hub's setting whichever device or executor runs it;
  a job without `size` or `timeout_s` is refused with `decision_missing ci_jobs.<field>`; a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-20.json` and its `ceiling` is lowered by the same count

### WP-21  Model relay: one central table of limits, exhaustion, budget, catalogue and prices
- items: MQ-23, MQ-24, MQ-26, MQ-27, MQ-28, MQ-29, MQ-30, MQ-31, MQ-32, MQ-38, MQ-39, MQ-40, MQ-46, MI-09, CR-39, GU-10, GU-11, GU-12, GU-13, DV-01, DV-02, DV-03, EB-06
- files: `src/agent_guest/api_routes/model.py`, `src/agent_guest/catalog.py`, `src/agent_guest/gateway.py`, `src/agent_guest/gateway_credentials.py`, `src/agent_runner/billing/state.py`, `src/agent_runner/model/access.py`, `src/agent_runner/model/catalog.py`, `src/agent_runner/model/exhaustion.py`, `src/agent_runner/model/gateways.py`, `src/agent_runner/model/limits.py`,
  `src/agent_runner/model/operator.py`, `src/agent_runner/model/provision.py`, `src/agent_runner/model/reconcile.py`, `src/agent_runner/model/selection.py`, `src/agent_runner/model/served.py`, `src/agent_runner/model/uncounted.py`, `src/agent_runner/model/usage.py`, `src/agent_runner/quota/subscription.py`, `src/agent_hub/models/quotas.py`, `src/agent_hub/models/allowed.py`,
  `src/agent_hub/models/device_state.py`, `src/agent_hub/usage/budget.py`, `src/agent_hub/usage/polling.py`, `src/agent_hub/usage/device_state.py`, `src/agent_hub/billing/prices.py`, `contracts/model-catalog.json`, `src/agent_runner/loki/claims.py`, `src/agent_runner/model/policy.py`
- hub decides: what ADR-538 P3 moves to the relay is decided once for all devices: whether an owner's credential is usable, which organizations may use the pool, blocked and deferred pool entries, used-up accesses and the week of a model family (one `FAMILIES` list), accesses that do not cover a model, the platform budget metered per request, the subscription and origin a request is booked to;
  E-76 adds that the hub is the only source of the catalogue (`sessions[].model` with the allowed models and limits the gateway gets) and of prices (the device reports tokens and the provider's cost, the hub prices), so no device or guest holds a catalogue, an estimate or a limit mark
- depends on: WP-25, WP-06, WP-00, WP-22, WP-SUB, WP-31, ADR-538 P3
- acceptance: `AGENT_RUNNER_MODEL_CATALOG` and the packaged catalogue are gone from the device and the guest's own cost estimate decides nothing; the same tokens give the same cost on every device; a mark set by one session's refusal holds for sessions on every device; a session entry without `model` is refused with `decision_missing sessions.model` instead of the kind's default;
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-21.json` and its `ceiling` is lowered by the same count

### WP-22  Pausing, continuing and retrying a session for model reasons is ordered by the hub
- items: MQ-35, MQ-36, MQ-37, AD-01, SE-67
- files: `src/agent_runner/model/fallback.py`, `src/agent_runner/model/retry.py`, `src/agent_runner/model/revocation.py`, `src/agent_runner/model/session_state.py`, `src/agent_runner/model/tasks.py`, `src/agent_runner/subagents/retries.py`, `src/agent_hub/sessions/model_retry.py`, `src/agent_hub/sessions/retry.py`
- hub decides: the hub issues every platform instruction (`switched`, `available`, `renewed`, the continuation after a rate limit) as a prompt of the one prompt path with its text and the acting person, and owns the retry schedule of a turn a rate limit ended as fields of the session entry (`turn_retry`: `after_s` list, `attempts`);
  the carrying-on after a refused token disappears with the relay grant of ADR-538 P3;
  the hub names the wait of a child whose refused turn waits, with the time of its next try or none, also to a parent on the child's own device, as it does today for a parent on another device (SE-67)
- depends on: WP-00, WP-SUB, ADR-538 P3 (MQ-36), ADR-538 P7 (MQ-35)
- acceptance: the device writes no prompt of its own to a session and keeps no `runner.turn_retry`; a retry survives the move of the session to another device; a session entry without `turn_retry` is not continued by the device (`decision_missing sessions.turn_retry` in its report);
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-22.json` and its `ceiling` is lowered by the same count

### WP-23  DFX keys: no device elects itself issuer
- items: CR-27, CR-28, CR-29, CR-30, CR-31
- files: `src/agent_runner/dfxkeys/issuer.py`, `src/agent_runner/dfxkeys/reconcile.py`, `src/agent_runner/dfxkeys/tasks.py`, `src/agent_hub/models/dfx.py`, `src/agent_hub/models/jobs.py`
- hub decides: the central executor of ADR-538 P3 is the only issuer; the hub holds the admission rule, the room of the day and the limits of the keys once (`dfx_keys` with `limit_micro_usd` per key and the day's `room_micro_usd`) and decides which unlisted keys are swept
- depends on: WP-00, ADR-538 P3
- acceptance: no runner device holds the management key or a counter of its own; a failover changes no limit; a device that still receives `dfx_keys` without the central route refuses with `decision_missing central.dfx_keys`; a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own;
  the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-23.json` and its `ceiling` is lowered by the same count

### WP-24  Quota measurement, renewal and the credential caches: the hub names who measures and when
- items: MQ-47, MQ-48, MQ-49, MQ-50, MQ-51, MQ-52, CR-06, CR-07, CR-09, CR-11, CR-12
- files: `src/agent_runner/credentials/cache.py`, `src/agent_runner/credentials/subscriptions.py`, `src/agent_runner/quota/further.py`, `src/agent_runner/quota/need.py`, `src/agent_runner/quota/openrouter.py`, `src/agent_runner/quota/own_logins.py`, `src/agent_runner/quota/reader.py`, `src/agent_runner/quota/renewal.py`, `src/agent_runner/quota/tasks.py`,
  `src/agent_hub/subscriptions/need.py`, `src/agent_hub/subscriptions/store.py`, `src/agent_hub/subscriptions/device_state.py`, `src/agent_hub/subscriptions/jobs.py`, `src/agent_hub/credentials/records.py`
- hub decides: the hub names the measuring central executor per owner and pool entry and the time of the next measurement, renewal or re-seal (`quota_poll_owners[]` with `next_at`, or the job itself), judges what an unmeasurable subscription needs, starts a login at the provider only as its own decision,
  and resolves write conflicts of a record by its version rule (`epoch` and `attempts` named in the answer); the device-side caches and their reconciliation are removed with ADR-538 P6
- depends on: WP-00, WP-21, WP-26, ADR-538 P2, ADR-538 P5 (MQ-52, CR-12), ADR-538 P6 (CR-07, CR-09)
- acceptance: no device measures on its own timer and two executors never measure the same entry; a login is never started by a device's judgement; an executor without `next_at` for an owner does not measure and reports `decision_missing quota_poll_owners.next_at`;
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-24.json` and its `ceiling` is lowered by the same count

### WP-25  Logins: program, sandbox, mailbox, time limits and checks are parameters of the request
- items: CR-14, CR-15, CR-16, CR-17, CR-18, CR-19, CR-20, CR-21, CR-22, CR-23, CR-24, CR-25, CR-26, CR-60, GU-32, GU-36
- files: `src/agent_cli/account_login.py`, `src/agent_runner/login/automation.py`, `src/agent_runner/login/full_login.py`, `src/agent_runner/login/mailcode.py`, `src/agent_runner/login/pages.py`, `src/agent_runner/login/profile.py`, `src/agent_runner/login/relay.py`, `src/agent_runner/login/requests.py`, `src/agent_runner/login/sandbox.py`, `src/agent_runner/login/unattended.py`,
  `src/agent_hub/requests/routes.py`, `src/agent_hub/requests/device_state.py`
- hub decides: the login runs on the central executor (ADR-538 P2); E-76 adds that the hub decides and sends with each request what a device or executor chose itself:
  the automation and its fall-back (`mode`), where the browser runs, the mailbox and its spam folder and read bounds, the time limits, who may answer the check for humans and for how long, the probe model of `credential.check`, and that the platform's own re-login is an order of the hub; page recognition and the sign-in mail rule are one central version
- depends on: WP-00, WP-31, ADR-538 P2, ADR-538 P6 (CR-17, CR-21, CR-26)
- acceptance: `LOGIN_AUTOMATION` and `LOGIN_SANDBOX` are refused with `config_invalid`; the same login request runs the same way on every executor; a request without `mode` or its time limits is refused with `decision_missing request.<field>`; a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own;
  the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-25.json` and its `ceiling` is lowered by the same count

### WP-26  GitHub identity and connection: one resolution, made centrally
- items: GA-04, GA-05, GA-23, GA-24, GA-25, GA-26, GA-27, GA-28, GA-30, GA-31, GA-32, GA-33, GA-34, GA-35, GA-36, GA-46, GA-55, GB-09, GB-10, GB-11, GB-13, GB-14, GB-15, GB-16, GB-18, GB-19, GB-20, GB-31, GB-34, GB-35, CR-08, CR-10
- files: `src/agent_runner/credentials/identities.py`, `src/agent_runner/github/app.py`, `src/agent_runner/github/connect_store.py`, `src/agent_runner/github/connection.py`, `src/agent_runner/github/device_flow.py`, `src/agent_runner/github/identity.py`, `src/agent_runner/github/labeller.py`, `src/agent_runner/github/listing.py`,
  `src/agent_runner/github/operator.py`, `src/agent_runner/github/ops.py`, `src/agent_runner/github/people.py`, `src/agent_runner/github/precheck.py`, `src/agent_runner/github/reach.py`,
  `src/agent_runner/github/reconcile.py`, `src/agent_runner/github/revoke.py`, `src/agent_runner/github/selection.py`, `src/agent_hub/github/identities.py`, `src/agent_hub/github/device_state.py`, `src/agent_hub/github/routes.py`, `src/agent_hub/credentials/eligibility.py`
- hub decides: the central executor of ADR-538 P4 opens the records; E-76 adds that the resolution is one rule held by the hub and applied once:
  the order in which an identity is tried, whether a person may use a record, the preference for signing identities with write access, whether the operator's account is the last fallback and for whom, the permissions and installation of an App token per operation type, the connect way and its scopes, the next step of an access refusal, and the stored identity choices;
  which account writes a label and the gate's dispatch (GA-55);
  the operation's registration answer names the result (`operation.github_identity`, or `hold`/`fail` with the reason)
- depends on: WP-00, ADR-538 P4, ADR-538 P5 (GA-34), ADR-538 P6 (GA-26, GA-33, GB-09, GB-10, GB-11)
- acceptance: no device resolves an identity, holds a token cache or an operator token file; the same operation acts with the same account whichever device the session runs on; an operation without `github_identity` is held or failed by the hub's word, and a device that gets one without it refuses with `decision_missing operation.github_identity`;
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-26.json` and its `ceiling` is lowered by the same count

### WP-27  GitHub workspace transfers: commit, checkout, merge preparation, push and rebase under one rule set
- items: GA-02, GA-03, GA-06, GA-07, GA-08, GA-09, GA-10, GA-11, GA-16, GA-17, GA-18, GA-19, GA-20, GA-21, GA-22, GA-29, GA-37, GA-51, GA-52, GA-53, GA-54, GB-01, GB-02, GB-03, GB-17, GB-23, GB-24, GB-25, GB-26, GB-27, GB-32, GB-33, GB-36, GB-37, GB-39, GB-51, RV-06
- files: `src/agent_runner/github/actions.py`, `src/agent_runner/github/app_form.py`, `src/agent_runner/github/archives.py`, `src/agent_runner/github/artefacts.py`, `src/agent_runner/github/branches.py`, `src/agent_runner/github/bundle.py`, `src/agent_runner/github/checkout.py`, `src/agent_runner/github/commit.py`, `src/agent_runner/github/fork.py`, `src/agent_runner/github/issues.py`,
  `src/agent_runner/github/joblogs.py`, `src/agent_runner/github/merge3.py`, `src/agent_runner/github/merge_base.py`, `src/agent_runner/github/merge_commit.py`, `src/agent_runner/github/merge_lists.py`, `src/agent_runner/github/merge_prep.py`, `src/agent_runner/github/pages.py`, `src/agent_runner/github/pull_list.py`, `src/agent_runner/github/pulls.py`, `src/agent_runner/github/push.py`,
  `src/agent_runner/github/rebase.py`, `src/agent_runner/github/repos.py`, `src/agent_runner/github/snapshot.py`, `src/agent_runner/github/tarsafe.py`, `src/agent_hub/github/limits.py` (new), `src/agent_hub/github/operation_decisions.py` (new)
- hub decides: the central executor of ADR-538 P4 builds trees, merges and pushes; E-76 adds that every rule and bound is one central version sent as parameters, not release content of a device:
  commit limits, secret patterns, protected names and artefact lists, author, committer and co-authors, the signing identity, archive and export bounds, the three-way merge rules and their time and read limits, the fast-forward rule, paging and result cuts,
  and one clock - the central executor's - for everything written to GitHub and into records
- depends on: WP-00, WP-26, WP-28, WP-29, ADR-538 P4
- acceptance: the device executes none of these operations and keeps no archive cache, merge preparation or checkout facts; a commit refused for a secret or a limit is refused the same way for every session; a merge prepared in a session that moved continues;
  the guest's part (snapshot, import) takes its bounds from the operation and refuses with `decision_missing operation.<field>` when one is absent; a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own;
  the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-27.json` and its `ceiling` is lowered by the same count

### WP-28  Branch keeper, conflict watch, moved-target check, outcomes and pull-request links run centrally
- items: GA-38, GA-39, GA-40, GA-41, GA-42, GA-43, GA-44, GA-45, GB-04, GB-05, GB-06, GB-07, GB-08, GB-12, GB-40, GB-44, GB-45, GB-46, GB-47, GB-48, GB-49, CT-21, CT-22, CT-23, CT-44, DW-04
- files: `src/agent_runner/contexts/involvement.py`, `src/agent_runner/contexts/obligations.py`, `src/agent_runner/contexts/outcomes.py`, `src/agent_runner/contexts/prlinks.py`, `src/agent_runner/contexts/tasks.py`, `src/agent_runner/github/events.py`,
  `src/agent_runner/github/migration_note.py`, `src/agent_runner/github/migration_numbers.py`, `src/agent_runner/github/moved_target.py` (removed with ADR-1316 P9b), `src/agent_runner/github/operator_audit.py`,
  `src/agent_runner/github/tasks.py`, `src/agent_runner/github/watch.py`, `src/agent_hub/contexts/involvement.py`, `src/agent_hub/contexts/watch.py`, `src/agent_hub/contexts/outbox.py`, `src/agent_hub/tasks/completion.py`, `src/agent_hub/tasks/links.py`, `contracts/api/device-pr-links-post.request.json`,
  `contracts/api/device-pr-involvement-post.request.json`, `contracts/api/device-pr-outcomes-post.request.json`, `contracts/api/device-pr-watch-post.request.json`
- hub decides: the central executor of ADR-538 P4 makes the reads and the merge; E-76 adds that the hub owns the schedule and the selection:
  which pull requests are watched, kept and read for their outcome and when (the next run as `next_at` per pull request, or the job itself), for whom and with which identity a round acts, whether a round may act now (session state, waiting prompts, pauses), what a moved base leads to (`quiet`, `notice`, `merge`), the migration-number assessment and renumbering, the link,
  role and involvement of every operation across devices, and every notice as a prompt of the one prompt path (WP-07) with its text
- depends on: WP-00, WP-07, WP-11, ADR-538 P4
- acceptance: no device runs a keeper or watch tick, polls an outcome or registers a link; a task whose device is off is still booked when its pull request merges; a push on one device and the pull request opened on another are matched; a notice is told once per base tip whichever device hosts the session;
  the four device routes for links, involvement, outcomes and watch accept only central executors; a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-28.json` and its `ceiling` is lowered by the same count

### WP-29  Merge gate and text rules: the hub holds verdicts, criteria and the rule texts
- items: GA-01, GA-47, GA-48, GA-49, GA-50, GB-41, GB-42, GB-43, MI-33, GU-31, DY-01, DY-02, EB-01, EB-02, EB-03, EE-05, RG-01, RG-02, RG-03, RG-04
- files: `src/agent_cli/a38_review.py`, `src/agent_cli/readme_only.py`, `src/agent_runner/github/a38.py`, `src/agent_runner/github/comments.py`, `src/agent_runner/github/merge.py`, `src/agent_runner/github/text_gate.py`, `src/agent_runner/github/text_rules.py`, `src/agent_runner/github/vendor_names.py`, `src/agent_runner/reviews/criteria.py`, `src/agent_runner/reviews/executors.py`,
  `src/agent_runner/reviews/op_prechecks.py`, `src/agent_runner/reviews/store.py`, `src/agent_hub/github/merge_rules.py` (new), `src/agent_hub/github/text_rules.py` (new), `src/agent_hub/github/verdicts.py` (new), one new hub migration (`review_verdict`), `src/agent_runner/github/approval-policy.json`, `src/agent_runner/github/approval_gate.py`, `src/agent_runner/github/approval_policy.py`,
  `src/agent_runner/reviews/gate_facts.py`, `src/agent_cli/a38.py`, `src/agent_cli/a38_guard.py`, `src/agent_cli/pr_guard_config.py`, `src/agent_cli/a38_job_adapters/__init__.py`, `src/agent_cli/a38_job_adapters/commands.py`, `src/agent_cli/a38_job_adapters/common.py`, `src/agent_cli/a38_job_adapters/compose.py`, `src/agent_cli/a38_job_adapters/http_smoke.py`,
  `src/agent_cli/a38_job_adapters/immutable.py`
- hub decides: the hub stores every `review.verdict` and decides the merge gate (criteria, separation of duties, protected base, the agent CI gate of WP-20, no direct push onto the default branch) and sends `operation.merge: approved` or the refusal naming what is missing;
  the comment rules, the A38 review-comment check and the vendor-name list exist once, applied by the one client that writes to GitHub (the central executor, ADR-538 P4), with the pre-check next to it
- depends on: WP-00, WP-19, WP-20, WP-28, ADR-538 P4, ADR-538 P7 (GU-31)
- acceptance: a verdict given on one device counts for a merge requested on another, and a `rejected` verdict blocks it everywhere; no device or guest holds a term list or rule text that decides; `github.merge` without `operation.merge` is refused with `decision_missing operation.merge`;
  a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-29.json` and its `ceiling` is lowered by the same count

### WP-30  GitHub request budget and answer cache are held once per account
- items: GA-12, GA-13, GA-14, GA-15, GB-28, GB-29, GB-30, GB-50, DW-02, DW-03
- files: `src/agent_runner/github/client.py`, `src/agent_runner/github/events.py`, `src/agent_runner/github/hints.py`, `src/agent_runner/github/quota.py`, `src/agent_hub/github/budget.py` (new)
- hub decides: the central executor of ADR-538 P4 is the one client: it holds the budget scheduler of an account's quota, the answer cache and the wait of a step for all sessions; the hub sends the priority of background work and the wait bound as fields of the operation (`operation.wait`: `quota_s`, `priority`) and the endpoints and App IDs are settings of the central executor only
- depends on: WP-00, WP-29, WP-27, ADR-538 P4, ADR-538 P6 (GA-15)
- acceptance: no device counts a quota or answers a read from a cache of its own; ten devices together stay inside one account's limit; an operation without `wait` is not held by a device default (`decision_missing operation.wait`); a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own;
  the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-30.json` and its `ceiling` is lowered by the same count

### WP-31  Mail, debug sign-in, Pages deployments and released credentials: one central release check
- items: CR-13, CR-32, CR-33, CR-34, CR-40, CR-41, CR-42, CR-43, CR-44, CR-45, CR-46, EB-04
- files: `src/agent_runner/cfpages/access.py`, `src/agent_runner/cfpages/client.py`, `src/agent_runner/cfpages/executors.py`, `src/agent_runner/cfpages/files.py`, `src/agent_runner/cfpages/op_prechecks.py`, `src/agent_runner/credentials/released.py`, `src/agent_runner/dfxdebug/access.py`, `src/agent_runner/dfxdebug/dto.py`, `src/agent_runner/dfxdebug/executors.py`,
  `src/agent_runner/dfxdebug/limits.py`, `src/agent_runner/dfxdebug/op_prechecks.py`, `src/agent_runner/mail/executors.py`, `src/agent_runner/mail/mailboxes.py`, `src/agent_runner/mail/reader.py`, `src/agent_hub/mailboxes/store.py`, `src/agent_hub/mailboxes/routes.py`, `src/agent_hub/credentials/released.py` (new), `src/agent_hub/credentials/operation_decisions.py` (new),
  `src/agent_runner/loki/access.py`, `src/agent_runner/loki/executors.py`, `src/agent_runner/loki/op_prechecks.py`, `src/agent_runner/loki/reads.py`
- hub decides: whether a credential is released to a workgroup is checked once, at the hub before it routes and by the central executor that opens the record (ADR-538 P4): the mailbox a session may read and the one chosen by ID or name, the debug sign-in and its rate limits, the Cloudflare Pages token and project (not named by ADR-538:
  it moves to the central executor with this package), the deployable files, the smoke-test address, retryability and waits as fields of the operation (`operation.pages`, `operation.mail`: `wait_s`, `window_s`)
- depends on: WP-00, ADR-538 P4, ADR-538 P7 (CR-34, CR-46)
- acceptance: no device opens a mailbox, debug or Pages record; rate limits count per sign-in across devices; a deployment's smoke test and retry follow the sent fields and an operation without them is refused with `decision_missing operation.pages`; a test per sent field proves that the device refuses with `decision_missing <field>` when the field is absent and applies no default of its own;
  the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-31.json` and its `ceiling` is lowered by the same count

### WP-32  Key, wrap and setting remnants that leave the device with the strip
- items: CR-50, CR-52, CR-57, CR-59, SE-61, MI-11, MI-39, AM-01
- files: `src/agent_runner/catchup/plan.py`, `src/agent_runner/catchup/reconcile.py`, `src/agent_runner/crypto/log/batch.py`, `src/agent_runner/crypto/log/catchup.py`, `src/agent_runner/crypto/log/rotation.py`, `src/agent_runner/crypto/log/wraps.py`, `src/agent_runner/install/hosttools.py`, `src/agent_runner/orgs/keys.py`, `src/agent_runner/platformkey/reconcile.py`,
  `src/agent_runner/platformkey/sync.py`, `src/agent_hub/device/keys.py`, `src/agent_hub/device/wraps.py`
- hub decides: nothing new is decided on a device: which scope keys exist, who is entitled to which key and which wraps are created is the hub's recipient rule and the central executor's work (ADR-538 P5-P7);
  the credential settings, provider endpoints, login programs and the platform model key are settings of the central executor, and the unused copies of the hub's append checks and the downloaded login program are deleted
- depends on: WP-16, WP-02, WP-00, ADR-538 P5 (CR-52), ADR-538 P6, ADR-538 P7 (CR-50, CR-57, SE-61)
- acceptance: `hardware_only` passes on every runner device; every credential variable of MI-11 and AM-01 is refused with `config_invalid`; no device plans or creates a wrap; the dead code of CR-59 is removed with its tests; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-32.json` and its `ceiling` is lowered by the same count

### WP-33  Organization skill sets: the source, the pin and the read are decided centrally
- items: AD-02, AD-03, AD-04
- files: `src/agent_guest/skills.py`, `src/agent_runner/skills/fetch.py`, `src/agent_runner/skills/manifest.py`, `src/agent_runner/skills/session_request.py`, `src/agent_runner/skills/settings.py`
- hub decides: the party that reads the workgroup's skill settings (the hub from metadata, the central executor for the sealed setting) names the source of each session; the central executor pins it with the task owner's connection, reads and checks the set with the platform's time limits and retry, and hands it sealed to the guest with the session start (`skills` of the session entry);
  the device keeps no set and resolves no override
- depends on: WP-00, WP-26, ADR-538 P4, ADR-538 P7
- acceptance: two devices start the same session with the same pinned set or fail it the same way; a start without the session's `skills` field fails `decision_missing skills` instead of resolving a source on the device; the device holds no `skill-sets` directory; the guest checks a set by the rule and limits sent with it and fails `decision_missing skills.<field>` without them;
  the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-33.json` and its `ceiling` is lowered by the same count

### WP-34  Telegram bridge: the hub names the server of a bot, the central executor admits, links, delivers and mirrors
- items: TG-01, TG-02, TG-03, TG-04, TG-05, TG-06, TG-07, TG-08, TG-09, TG-10, TG-11, TG-12, TG-13, TG-14, TG-15, EC-01, EC-03
- files: `src/agent_runner/telegram/__init__.py`, `src/agent_runner/telegram/bot.py`, `src/agent_runner/telegram/bridge.py`, `src/agent_runner/telegram/client.py`, `src/agent_runner/telegram/forms.py`, `src/agent_runner/telegram/forwarded.py`, `src/agent_runner/telegram/inbound.py`, `src/agent_runner/telegram/linking.py`, `src/agent_runner/telegram/mirror.py`,
  `src/agent_runner/telegram/reconcile.py`, `src/agent_runner/telegram/requests.py`, `src/agent_runner/telegram/store.py`, `src/agent_runner/telegram/tasks.py`, `src/agent_runner/telegram/texts.py`, `src/agent_runner/telegram/media.py`, `src/agent_runner/telegram/questions.py`, `src/agent_runner/telegram/questionform.py`
- hub decides: the hub names the one server of each owner's bot and the session its texts go to, sets the bot's state from raw reports, folds counter repeats in its own audit window and orders the resume of a paused orchestrator; the order of the bridge carries the intervals, the hold limit, the retry counts, the retention and the default and cap of a rate-limit pause;
  the central executor of ADR-538 holds the token, applies the one admission and link rule on content the hub must not read, keeps the texts, the pause and the ledger of delivered and mirrored messages, and writes the record by the hub's version rule
- depends on: WP-00, WP-07, WP-13, WP-17, WP-24, ADR-538 P4, ADR-538 P6 (TG-05, TG-12), ADR-538 P7 (TG-06, TG-07, TG-08, TG-13, TG-14, TG-15)
- acceptance: no runner device opens the bot record, calls the Bot API or reads a chat text, and `src/agent_runner/telegram/` holds no rule, count, interval or text; a device not named by the hub starts no poller; two devices with sessions of one owner never both poll; a text held on one server is delivered or ended with the same count after the server changes;
  an order without a needed field is refused with `decision_missing <field>`; the allow-list entries of these items are removed from `tests/platform/runner_decisions/WP-34.json` and its `ceiling` is lowered by the same count

### WP-SUB  The hub chooses the subscription of a session
- items: MQ-21, MQ-22, MQ-25, MQ-33, MQ-34, MQ-42, MQ-43, MQ-44, SE-10, SE-37, SE-53
- referenced: #818

### WP-LOAD  One load score per device
- items: SE-01, SE-02, SE-03, SE-04, SE-05, VM-01, VM-02, VM-03, VM-04, VM-05, VM-07, VM-27, VM-29, MI-02, WV-10, WV-14
- referenced: #819

## Order and parallel lanes

WP-00 comes first and blocks everything else.
After it, packages of different lanes run at the same time; inside a lane the order is the one written.

- Lane VM (no ADR-538 dependency): WP-LOAD (#819) -> WP-01 -> WP-02; WP-04 -> WP-03 (after WP-LOAD).
- Lane sessions: WP-01 and WP-SUB (#818) -> WP-06 -> WP-07 -> WP-12 and WP-08; WP-09 -> WP-10 (after WP-06).
- Lane single packages (start right after WP-00, in parallel with everything): WP-14, WP-16, WP-05, WP-13, WP-15, WP-18, WP-23.
  Their items without an ADR-538 dependency can be merged at once; the items that name a package of ADR-538 wait for it, and AR-05 of WP-15 waits for WP-07, which owns `terminal/attached.py` (a package may be delivered in two pull requests along that line, never mixed with another package).
- Lane contexts (after WP-06): WP-11 -> WP-17.
- Lane Telegram (develop #706, after ADR-538 P4): WP-34 after WP-07, WP-13, WP-17 and WP-24.
- Lane model access (after ADR-538 P3 and WP-SUB): WP-22 -> WP-21 -> WP-24 (also needs P2 and WP-26); WP-31 -> WP-25 (P2).
- Lane GitHub (after ADR-538 P4): WP-26, WP-20 and WP-28 (after WP-07 and WP-11) in parallel; WP-19 (after WP-03) and WP-20 -> WP-29; WP-28 -> WP-29 (DY-01); WP-26, WP-28 and WP-29 -> WP-27 -> WP-30; WP-33 after WP-26.

Up to 11 packages can be open at the same time directly after WP-00 (WP-04, WP-05, WP-09, WP-13, WP-14, WP-15, WP-16, WP-18, WP-23, WP-26, WP-31), as far as their ADR-538 packages are live;
WP-01 and WP-20 follow WP-LOAD (#819), WP-22 follows WP-SUB (#818), WP-11 follows WP-06 (DV-04), WP-08 follows WP-07 (SE-40 in `subagents/remote.py`), the last item of WP-15 follows WP-07 (AR-05 in `terminal/attached.py`), and WP-32 starts after WP-02, WP-16 and ADR-538 P6.

The critical path without ADR-538 is WP-00 -> WP-LOAD -> WP-01 -> WP-06 -> WP-07 -> WP-12 (five packages after the foundation; WP-06 also waits for WP-SUB).
The longest path overall ends in the GitHub lane: WP-00 -> WP-LOAD -> WP-01 -> WP-06 -> WP-07 -> WP-28 -> WP-29 -> WP-27 -> WP-30, gated by ADR-538 P4 from WP-28 on, with WP-27 (37 items) as its largest pull request; ADR-538 P7 closes the last items of WP-04, WP-06, WP-07, WP-08, WP-09, WP-10, WP-11, WP-12, WP-15, WP-17, WP-18, WP-19, WP-20, WP-22, WP-27, WP-29, WP-31 and WP-32.

WP-SUB and WP-LOAD name no files yet.
Their items share these files with numbered packages, which therefore list them under `depends on` and take the files over after #818 and #819:
`model/access.py`, `model/operator.py`, `model/selection.py`, `model/reconcile.py` (WP-21), `model/fallback.py`, `model/tasks.py` (WP-22), `sessions/start.py`, `sessions/service.py`, `startguard/reconcile.py` (WP-06), `prompts/resume.py`, `subagents/controller.py`, `subagents/remote.py` (WP-07), `vm/capacity.py`, `vm/lifecycle.py`, `vm/records.py` (WP-01), `workvm/manager.py`,
`workvm/service.py` (WP-03).
One exception: `config.py` belongs to WP-00, which does not wait for #819 and leaves the four settings of MI-02 (`MEMORY_RESERVE_MIB`, `CPU_LOAD_MAX_PERCENT`, `VM_LOAD_MAX_PERCENT`, `VM_DISK_FREE_MIN_MIB`) untouched for it.
Files named only by items of WP-SUB or WP-LOAD (`admission.py`, `model/hosted.py`, `model/pauses.py`, `model/policy.py`, `model/session_request.py`, `workvm/capacity.py`) belong to those two tasks.

Later items of files `additions-*.md` go into the package that owns the file they name; an item in a file no package owns opens a new package.

The `depends on` line of each package is authoritative: the cross list below adds orders the lanes above do not show, for example WP-21 after WP-06 and WP-25, and WP-32 after WP-02 and WP-16.

Items that name a file another package owns (the item's package makes the edit after the owner's package is merged, see the first paragraph; `config.py` follows the settings rule there):

- WP-02 -> WP-01: VM-32, VM-38 in `vm/lifecycle.py`; VM-30 in `vm/records.py`; VM-31 in `vm/tasks.py`
- WP-03 -> WP-04: WV-01, WV-17 in `workvm/browser.py`
- WP-03 -> WP-LOAD: RV-02 in `workvm/capacity.py`
- WP-07 -> WP-06: SE-15 in `sessions/service.py`
- WP-08 -> WP-07: SE-40 in `subagents/remote.py`
- WP-11 -> WP-06: DV-04 in `sessions/events.py`
- WP-15 -> WP-07: AR-05 in `terminal/attached.py`
- WP-17 -> WP-11: CT-10 in `contexts/checkpoint.py`
- WP-19 -> WP-03: WV-03, WV-39, WV-42 in `workvm/manager.py`; WV-03 in `workvm/testrun.py`
- WP-21 -> WP-06: DV-02 in `sessions/desired.py`; MI-09 in `sessions/service.py`
- WP-21 -> WP-22: MQ-32 in `model/revocation.py`; MQ-38 in `model/tasks.py`
- WP-21 -> WP-25: MI-09 in `login/requests.py`
- WP-21 -> WP-31: EB-06 in `loki/reads.py`
- WP-24 -> WP-21: MQ-48 in `model/exhaustion.py`; MQ-51 in `model/gateways.py`; MQ-47, MQ-49 in `quota/subscription.py`
- WP-24 -> WP-26: CR-09 in `credentials/identities.py`
- WP-25 -> WP-31: GU-32 in `mail/reader.py`
- WP-27 -> WP-26: GA-22 in `github/device_flow.py`
- WP-27 -> WP-28: GA-22 in `github/keeper.py` (gone with ADR-1316 P9a)
- WP-27 -> WP-29: GA-22 in `github/a38.py`
- WP-28 -> WP-11: CT-21, CT-22 in `contexts/store.py`
- WP-29 -> WP-28: DY-01 in `github/migration_note.py` (`github/keeper_migrations.py` until ADR-1316 P9a), `github/migration_numbers.py`
- WP-29 -> WP-19: GU-31 in `workvm/full_suite.py`
- WP-29 -> WP-20: GU-31 in `ci/github.py`
- WP-30 -> WP-27: GA-14 in `github/commit.py`
- WP-30 -> WP-29: DW-03 in `github/merge.py`
- WP-32 -> WP-02: MI-39 in `install/root.py`
- WP-32 -> WP-16: MI-11 in `doctor/checks.py`
- WP-34 -> WP-13: EC-01 in `agent_guest/transcribe.py`

WP-00 edits no file of another package: `Config` serves the values of its settings from the hub's `decisions`, so their use sites stay as they are.

## The five highest risks

1. MI-31 - a desired state without the section `agent_profiles` deletes the stored profiles on the device, which means every right for every session: a missing field widens the rights of review, read-only and orchestrator sessions instead of failing closed (WP-09).
2. GA-47 - the merge gate judges verdicts and separation of duties from the operation rows of one device, so a `rejected` verdict given on another device is not seen and the merge goes through: the release rule of the platform depends on where a session happens to run (WP-29, with MI-33 and MQ-15).
3. CT-05 - each device decides from its own ledger whether a VM may be replaced, so one device replaces a VM whose session has no usable checkpoint and the work of that session is lost for good (WP-11, with VM-33 and VM-39).
4. MQ-40 - each device adds only its own uncounted cost to the platform budget, so several devices of one organization overshoot the day's budget together, and the same pattern lets a device with an older desired state cross to a billed access without consent (MQ-22): real money is spent by a per-device estimate (WP-21, WP-SUB).
5. CR-01 - the acting person of a turn is worked out and kept on the device, so after a move an operation is attributed to nobody or to another person: rights, GitHub identity, commit author and billing all hang on that one local stamp (WP-15).
