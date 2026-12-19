# ADR-1836: Ordinary work VMs have exactly one core; the two kinds of test VM keep their sizes and count apart

Status: Proposed (2026-12-19); a short-term, reversible rule behind the switch `work_vm_one_core`; amends [ADR-390](390-work-vm-size-from-the-script.md), [ADR-1594](1594-agent-tests-run-in-test-vms.md) and the hourly capacity of [ADR-1291](1291-device-capacity-on-the-start-page.md).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-84](../KONZEPT.md#e-84) (point 3, owner amendment of 2026-12-19), [E-89](../KONZEPT.md#e-89), [E-90](../KONZEPT.md#e-90)
- Deviates from DESIGN.md: no
- Summary: While the switch `work_vm_one_core` is on, every ordinary work VM has exactly one core: the hub names the cap and the scopes it holds for in the device state (`work_max_cpus`, `work_cap_scopes`), and the runner applies it on every path that starts, resumes or gives a job to such a VM.
  The test VM of one `test.run` and the VM of one CI check keep the sizes of the class table.
  Both kinds of test VM are named by the purpose their runner reports, recorded once in `hub.test_vm`, and shown and counted apart from the ordinary work VMs as "Test-VM · CI" and "Test-VM · Testlauf".

(Numbered after its pull request, `adr/README.md`.)

## The order

The owner's order of 2026-12-19, in its words: "Temporarily restrict ordinary work VMs to exactly 1 vCPU and identify dedicated test and GitHub CI VMs separately in statistics."
It asks for a short-term, reversible implementation owned centrally by the hub, without a change of the VM catalogue, of a device's `WORKVM_MAX_CPUS`, of the Claude session hosts, the provider logins, the dedicated Macs or the billing.
"Only platform-verified GitHub CI run VMs and explicit, isolated, one-run-only test VMs (test.run) keep normal multi-core sizing subject to existing limits."
This is an amendment of [E-84](../KONZEPT.md#e-84) point 3 ("Alle Arten gleich"), which KONZEPT and REVIEW.md record with the owner's words; it holds only while the switch is on.

## Decision

1. **One hub policy.**
   The switch `work_vm_one_core` of `src/agent_hub/features.json` is the policy.
   On, the device state names `work_max_cpus` 1 and `work_cap_scopes` (`agent_hub.sessions.work_cap`); off, it names null for both and the class table applies as before.
   No expiry: it stays until a person switches it off.
   No device holds a policy of its own (E-76): the runner caps exactly the scopes the hub names.
2. **What is capped.**
   The hub names the scopes `task` and `session` (main sessions, subagents, `workvm.request`, the implicit start of `workvm_exec` and `workvm_browse`) and `browser` (the platform browser).
   It leaves out `run` (one `test.run`, `agent_runner.workvm.testrun`), `ci` (one CI check, `agent_runner.ci.area`) and `login`; the runner's own executors set these scopes, and `workvm.request` takes only `task` and `session`, so no caller, label, command, kind or declaration moves a VM out of the cap.
3. **Where the runner applies it** (`agent_runner.workvm.manager.WorkVms`):
   - `size_for` refuses a larger `cpus` or resource declaration of a capped request, naming each source and its cores (`work_cap.refusal`): `params_invalid` of `workvm_exec` and `workvm_browse`, `vm_size_invalid` of `workvm.request`; an omitted size or `cpus` 1 works as before.
   - `within_cap` refuses a larger capped start in `obtain` and again at every try of the capacity queue, so a start queued before the switch takes nothing when its turn comes; the warm pool serves only its own size and is never reached by a capped request.
   - `drained`: a capped VM larger than the cap (one from before the switch) is neither handed out by `workvm.request` (`limit_exceeded`, before any side effect) nor resumed or given a job by `workvm_exec` and `workvm_browse` (`unavailable`).
     Its running jobs go on, and `workvm_output`, `workvm_kill`, `workvm_sync` and `workvm_status` stay, so results and files are collected before `workvm.release`; nothing deletes it for the rule.
   - The platform browser starts with at most the cap (`cores_for`); a browser VM from before the switch is replaced at its next action with the reason `resized` (it holds no files of the session).
   - An unreadable cap, a cap without its scopes and a runner without any device state yet refuse every start and job but a login VM's (`decision_missing work_max_cpus`), never a silent default.
4. **No stale policy.**
   The cap is read from the device state at every check, so a switch reaches the next start, resume and job.
   A runner of version 5 does not know the fields: the runner version rises to 6 (`RUNNER_VERSION`, `runner_version.MINIMUM`), and the hub gives no work to a device below it (E-89).
5. **What a session sees.**
   One line of the harness context, `Work VM size: ...`, while the cap holds (`agent_runner.workvm.session_request`, also on a resume); the rules and the descriptions of `workvm_exec` and `workvm_browse` name the rule and point to that line.
   The guest's static schemas keep the class table's sizes, since one golden serves every environment; the runner refuses a larger size before any side effect.
6. **The purpose of a work VM.**
   While the device state carries `report_vm_purpose`, the runner names the purpose of every work VM sample: `work`, `test_run` (scope `run`) or `ci` (scope `ci`), by the scope alone, never by a size or a name.
   A test or CI VM that ended since the previous sampling round gets one more sample of state `deleted`, so a run between two rounds is known as well; a round that finds very many goes on from the last one it reported.
   The hub records each test VM once in `hub.test_vm` by VM ID and session (migration `20261219183000_test_vm`), after the checks of the sample's device and session; repeated, replayed and late samples add nothing, and a later VM of another session that drew the same random ID is a row of its own.
   A work VM from before the purpose has no row and stays `work`: no history is guessed.
7. **Where it shows.**
   `GET /v1/platform/fleet` lists a test VM with the kind `ci` (named by `hub.ci_vm` or `hub.test_vm`) or `test_run` whatever its state and its actual vCPUs, counts it per device (`group_counts`, `active.tests`) and over the whole platform (`summary.test_vms`, `summary.active_test_vms`), and keeps it out of `active_vms`; `summary.vms` counts every VM once.
   `GET /v1/monitoring/runner-hours` splits the core-seconds into `session`, `workvm`, `ci` and `test_run` by the same rule; each VM counts in exactly one kind (`monitoring.rollup._HOUR_KIND`).
   The web names them "Test-VM · CI" and "Test-VM · Testlauf" (English "Test VM · CI", "Test VM · test run").
   Prices, billing and the `vm_kind` of the meter do not change.

## Activation, compatibility and rollback

- Activation: the normal release (runners first, then the hub, `platform-release.md` section 1.2, as for every rise of the runner version), then the one line of the switch for the environment in `src/agent_hub/features.json`, released like any change; the hub of that environment enforces it on every device that meets the minimum.
- Compatibility: an older hub names none of the fields, so a new runner applies no cap and names no purpose; an older runner gets no work from a new hub (E-89); an older web client reads the new kinds and groups as unknown and the counts it knows.
- Rollback: the one line of the switch off; the device state names null at once and the class table applies again; nothing else is undone, and `hub.test_vm` keeps its rows (E-66).

## Reused and added

- Reused: the device state's sections (`agent_hub.sessions.device_state`), the feature switches (`agent_hub.features`), `size_for` and `obtain` of `WorkVms`, the work VM metric samples (`agent_runner.metrics.workvm`, `agent_hub.outbox.handlers_metrics`), `hub.ci_vm` and the hourly kinds of `agent_hub.monitoring.rollup`, the fleet groups of `agent_hub.platform.fleet`.
- Added: `agent_hub.sessions.work_cap`, `agent_runner.workvm.work_cap` (the reader and the sentences `refusal`, `drain`, `MISSING`), `agent_runner.workvm.session_request`, `hub.test_vm`, the fleet tile "Test-VMs".

## Limits

- A larger work VM from before the switch waits for its session to collect and release it, or for the idle rules of the runner; the rule never deletes it.
- A CI job outside the platform's fleet (GitHub-hosted) is no VM of the platform and is not counted; no external call is added for it.
