# ADR-2054: Every work VM has exactly one core, the test VM of test.run included

Status: Proposed (2026-12-22); the owner's decision of 2026-12-22 behind the switch `work_vm_one_core_all`; amends [ADR-1836](1836-ordinary-work-vms-have-one-core-test-vms-count-apart.md) and [ADR-1085](1085-vm-sizes-are-cpu-packages.md).

- [KONZEPT](../KONZEPT.md): [E-96](../KONZEPT.md#e-96), [E-84](../KONZEPT.md#e-84), [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87), [E-89](../KONZEPT.md#e-89)
- Deviates from DESIGN.md: no
- Summary: While the switch `work_vm_one_core_all` is on, every work VM has exactly one core: the hub names the cap for the scopes `task`, `session`, `browser` and `run` in the device state, and its admission of work starts refuses a start of the kind `work` above one core, whatever the device asks.
  The VM of one CI check and a login VM keep their sizes.

(Numbered after its pull request, `adr/README.md`.)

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
   The check comes after the session check (a device that may not start work for the session still gets `403`) and the placement lock, and before any row of the task or session is taken.
   It is a constant comparison; the only statement it adds is the close of the caller's own open ticket of that size, the same `UPDATE` a `close` makes, so the call stays within 100 ms (rule E-87).
   It writes no ticket: nothing waits, nothing is granted, and a ticket of a larger size from before the switch ends with the refusal, so it no longer holds the device's one grant.
   A ticket of the kind `ci` is judged as before.
   The runner shows the answer as it shows every `impossible` answer since WORK-DISK: `workvm_unavailable` with the hub's message, not retryable.
4. **The device applies what the hub names.**
   The runner already sizes the test VM of `test.run` with its scope `run` (`agent_runner.workvm.testrun._choice` through `WorkVms.size_for`, and `WorkVms.obtain` through `within_cap`), so a runner of every version that knows `work_cap_scopes` (6 and later) caps the scope `run` as soon as the hub names it, before the run's VM starts.
   An explicit `cpus` and a resource declaration (`agent-resources`, with or without `memory` and `disk`) above one core are refused with `vm_size_invalid`, naming each source and its cores.
   The only change on the device is the wording: while the hub names `run`, the refusal, the sentence of a drained VM and the context line `Work VM size: ...` name this rule instead of pointing to `test.run` for more cores (`work_cap.tests`, `session_request.harness_line`).
5. **Other paths.**
   - Resize of a running VM: `WorkVms.request` sizes through `size_for` first, so a larger size is refused before a replacement is weighed.
   - Resume of a larger VM: `drained` holds for every capped scope, as ADR-1836 says; a test VM is never resumed.
   - Warm pool: the work VM pool holds only entries of `POOL_CPUS` (4) cores and hands one out only to a request of exactly that size (`WorkVms._from_pool`), which no capped scope can be; with the switch on only CI and login VMs could take one, and the switch `warm_vm_pool` decides whether any is kept (ADR-1824).
     No pool entry of one core is added: the pool's size is a device constant, and changing it would change the pool of CI and login VMs too.
   - Platform browser: `cores_for` starts it with the cap, as ADR-1836 says.
   - Subagents: their VMs have the scope `session` and are capped as before; the Claude session hosts (`session_vm_cpus`) are no work VM and stay outside, as in ADR-1836.
6. **The runner version.**
   `RUNNER_VERSION` rises to 9 with the kind `rule` (`runner_version.RAISES`): a runner of version 8 sizes correctly but its sentences still say that `test.run` keeps its sizes.
   `MINIMUM` does not rise (ADR-1932): no runner of the minimum or later starts a larger VM of the scope `run` once the hub names it, and the hub's refusal in `work_start` holds whatever a runner asks.
7. **What a session sees.**
   The context line `Work VM size: ...` names the rule and the open decision while the hub names `run`; the harness rules (`images/harness/RULES.md`) and the description of `workvm_exec` say that `test.run` is held to the cap when that line names it, and the description of `workvm_browse` points to that line.
   The guest's texts are static, since one golden serves every environment; they name the rule and point to the context line, never to an environment.
   The Agent API names the switch in `GET /v1/config` (`features.work_vm_one_core_all`), the scopes in the device state and the reason `cap` in the answer of `POST /v1/device/work-start` (`contracts/changes/ADR-2054.md`).

## Open decision of the owner

A test that cannot run on one core and its 2 GiB of RAM cannot run in a work VM while the switch is on.
Which such tests exist and what happens to them is a decision of the owner; this decision weakens the rule for none of them.
The CI checks of `.agent/ci.json` are no work VMs and keep their sizes.

## Activation, compatibility and rollback

- Activation: the normal release (runners first, then the hub, as for every rise of the runner version), then the one line of the switch for the environment in `src/agent_hub/features.json`.
- Compatibility: an older hub names neither `run` nor the reason `cap`, so a new runner caps as ADR-1836 says; a runner of version 6 to 8 under a new hub caps the scope `run` and shows the hub's refusal with its old wording; an older device reads the answer `impossible` with its message as before.
- Rollback: the one line of the switch off; the device state names the scopes of ADR-1836 again (or null with `work_vm_one_core` off), and the admission judges larger starts as before.

## Reused and added

- Reused: `agent_hub.sessions.work_cap` and `agent_runner.workvm.work_cap` of ADR-1836, `WorkVms.size_for`, `within_cap` and `drained`, the answer `impossible` of WORK-DISK and the runner's handling of it (`agent_runner.workvm.service.HubLink.start_request`).
- Added: `work_cap.all_work`, `ALL_WORK_SCOPES`, `start_cap` and `start_refused` at the hub, the third answer of `contracts/api/device-work-start.response.json`, and `work_cap.tests` and `all_tests` at the runner.
