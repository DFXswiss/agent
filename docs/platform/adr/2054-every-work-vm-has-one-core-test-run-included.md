# ADR-2054: Every work VM has exactly one core

Status: Proposed (2026-12-22), corrected on 2026-12-24 (section "Correction of 2026-12-24"); the owner's decision of 2026-12-22 behind the switch `work_vm_one_core_all`; amends [ADR-1836](1836-ordinary-work-vms-have-one-core-test-vms-count-apart.md) and [ADR-1085](1085-vm-sizes-are-cpu-packages.md).
Amended by [ADR-2944](2944-session-rules-are-a-core-with-a-reference-on-demand.md) (contract change `HARNESS-CORE`): a guest with it gets no context line `Work VM size: ...`; its rules point to the topic `work-vm`, which names the one core, and an older guest still gets the line.
Amended by [ADR-5856](5856-no-warm-vm-pool.md) (2027-01-02): decision 5, the paragraph "Warm pool" no longer applies, because no device keeps a work VM in reserve.

- [KONZEPT](../KONZEPT.md): [E-97](../KONZEPT.md#e-97), [E-84](../KONZEPT.md#e-84), [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87), [E-89](../KONZEPT.md#e-89)
- Deviates from DESIGN.md: no
- Summary: While the switch `work_vm_one_core_all` is on, every work VM has exactly one core: the hub names the cap for the scopes `task`, `session` and `browser` in the device state, and its admission of work starts refuses a start of the kind `work` above one core, whatever the device asks.
  This rule does not touch the test VM of one `test.run`, the VM of one CI check or a login VM; they keep their cores.

(Numbered after its pull request, `adr/README.md`; the file name keeps its first wording, because other documents link it.)

## Correction of 2026-12-24 (#2481): the test VM of test.run is no work VM of this rule

This decision counted the test VM of `test.run` among the work VMs.
That was a wrong reading of the owner's words, corrected on 2026-12-24: the words of 2026-12-22 (section "The order") are about work VMs only, and #2054 extended them to the test VM on its own.
The owner's words of 2026-12-24: "test vm sollen beliegib viele kerne haben dürfen".

This section replaces everything below that holds the test VM of `test.run` (the scope `run`, the kind `run`) to one core or calls it a work VM; the text below stays as the record of what #2054 built.

1. **The request.**
   `cpus` of `test.run` (`params_test_run`) is `common.json#/$defs/vm_cpus`, and the guest takes the same sizes (`agent_guest.vmsize.TEST_SIZES`); without `cpus` and without a declaration a test VM has exactly 1 core as before.
   The owner's words of the same day: "standardwert ist 1 kern! wenn mehr benötigt wird soll es explizit angegeben werden wieviele benötigt werde".
   More cores come only from an explicit number, in the request (`cpus`) or in the repository's resource declaration of the command; the platform never chooses more on its own, never rounds and never falls back to another number.
   `workvm.request`, `workvm_exec` and `workvm_browse` keep `work_vm_cpus` (only 1).
2. **The device state.**
   `work_cap_scopes` never names `run`; a runner of every version that knows the field then sizes a test VM by the class table.
3. **The admission.**
   The kind `run` (ADR-1776) is not capped.
   The local start of a test VM has the kind `work`, like every other work VM, so the hub tells it apart by its own record: a ticket above one core is judged as before while the session has an accepted or executing `test.run` that the asking device registered (`starts.TEST_RUNNING`, one indexed statement, read only for a ticket above one core).
   Every other ticket of the kind `work` above one core is refused as before.
   While a `test.run` runs, the runner alone holds the session's other VMs to one core (`work_cap_scopes`).
4. **The lifetime.**
   The lifetime of a test VM (ADR-1849) does not depend on its cores.
5. **The limit of the device.**
   The limit the hub names for a device (`decisions.workvm.max_size`, 8 by default) does not hold a test VM: it is bounded by what the device physically has (`service.run_max_cpus`: the largest size of the class table whose cores the machine has and whose RAM fits beside the host's base need) and by what is free, judged with its real RAM and disk.
   More is refused at once with the largest size the device gives; what is only not free now waits.
   A platform operator can set the limit for one device (`PUT /v1/platform/decisions`, scope `device`); such a value, set by a person, still holds a test VM, a platform or kind default never.
   The hub tells the two apart with `decisions.workvm.max_size_by_person`; while an older hub does not name it, the limit holds as before.
   For every other VM the limit is unchanged.
   Corrected on 2026-12-28 (#3729): the VM of a CI check (scope `ci`) is no work VM either and has the same bound as a test VM.
   Until then the default of 8 cores held it, and a check of 12 or 16 cores ended `limit_exceeded` before its VM started.
6. **What stays open for a later pull request.**
   Numbers of cores outside the class table and an admission that counts cores are not built here; the admission counts RAM and disk, as for every VM.

## The order

The owner's decision of 2026-12-22, in the owner's words: "das ist ein problem, es sollen nur 1 core arbeits vm erlaubt sein".
It answers the figures of production of that day (`hub.work_start`, the 24 hours before about 14:00 UTC), which showed that work VMs above one core were still asked and granted although ADR-1836 holds ordinary work VMs to one core.
Of 2,930 tickets of the kind `work`, 411 asked for more than one core, together about 24,700 of 62,500 GiB of disk.
Work tickets of 1 core: 2,519 asked, 2,197 granted; of 2 cores: 111 and 80; of 4 cores: 244 and 151; of 8 cores: 56 and 29.
CI tickets of 4 cores: 153 asked, 136 granted.
Tickets above one core per day since 2026-12-17: 280, 3,602, 1,507, 325, 1,153 and 201; the largest asked 16 cores.
The disk was the binding resource on all twelve devices; in one hour 41 of 221 tickets waited longer than 60 s and 58 got none.
Where ADR-1836 holds, such tickets can come only from the scope it leaves out: the one-run test VM of `test.run`.

## Decision

1. **One switch, implying the cap.**
   The switch `work_vm_one_core_all` of `src/agent_hub/features.json` is the policy.
   While it is on, the device state names `work_max_cpus` 1 also when `work_vm_one_core` is off, and `work_cap_scopes` names `task`, `session`, `browser` and `run` (`agent_hub.sessions.work_cap.ALL_WORK_SCOPES`).
   While only `work_vm_one_core` is on, ADR-1836 applies unchanged; while both are off, the class table applies.
   No scope `ci` and no scope `login` is ever named.
2. **What a work VM is.**
   Every VM the runner starts for a session: the task and session VMs of `workvm.request`, `workvm_exec` and `workvm_browse`, a subagent's VM, the platform browser and the one-run test VM of `test.run`.
   A request for more than one core on any of these paths is refused, never rounded down (rule E-84 point 2: no rounding and no fallback).
   One core and a request without a size are unchanged.
3. **The hub decides (rule E-76).**
   `POST /v1/device/work-start` (`agent_hub.capacity.starts.dispatch`) answers a ticket of the kind `work` above the cap with the final answer `impossible` and the reason `cap`, the cores asked (`cpus`) and allowed (`max_cpus`) and a message that names the rule and what to do (`work_cap.start_refused`).
   The check comes after the session check (a device that may not start work for the session still gets `403`) and before the poll without the placement lock (`_unjudged`), the placement lock (`agent_hub.scheduler.occupancy`) and every row lock of the task or session.
   On a grant path it adds a comparison in memory and no statement; a refusal runs the session check and the close of the caller's own ticket (the same `UPDATE` a `close` makes), with no placement lock and no task or session row lock, and nothing else.
   Measured (rule E-87, ADR-1191 section 6) in `tests/platform/hub/capacity/test_work_start_timing.py` at the hub's own recording, 20 requests per path, on a work VM with 1 core and 2 GiB, before (develop 6019ed73) and after (this change with that develop merged).
   Max / median in ms: the refusal by the cap 3.0/1.9 (new), admission with grant 55.0/47.6 and 55.1/47.8, with move 65.7/50.8 and 63.8/48.4, renewal 4.2/2.7 and 4.6/3.3; every path within 100 ms (inventory V23).
   It writes no ticket: nothing waits, nothing is granted, and a ticket of a larger size from before the switch ends with the refusal, so it no longer holds the device's one grant.
   A ticket of the kind `ci` is judged as before.
   The runner shows the answer as it shows every `impossible` answer since WORK-DISK: `workvm_unavailable` with the hub's message, not retryable.
4. **The device applies what the hub names.**
   The runner already sizes the test VM of `test.run` with its scope `run` (`agent_runner.workvm.testrun._choice` through `WorkVms.size_for`, and `WorkVms.obtain` through `within_cap`), so a runner of every version that knows `work_cap_scopes` (6 and later) caps the scope `run` as soon as the hub names it, before the run's VM starts.
   An explicit `cpus` other than 1 is refused with `vm_size_invalid` by the guest; the call of an older guest that names more is refused by the runner's cap, as `params_invalid` of `workvm_exec` and `workvm_browse` (whose closed error list has no `vm_size_invalid`) and `vm_size_invalid` of `workvm.request` and `test.run`.
   A resource declaration (`agent-resources`, with or without `memory` and `disk`) is judged by the device's limit `WORKVM_MAX_CPUS` first (`WorkVms.size_for` runs `resources.choose` before it reads the cap).
   One above that limit is refused on every scope, with `params_invalid` of `workvm_exec` and `workvm_browse` and `limit_exceeded` of `workvm.request` and `test.run`: the sentence "This work VM size is above the limit of the device." with the declaration, ending with `work_vm.message`.
   One above one core within the limit is refused by the cap naming its file, line and cores while the hub caps the request's scope (`work_max_cpus` and `work_cap_scopes`): `params_invalid` of `workvm_exec` and `workvm_browse`, `vm_size_invalid` of `workvm.request` and `test.run`.
   The changes on the device are texts: the refusal, the sentence of a drained VM and the context line `Work VM size: ...` name this rule and never point to `test.run` for more cores (`work_cap.tests`, `session_request.harness_line`), and every refusal of a work VM size names `work_vm.message` (section "No larger work VM is offered").
5. **Other paths.**
   - Resize of a running VM: `WorkVms.request` sizes through `size_for` first, so a larger size is refused before a replacement is weighed.
   - Resume of a larger VM: `drained` holds for every capped scope, as ADR-1836 says; a test VM is never resumed.
   - Warm pool: the work VM pool holds only entries of `POOL_CPUS` (4) cores and hands one out only to a request of exactly that size (`WorkVms._from_pool`), which no capped scope can be; with the switch on only CI and login VMs could take one, and the switch `warm_vm_pool` decides whether any is kept (ADR-1824).
     No pool entry of one core is added: the pool's size is a device constant, and changing it would change the pool of CI and login VMs too.
   - Platform browser: `cores_for` starts it with the cap, as ADR-1836 says.
   - Subagents: their VMs have the scope `session` and are capped as before; the Claude session hosts (`session_vm_cpus`) are no work VM and stay outside, as in ADR-1836.
6. **The runner version.**
   `RUNNER_VERSION` rises to 11 with the kind `rule` (`runner_version.RAISES`; version 10 is ADR-1316's): a runner of version 10 sizes correctly but its sentences still offer larger work VMs (`test.run` keeps its sizes, the sizes of a class in a refusal).
   `MINIMUM` does not rise (ADR-1932): no runner of the minimum or later starts a larger VM of the scope `run` once the hub names it, and the hub's refusal in `work_start` holds whatever a runner asks.
7. **What a session sees.**
   The context line `Work VM size: ...` names `test.run`, the rule and the open decision only while the hub names the scope `run`, else the ordinary work VMs alone as ADR-1836 did, without offering a larger test VM; the harness rules (`images/harness/RULES.md`) and the descriptions of `workvm_exec` and `workvm_browse` offer 1 core only (section "No larger work VM is offered").
   The guest's texts are static, since one golden serves every environment; they name the rule and point to the context line, never to an environment.
   The Agent API names the switch in `GET /v1/config` (`features.work_vm_one_core_all`), the scopes in the device state and the reason `cap` in the answer of `POST /v1/device/work-start` (`contracts/changes/ADR-2054.md`).

## No larger work VM is offered (the owner's sharpening of 2026-12-22)

The owner sharpened the decision the same day, in the owner's words: "es sollen nur 1 core arbeits vm erlaubt sein, grössere arbeits vm dürfen gar nicht angeboten werden".
It is not enough that the hub refuses a larger request: no surface offers a work VM above 1 core, and this part is no switch.

1. **The catalogue separates the work-VM offer.**
   `contracts/vm/packages.json` (and its byte copies `src/agent_hub/vm_packages.json` and `src/agent_runner/vm_packages.json`) holds `work_vm`: `cpus` `[1]` and `message`, the fixed first sentence of a refused work VM size.
   This view does not change the class table (`classes`, `message`); this rule does not touch the session VM of a workgroup, a CI VM or history.
   The readers are `agent_hub.vm_size.WORK_CPUS` and `WORK_SENTENCE`, `agent_runner.vm_size.WORK_CPUS`, `WORK_SENTENCE` and `work_message`, and the guest's `agent_guest.vmsize`, which serves only work-VM calls and holds the work-VM view (`SIZES` `{1}`, `SENTENCE` `work_vm.message`).
2. **The inputs take only 1.**
   `common.json#/$defs/work_vm_cpus` (`enum [1]`) is the `cpus` of the request definitions: `params_workvm_request` and `params_test_run` (`ops/objects.json`) and `input_workvm_exec` and `input_workvm_browse` (`mcp/objects.json`), so the advertised input schema of `workvm_exec` and `workvm_browse` names `enum [1]`.
   The stored forms (`stored_params_workvm_request`, `stored_params_test_run`) and the results keep `vm_cpus`, so a record keeps the size its VM really had (E-66); the whole parameters of events written before 2026-12-12 named no `cpus` yet.
   A new guest refuses a `cpus` other than 1 before it forwards or journals a call; an older guest checks against its own bundled contracts, and the hub's cap refuses it at run time.
3. **The texts name one size.**
   The descriptions of `workvm_exec` and `workvm_browse`, the harness rules (`images/harness/RULES.md`, point 4 and the entries of `workvm.request` and `test.run`) and the context line `Work VM size: ...` offer 1 core only.
   So do the refusal and drain sentences of the runner (`work_cap.tests` no longer points to `test.run` for more cores), the declaration hints and the limit sentence of `agent_runner.workvm.resources`, the guide of the agent tool and the specs.
   Every `vm_size_invalid` of a work VM starts with `work_vm.message` and names no size of a class (`VmSizeInvalid.work_reason`).
4. **The parameter per surface.**
   - `cpus` of `workvm_exec`, `workvm_browse`, `workvm.request` and `test.run`: kept, with the one value 1, because running sessions and the operation contracts of older guests name it; removing it would turn a session's `cpus: 1` into `params_invalid`.
   - The resource declaration `agent-resources`: kept as a format, `cpus=1` is valid, because repositories hold declarations the runner must keep reading strictly; a larger one is refused by the hub's cap naming the rule while the hub caps the request's scope.
   - `--session-vm-cpus` of the agent tool, `session_vm_cpus` of the API and the web's size select: unchanged, the session VM is no work VM.
   - `.agent/ci.json` and the CI definitions: unchanged, a CI check is no work VM; its legacy names stay as history of the transition.
5. **Where the line runs.**
   A work VM is a VM of the scopes `task`, `session`, `browser` and `run` of `agent_runner.workvm.manager.WorkVms` that a session asks for (`request`, `call`, `agent_runner.workvm.testrun.TestRuns`, `agent_runner.workvm.browser`), and every ticket of the kind `work` of `POST /v1/device/work-start`.
   The session VM of a workgroup (`agent_hub.workgroups.session_vm`, `vm_cpus` of the device state, `agent_runner.vm.pool`) and a CI check (scope `ci`, `agent_runner.ci.area`, `.agent/ci.json`, the kind `ci` of the admission) are no work VMs, and this rule does not change their size; a CI VM keeps its cores, and a login VM (scope `login`) keeps `LOGIN_CPUS`.
6. **The switch.**
   The offer is gone without a switch: for the ordinary work VMs the cap of `work_vm_one_core` already holds wherever it is on, so nothing runs differently there.
   One part changes running behaviour without a switch: a session of a new guest that names `cpus` above 1 for `test.run` is refused by the guest's schema and size check, while an older guest and a repository declaration are refused only while `work_vm_one_core_all` is on.
   The static schema cannot depend on a switch, so the consistent option in the sense of the owner's sentence is that no input offers more; the pull request therefore declares no auto-merge class.
   The hub's refusal in `work_start` and the runtime refusal of a `test.run` declaration stay behind `work_vm_one_core_all`.

## Open decision of the owner

Settled by the correction of 2026-12-24: a test that needs more than one core and its 2 GiB of RAM names more cores for its test VM.
The CI checks of `.agent/ci.json` are no work VMs: they keep their cores, and this rule does not change their size.

## Activation, compatibility and rollback

- Activation: the normal release (runners first, then the hub, as for every rise of the runner version), then the one line of the switch for the environment in `src/agent_hub/features.json`.
- Compatibility: an older hub names neither `run` nor the reason `cap`, so a new runner caps as ADR-1836 says; a runner of version 6 to 10 under a new hub caps the scope `run` and shows the hub's refusal with its old wording; an older device reads the answer `impossible` with its message as before.
- Rollback: the one line of the switch off; the device state names the scopes of ADR-1836 again (or null with `work_vm_one_core` off), and the admission judges larger starts as before.

## Reused and added

- Reused:
  - the hub's cap of ADR-1836: `work_max_cpus` (`src/agent_hub/sessions/work_cap.py:61`) and `work_cap_scopes` (`:69`), named in the device state (`src/agent_hub/sessions/device_state.py:462`);
  - the runner's reader `work_cap.of` (`src/agent_runner/workvm/work_cap.py:70`) and `WorkVms.size_for` (`src/agent_runner/workvm/manager.py:1466`), `within_cap` (`:1506`), `cores_for` (`:1517`), `drained` (`:1523`) and `requested_cpus` (`:5589`);
  - the test run's sizing with its scope `RUN_SCOPE` (`src/agent_runner/workvm/manager.py:404`, `src/agent_runner/workvm/testrun.py:422`);
  - the admission `starts.dispatch` (`src/agent_hub/capacity/starts.py:462`) and its `_close` (`:320`), the answer `impossible` of WORK-DISK and the runner's handling of it (`src/agent_runner/workvm/service.py:219`).
- Added:
  - the switch `work_vm_one_core_all` (`src/agent_hub/features.json:236`, `src/agent_hub/features.py:180`);
  - at the hub `ALL_WORK_SCOPES` (`src/agent_hub/sessions/work_cap.py:45`), `CAP` (`:50`), `all_work` (`:56`), `start_cap` (`:77`) and `start_refused` (`:87`), the check in `starts.dispatch` (`src/agent_hub/capacity/starts.py:476`) and the switches it takes (`src/agent_hub/device/routes.py:342`);
  - the work-VM view of the catalogue `work_vm` (`contracts/vm/packages.json:31`, `src/agent_hub/vm_packages.json:31`, `src/agent_runner/vm_packages.json:31`), read as `WORK_CPUS` and `WORK_SENTENCE` (`src/agent_hub/vm_size.py:156`, `:161`; `src/agent_runner/vm_size.py:126`, `:129`);
  - `VmSizeInvalid.work_reason` (`src/agent_runner/vm_size.py:165`) with `work_message` (`:170`, `:180`), used by `requested_cpus`, `size_for`, the default refusal, the pre-check (`src/agent_runner/operations/checks.py:916`) and the declaration errors and limit sentence (`src/agent_runner/workvm/resources.py:177`, `:996`);
  - `common.json#/$defs/work_vm_cpus` (`contracts/common.json:274`), taken by `params_workvm_request` and `params_test_run` (`contracts/ops/objects.json:1305`, `:1763`) and by `input_workvm_exec` and `input_workvm_browse` (`contracts/mcp/objects.json:1950`, `:2647`);
  - the answer of the reason `cap` (`contracts/api/device-work-start.response.json:79`);
  - the runner's sentences `work_cap.tests` (`src/agent_runner/workvm/work_cap.py:61`), `refusal` (`:104`) and `drain` (`:114`), and the context line `session_request.harness_line` (`src/agent_runner/workvm/session_request.py:24`);
  - the runner version 11 (`src/agent_runner/sync/ws.py:76`, `src/agent_hub/device/runner_version.py:106`);
  - the guest's work-VM size `SIZES` and `SENTENCE` (`src/agent_guest/vmsize.py:33`, `:36`), the descriptions of `workvm_exec` and `workvm_browse` (`src/agent_guest/mcp_tools/workvm_exec.py:33`, `src/agent_guest/mcp_tools/workvm_browse.py:21`) and the contract change `src/agent_guest/contract_changes/ADR-2054-WORK-VM-ONE-CORE.json`;
  - the tests `tests/platform/test_no_larger_work_vm_offered.py` (the offer scan, `offers` at `:49`), `tests/platform/hub/capacity/test_work_start_cap.py` and the measured path of `tests/platform/hub/capacity/test_work_start_timing.py:317`.
