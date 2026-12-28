# ADR-1849: A test or CI VM lives at most 90 minutes from its allocation

Status: Proposed (2026-12-19); behind the switch `run_vm_lifetime` (`src/agent_hub/features.json`); amends [ADR-080](080-test-runs-as-operations.md) and the CI VMs of 16-ci-runners.md.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-90](../KONZEPT.md#e-90)
- Deviates from DESIGN.md: no
- Summary: While the switch `run_vm_lifetime` is on, the hub names the lifetime of the VM of one `test.run` and of one CI check or central build in the device state (`run_vm_lifetime`): a bound of 5400 s and its windows for the output (60 s) and the deletion (60 s).
  The runner counts it on the host's monotonic clock from the VM's allocation, ends setup and job before both windows, bounds the collection of the output, deletes the VM at once and confirms the deletion before it reports it; it has no value of its own.

(Numbered after its pull request, `adr/README.md`.)

## The order

The owner fixed a maximum of 90 minutes for every disposable test and CI VM: one job each, torn down at once, with the clock starting at allocation and never extended.
In the 24 hours to 2026-12-19 19:15 Zurich time all 213 test-run VMs of production were deleted after their run (end to deletion 1.35 s median, 9.9 s at most): the teardown is prompt already.
The gap was the bound: `test.run` accepted `timeout_seconds` up to 86400 and its clock, like the one of a CI check, started only once the job ran, after start, transfer and setup.

## Decision

1. **One hub policy.**
   The switch `run_vm_lifetime` of `src/agent_hub/features.json` is the policy; on, the device state names `run_vm_lifetime` (`agent_hub.sessions.run_lifetime`: `limit_seconds` 5400, `finalize_seconds` 60, `teardown_seconds` 60), off null.
   The hub decides every value; the runner applies them and keeps none of its own (rule E-76).
   They are constants: the device state reads no table for it (ADR-1191).
2. **Which VMs.**
   The scopes `run` (`agent_runner.workvm.testrun`) and `ci` (`agent_runner.ci.area`: checks and central builds), set by the runner's own executors.
   Ordinary work VMs, browser and login VMs are not touched; their one-core rule is ADR-1836's.
3. **The clock.**
   The host's monotonic clock, from the moment the VM is allocated (`WorkVms.allocated_at`: its row inserted with a slot, or a ready pool entry assigned).
   The wait in the device's queue before does not count; the start, the transfer and every setup step do.
   The value is read once per run before its VM is obtained; a retry is a new run with a new VM, a joined duplicate shares the run, and nothing moves a deadline once set.
4. **The phases** (`agent_runner.workvm.lifetime`):
   - setup and job until the deadline minus both windows: one task the host cancels then (`bounded`), whatever the guest answers; the job's own limit is the requested one (the default 3600 s and every shorter limit stay) or what is left, whichever is shorter; the end is `timed_out` with the reason `lifetime`;
   - finalization: the output tail and the memory timeline at most `finalize_seconds`, else the tail from the host's mirror; the complete output stays kept nowhere and the hub stores no full log;
   - teardown: deletion at once, confirmed from the VM's row; a deletion that did not go through is `cleanup: pending` in the result and `runner.alert run_vm_cleanup_pending` in the log, and the sweep of `deleting` rows repeats it.
5. **A value the runner cannot read** (no object of the three positive integers, or windows that leave the job no time) refuses the run (`workvm_unavailable`) or ends the check `error`, before any VM is used, and is logged (`decision_missing run_vm_lifetime`): never a bound of the device's own.
6. **One command per VM** stays: no second command, no attach, no follow-up job, no fallback to a work VM.

## Activation, compatibility and rollback

- Activation: once every device of the environment runs a runner of this release (the runner version does not rise, so a device with an older runner would ignore the field), one line of the switch for the environment in `src/agent_hub/features.json`, released like any change.
- Compatibility: CI checks keep their own `timeout_seconds` (16-ci-runners.md), cut to what is left of the VM's life while the bound applies.
  An older hub names no field, so a new runner keeps its behaviour of before; the result's `lifetime` and the reason `lifetime` appear only while the bound applies, and only for a guest with the contract change `ADR-1849` (`src/agent_guest/contract_changes/ADR-1849.json`, `guest_features.RUN_LIFETIME`): an older guest gets the result without `lifetime` and the reason null.
  The web app (`chat/testrun.ts`, `ci/checks.ts`) and the CLI (`agent_platform.testruns`) read the new values.
- Rollback: the switch off; the runs that started with a bound keep it, the next ones have none.

## Limits

- After a restart of the runner, runs still `running` end `error` (`restart`) and their VMs go as before; while the volume of the slot homes is away that reconciliation is held (HOT-25), and such a VM stays until the volume is back.
  Changed by [ADR-3021](3021-a-restart-never-throws-away-a-test-run.md): a run whose VM and job still run goes on, and the VM's life keeps counting over the restart.
- The bound needs the runner process: a device that is off stops its VMs with it.
- The one-core rule of the ordinary work VMs and the routing of tests to test VMs are ADR-1836 and ADR-1594 with their own switches (`work_vm_one_core`, `tests_in_run_vm`); this decision neither needs nor changes them.

## Addendum of 2026-12-24: a request asks for no more than its VM lives

The owner's order after the activation: a `timeout_seconds` above what the VM lives is a promise that is not kept.

1. **One maximum.**
   `timeout_seconds` of a `test.run`, of a check of `.agent/ci.json` and of a central build rule is at most 5280: the bound less both windows (`agent_hub.sessions.run_lifetime.TIMEOUT_MAX_SECONDS`).
   It holds whether the switch is on or off.
   The guest and runner (`agent_guest.run_timeout.MAX_SECONDS`, `agent_runner.ci.definition.TIMEOUT_MAX`), the merge gate's copy, the build rule format and the contracts hold the same literal, which tests keep equal to the hub's.
2. **Refused, never cut.**
   A larger `test.run` is `params_invalid` at the guest and again at the runner, with one sentence that names the limit (`agent_guest.run_timeout.SENTENCE`).
   A larger check makes `.agent/ci.json` invalid, and its status names the limit; the addendum of 2026-12-27 changes this for values up to 21600.
   A larger build rule is `build_rule_invalid` at the hub and the central executor, and the operator CLI names the limit before it signs.
3. **Stored records stay readable.**
   The stored parameters and events of a run keep 86400, the build orders of the device state 21600 and the sealed order of a placed run 86400, so records and requests from before this addendum still read; the bound cuts such a value as before.
   The CI area of a device takes a check order up to 21600 as well (`agent_runner.ci.area.ORDER_TIMEOUT_MAX`), so a check an older controller placed from a `.agent/ci.json` it read with the former bound still runs and is cut by the VM's life.
   A build rule stored with a larger value stays listed, and the executor refuses to build it until a new version is stored; production held two rules, both 3600 s, when this was decided.
4. **Older guests and runners.**
   An older guest's contract takes up to 86400 and forwards a larger value, which the runner refuses with the same sentence.
   An older runner takes it and cuts the job to the VM's life, as decided above.

## Addendum of 2026-12-27: a former limit on the base branch is still read

The controller reads `.agent/ci.json` on the base branch of a pull request, and a change of the file counts only after its merge.
A base branch that still asked for 5400 therefore failed the very release pull request that brings the corrected file, without a way out.

1. **Read, and named.**
   A `timeout_seconds` of `.agent/ci.json` from 5281 to 21600, the maximum before the addendum of 2026-12-24, is read as 5280, and the controller logs `ci.definition_deprecated` with the check and the value.
   A value above 21600 was never valid and makes the file invalid as before.
   The merge gates of the runner and of the hub read the file alike.
2. **The base branch alone.**
   The checks, their commands, cores and limits and the digest still come from the base branch; the file of the head is never read, so a pull request cannot loosen its own checks.
3. **Every later stricter rule.**
   A rule of `.agent/ci.json` that becomes stricter keeps reading what was valid before it, as this one and the former size names (ADR-1085 D10) do.

A `test.run` and a new build rule are refused as before: each is a request of its own, and nothing that corrects it waits for it.
