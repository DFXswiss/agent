# ADR-1836: Ordinary work VMs have exactly one core; the two kinds of test VM keep their sizes and count apart

Status: Proposed (2026-12-19); a short-term, reversible rule behind the switch `work_vm_one_core`; amends [ADR-390](390-work-vm-size-from-the-script.md), [ADR-1594](1594-agent-tests-run-in-test-vms.md) and the hourly capacity of [ADR-1291](1291-device-capacity-on-the-start-page.md).
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): the largest work VM of a device (`WORKVM_MAX_CPUS`) is the hub's `workvm.max_size`, sent in the device state's `decisions`.
Amended by [ADR-2944](2944-session-rules-are-a-core-with-a-reference-on-demand.md) (contract change `HARNESS-CORE`): a guest with it gets no context line `Work VM size: ...`; its rules point to the topic `work-vm`, which names the one core, and an older guest still gets the line.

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
This is an amendment of [E-84](../KONZEPT.md#e-84) point 3 ("Alle Arten gleich"), which [KONZEPT](../KONZEPT.md#e-84) and REVIEW.md record with the owner's words; it holds only while the switch is on.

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

- Reused:
  - the device state's section `provide` (`src/agent_hub/sessions/device_state.py:352`) and the pattern of `test_rule` (`src/agent_hub/sessions/test_rule.py:72`, `src/agent_runner/workvm/test_rule.py:69`) for the hub's value and its reader;
  - the switch file (`src/agent_hub/features.json`) and `features.FEATURES` (`src/agent_hub/features.py:215`);
  - `WorkVms.size_for` (`src/agent_runner/workvm/manager.py:1419`) and `WorkVms.obtain` (`manager.py:1595`), extended instead of a second sizing path;
  - the work VM samples (`src/agent_runner/metrics/workvm.py:155`, `src/agent_hub/outbox/handlers_metrics.py:151`);
  - `hub.ci_vm` (`src/agent_hub/db/migrations/20261215132200_runner_usage_hour.sql:35`) and the hourly kinds (`src/agent_hub/monitoring/rollup.py:604`);
  - the fleet groups and tiles (`src/agent_hub/platform/fleet.py:109`, `web/src/ui/screens/platform-fleet/PlatformFleetScreen.tsx:701`).
- Added:
  - `src/agent_hub/sessions/work_cap.py:36` (`work_max_cpus`, `work_cap_scopes`) and `src/agent_runner/workvm/work_cap.py:57` (the reader `of` and `Cap`, line 35);
  - the sentences `work_cap.refusal` (line 91), `drain` (line 101) and `MISSING` (line 49): the existing `vm_size.message` (`src/agent_runner/vm_size.py:174`) refuses a size the class table does not offer, while these refuse a size the hub's cap does not allow, drain a larger VM and name an unreadable cap, so they are texts of another job;
  - `src/agent_runner/workvm/session_request.py:20` (the context line);
  - `hub.test_vm` (`src/agent_hub/db/migrations/20261219183000_test_vm.sql`) beside `hub.ci_vm`, because `ci_vm` names only CI VMs from billing items and has no purpose column;
  - `fleet.KIND_SQL` (`src/agent_hub/platform/fleet.py:152`, the CI rule `CI_SQL` of develop first, then `hub.test_vm`) and the fleet tile "Test-VMs" (`PlatformFleetScreen.tsx:966`).

## Limits

- A larger work VM from before the switch waits for its session to collect and release it, or for the idle rules of the runner; the rule never deletes it.
- A CI job outside the platform's fleet (GitHub-hosted) is no VM of the platform and is not counted; no external call is added for it.

## Addendum 1 (task 01a297b9, #1887): every confirmed end is sampled

The one sample of state `deleted` of point 6 goes to every work VM whose deletion the runner confirmed (its row `deleted`), not only to test and CI VMs; an ordinary one names the purpose `work` and records nothing in `hub.test_vm`.
Without it an ordinary work VM that was deleted stayed in the platform overview with its last `running` sample until the 15-minute grace ended.
A login VM gets none (its session is a login request, no hub session), a VM whose deletion failed or whose runner went silent gets none and keeps the grace, and the first round of a process looks back that grace (`agent_runner.metrics.workvm.ENDED_FIRST`).
`work_cap.TEST_SCOPES` is gone with its last reader, so the lines of `src/agent_runner/workvm/work_cap.py` named above moved up by three.

## Addendum 2 (2026-12-22, #2054): the test VM of test.run is capped too

The owner's decision of 2026-12-22, in the owner's words: "das ist ein problem, es sollen nur 1 core arbeits vm erlaubt sein" ([KONZEPT E-97](../KONZEPT.md#e-97)).
While the switch `work_vm_one_core_all` is on, [ADR-2054](2054-every-work-vm-has-one-core-test-run-included.md) applies in place of points 2 and 5 of this decision.
The hub names the scope `run` among the capped scopes, also while `work_vm_one_core` is off, and its admission of work starts refuses a start of the kind `work` above one core with the reason `cap`.
The VM of one CI check and a login VM keep their sizes as this decision says.
While only `work_vm_one_core` is on, this decision applies unchanged.
The lines of `src/agent_hub/sessions/work_cap.py` and `src/agent_runner/workvm/work_cap.py` named above moved with that change; the names stay.

Corrected on 2026-12-24 (#2481): the inclusion of the test VM was a wrong reading of the owner's words, which are about work VMs only.
Points 2 and 5 of this decision hold again for the test VM of `test.run`, whatever the switches say: the hub names no scope `run`, and a test VM may have more cores ([ADR-2054](2054-every-work-vm-has-one-core-test-run-included.md), "Correction of 2026-12-24").
