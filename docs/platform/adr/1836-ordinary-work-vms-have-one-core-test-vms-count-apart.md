# ADR-1836: Ordinary work VMs have exactly one core; the two kinds of test VM keep their sizes and count apart

Status: Proposed (2026-12-19); a short-term, reversible rule behind the switch `work_vm_one_core`; amends [ADR-390](390-work-vm-size-from-the-script.md) (a declaration sizes no ordinary work VM above the cap while the rule is on), [ADR-1594](1594-agent-tests-run-in-test-vms.md) (the development VM keeps one core) and the monitoring of [ADR-1291](1291-device-capacity-on-the-start-page.md).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-84](../KONZEPT.md#e-84), [E-89](../KONZEPT.md#e-89), [E-90](../KONZEPT.md#e-90)
- Deviates from DESIGN.md: no
- Summary: While the switch `work_vm_one_core` is on, every ordinary work VM has exactly one core: the hub names the cap in the device state (`work_max_cpus`) and the runner applies it on every path that starts, resumes or gives a job to such a VM.
  The test VM of one `test.run` and the VM of one CI check keep the sizes of the class table.
  Both kinds of test VM are named by the purpose their runner reports, recorded once in `hub.test_vm`, and shown and counted apart from the ordinary work VMs as "Test-VM · CI" and "Test-VM · Testlauf".

(Numbered after its pull request, `adr/README.md`.)

## The order

The owner asked for a short-term, reversible implementation: ordinary work VMs at exactly one vCPU, owned centrally by the hub, without a change of the VM catalogue, of a device's `WORKVM_MAX_CPUS`, of the Claude session hosts, the provider logins, the dedicated Macs or the billing.
Only platform-verified CI VMs and the isolated one-run test VMs of `test.run` keep their multi-core sizes, and both are labelled and counted separately.

## Decision

1. **One hub policy.**
   The switch `work_vm_one_core` of `src/agent_hub/features.json` is the policy.
   On, the device state names `work_max_cpus` 1 (`agent_hub.sessions.work_cap`); off, it names null and the class table applies as before.
   No expiry: it stays until a person switches it off.
   No device holds a policy of its own (E-76).
2. **What is ordinary.**
   The scopes `task` and `session` (main sessions, subagents, `workvm.request`, the implicit start of `workvm_exec` and `workvm_browse`) and `browser` (the platform browser).
   Exempt are only the scopes `run` (one `test.run`, `agent_runner.workvm.testrun`) and `ci` (one CI check, `agent_runner.ci.area`), which the runner's own executors set; `workvm.request` takes only `task` and `session`, so no caller, label, command, kind or declaration makes a VM exempt.
   Login VMs (`login`) are no work VMs of a session and keep their size.
3. **Where the runner applies it** (`agent_runner.workvm.manager.WorkVms`):
   - `size_for` refuses a larger `cpus` or resource declaration of an ordinary request with `vm_size_invalid` and a sentence that names what asked for it (the call's `cpus`, or the declaration's file and line) and what to do (`work_cap.refusal`); an omitted size or `cpus` 1 works as before.
   - `within_cap` refuses a larger ordinary start in `obtain` and again at every try of the capacity queue, so a start queued before the switch takes nothing when its turn comes; the warm pool serves only its own size and is never reached by a capped request.
   - `drained`: an ordinary VM larger than the cap (one from before the switch) is neither handed out by `workvm.request` (`limit_exceeded`) nor resumed or given a job by `workvm_exec` and `workvm_browse` (`unavailable`); its running jobs go on, and `workvm_output`, `workvm_kill`, `workvm_sync` and `workvm_status` stay so results and files are collected before `workvm.release`; nothing deletes it for the rule.
   - The platform browser starts with at most the cap (`cores_for`); a browser VM from before the switch is replaced like a lost one at its next action (it holds no files of the session).
   - An unreadable cap, and a runner without any device state yet, refuse every ordinary start and job (`decision_missing work_max_cpus`), never a silent default; test and CI VMs are not affected.
4. **No stale policy.**
   The cap is read from the device state at every check, so a switch reaches the next start, resume and job.
   A runner of version 5 does not know the field: the runner version rises to 6 (`RUNNER_VERSION`, `runner_version.MINIMUM`), and the hub gives no work to a device below it (E-89).
5. **What a session sees.**
   One line of the harness context, `Work VM size: ...`, while the cap holds (`agent_runner.workvm.session_request`, also on a resume); the rules and the descriptions of `workvm_exec` and `workvm_browse` name the rule and point to that line.
   The guest's static schemas keep the class table's sizes, since one golden serves every environment; the runner refuses a larger size before any side effect.
6. **The purpose of a work VM.**
   While the device state carries `report_vm_purpose`, the runner names the purpose of every work VM sample: `work`, `test_run` (scope `run`) or `ci` (scope `ci`), by the scope alone, never by a size or a name.
   A test or CI VM that ended since the previous sampling round gets one more sample of state `deleted`, so a run between two rounds is known as well.
   The hub records each test VM once in `hub.test_vm` by VM ID and session (migration `20261219183000_test_vm`), after the checks of the sample's device and session; repeated, replayed and late samples add nothing, and a later VM of another session that drew the same random ID is a row of its own.
   A work VM from before the purpose has no row and stays `work`: no history is guessed.
7. **Where it shows.**
   `GET /v1/platform/fleet` lists a test VM with the kind `ci` or `test_run` whatever its state and its actual vCPUs, counts it per device (`group_counts`, `active.tests`) and over the whole platform (`summary.test_vms`, `summary.active_test_vms`), and keeps it out of `active_vms`; `summary.vms` counts every VM once.
   `GET /v1/monitoring/runner-hours` splits the core-seconds into `session`, `workvm`, `ci` and `test_run`; each VM counts in exactly one kind (`monitoring.rollup._HOUR_KIND`).
   The web names them "Test-VM · CI" and "Test-VM · Testlauf" (English "Test VM · CI", "Test VM · test run").
   Prices, billing and the `vm_kind` of the meter do not change.

## Activation, compatibility and rollback

- Activation: the normal release (runners first, then the hub, `platform-release.md` section 1.2, as for every rise of the runner version), then the one line of the switch for the environment in `src/agent_hub/features.json`, released like any change; the hub of that environment enforces it on every device that meets the minimum.
  The switch ships off in DEV, STG, PRD and local.
- Compatibility: an older hub names neither field, so a new runner applies no cap and names no purpose; an older runner gets no work from a new hub (E-89); an older web client reads the new kinds and groups as unknown and the counts it knows.
- Rollback: the one line of the switch off; the device state names null at once and the class table applies again; nothing else is undone, and `hub.test_vm` keeps its rows (E-66).

## Limits

- A larger work VM from before the switch waits for its session to collect and release it, or for the idle rules of the runner; the rule never deletes it.
- A CI job outside the platform's fleet (GitHub-hosted) is no VM of the platform and is not counted; no external call is added for it.
