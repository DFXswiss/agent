# ADR-390: The work VM size comes from the script itself

Status: Accepted (2026-12-01)
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): with the last steps of P7 the session's guest reads the declaration and hands the runner the declared size with its reason; the runner no longer reads the script or the command (§4a).
Until then this decision holds as written.
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-08, rule E-76): the limits and defaults of the size (`WORKVM_MAX_SIZE`, the size without a declaration) come from the hub; the reader of the declaration applies the rule the hub sends and has none of its own.
Amended by [ADR-1085](1085-vm-sizes-are-cpu-packages.md) (2026-12-14, rule E-84): a declaration names `cpus=N` (a size of the class table) and, if it names memory or disk, exactly the memory and disk of that size;
§3 chooses no named size, the VM has the declared or requested cores; §5 is replaced: without a declaration and without `cpus` a request is refused with `vm_size_invalid`, there is no `standard` default.
Amended 2026-12-15 (owner decision, [KONZEPT E-84](../KONZEPT.md#e-84) point 2, ADR-1085 addendum): without a declaration and without `cpus` a request gets 1 core, the default the hub names; only an invalid size is refused.
Amended by [ADR-1594](1594-agent-tests-run-in-test-vms.md) (2026-12-18, [KONZEPT E-90](../KONZEPT.md#e-90)): a test suite's declaration sizes its test run, never the work VM, since the test runs only in `test.run`; the harness rules ask a script to declare cores only when it needs more than one.
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): the largest work VM (`WORKVM_MAX_SIZE`, since ADR-1085 `WORKVM_MAX_CPUS`) is the hub's `workvm.max_size`, sent in the device state's `decisions`.

- [KONZEPT](../KONZEPT.md): [§3](../KONZEPT.md#k-3), [§5](../KONZEPT.md#k-5)
- Deviates from DESIGN.md: no
- Summary: A script declares in its own code the CPUs and memory (and optionally disk) it needs (`agent-resources: cpus=8 memory=16GiB`); the runner reads that declaration before it chooses or obtains the work VM (implicit start, `workvm.request` and `test.run` alike), replaces a VM of the scope that is too small, and records the declared need, the chosen size and the reason on every job;
  no declaration stays `standard`, visibly

Builds on ADR-059 (work VM on request) and ADR-080 (test runs).
Supersedes the sketch "F2 - free sizes for work VMs" of
ADR-364 (pull request #364) where they differ: the size is not a parameter an agent has to remember, it is part of
the code that needs it.

## The owner's words (2026-12-01, verbatim)

> Die Grösse muss im Code selbst enthalten sein.
> Bei einem Test-Script muss im Script selber drinstehen, wieviel RAM
> und CPU das Script benötigt, und agent nimmt automatisch das Richtige.

## Context

The implicit start of `workvm_exec` hard-coded `size="standard"` (4 CPUs / 8 GiB) in `WorkVms._start` and
`WorkVms._starting`; what the job needed was never looked at.
On one platform device 510 of 836 work VMs of a day were
implicit and all standard; a jest coverage run then ran at a load of 8.3 on 4 vCPUs with 73 % CPU wait.
And
`WorkVms.request` returned an existing VM of the scope whatever `size` was asked for, so a VM that was too small could
never be corrected.

## Decision

1. **Format.**
   One language-neutral line, `agent-resources: cpus=<n> memory=<n>MiB|GiB [disk=<n>GiB]`: as a comment in
   the first 20 lines of a script or configuration file, as the key `"agent-resources"` (script name -> text) of a
   `package.json`, and as a comment directly above a Makefile target (or in the Makefile's own header).
   Parsing is
   strict: an invalid declaration is an error naming file and line, never ignored (13-work-vm.md §2.1).
2. **Resolution.**
   The runner splits the job's command like the shell, follows `cd` and sub-shells, skips prefixes and
   resolves the script each command runs as far as it can deterministically: interpreters and paths, `bash -c`,
   `npm`/`yarn`/`pnpm` scripts (entry, else the script's own command), `make` targets, the pytest configuration file.
   Several declarations need the largest value of each.
   Files are read from the session's workspace through the
   guest's existing export of listed paths; `test.run` reads its own export.
3. **Choice.**
   The smallest of today's sizes (`standard`, `large`, `xlarge`) that gives every declared value, at least
   the requested `size`.
   A declaration the device can never give fails loud with the largest size it has.
4. **Implicit start and `workvm.request` both use it.**
   `workvm.request` takes the optional `command` and `cwd` the VM
   is for.
   A running or stopped VM of the scope that is smaller is replaced (deleted with the new reason `resized`,
   then a VM of the needed size is obtained in the same scope; the first job on the new VM gets a full mirror of the
   workspace, also with `sync: none`, so the sync guarantee holds).
   While a call or a job is in progress in it, it is
   kept and the request fails with the sentence of the declaration: a VM never shrinks and a running job is never
   ended.
   What is left in the VM besides jobs - background processes, services, containers, files only in the VM -
   ends with it: the owner asked that the size be chosen automatically from the script, and a VM cannot grow in
   place; the tool description tells agents to run the declaring script before such work.
   A smaller implicit start in flight is cancelled
   and started again larger.
   One VM per scope stays the rule (a second VM of the scope would break the mirror and the
   tool routing of ADR-059).
5. **No silent default.**
   Without a declaration the job runs on `standard` (or the VM it already has), recorded and
   shown as "No resource declaration - standard 4 CPU / 8 GiB."
6. **Record.**
   Every exec job and every test run carries `resources` `{declared, size, reason, message}` (reason
   `declared`, `not_declared`, `enlarged`) in its tool or operation result, its `workvm.run` / `test.run` event (the
   job view of the web) and the runner log.
7. **Agents.**
   The harness rules tell session agents to put a declaration into every script they write that runs in a
   work VM or a test run.

## Contracts

Additive (contracts/changes/ADR-390.md): `ops/objects.json` `workvm_need`, `workvm_resources`, `resources` in the
results of `workvm.request` and `test.run`, `command` and `cwd` in the params of `workvm.request`;
`mcp/objects.json` `resources` in `output_workvm_exec` and `output_workvm_starting`; `events/objects.json`
`resources` in `body_workvm_run` and `body_test_run`, reason `resized` of `body_workvm_state`.
The guest contracts
change, so the guest version rises to 0.25.0; the runner leaves `resources` out for an older guest
(`guest_features.RESOURCES`).

## Relation to other open work

- ADR-364 / #364 (HOT-50): admission by real memory.
  This change keeps `SIZES` as the table it chooses from; when F2's
  free sizes land, `resources.choose` returns exact `cpus`/`memory_mib`/`disk_gib` instead of the smallest shorthand,
  and the declaration format stays.
- #374 (HOT-45): test runs that stay answerable.
  Both change `workvm/testrun.py`; this change only adds the size
  choice before `obtain` and the `resources` field of the result and the event.

## Alternatives considered

- **A `size` parameter on every call.**
  The agent has to remember it and it is not where the need is known; the
  owner rejected it.
- **Measuring the job and resizing afterwards.**
  A job that already ran too slowly is not helped; Lima changes CPUs
  and memory only of a stopped instance.
- **A second VM of the scope instead of replacing.**
  Breaks the one-mirror-per-scope rule of ADR-059.

## Deviation from DESIGN.md

None.

## Amendment of 2026-12-19 (ADR-1836)

While the switch `work_vm_one_core` is on, a declaration sizes no ordinary work VM above the hub's cap (`work_max_cpus`, 1 core): `workvm_exec` and `workvm_browse` refuse it with `params_invalid`, `workvm.request` with `vm_size_invalid`, each naming the declaration's file and line.
A declaration still sizes the test VM of `test.run`, which the cap leaves out ([ADR-1836](1836-ordinary-work-vms-have-one-core-test-vms-count-apart.md)).

## Amendment of 2026-12-22 (ADR-2054)

While the switch `work_vm_one_core_all` is on, a declaration sizes no work VM above one core; it still sizes the test VM of `test.run`, which was counted in by a wrong reading of the owner's words, corrected on 2026-12-24 ([KONZEPT E-97](../KONZEPT.md#e-97), [ADR-2054](2054-every-work-vm-has-one-core-test-run-included.md)).
A declaration of `cpus=1`, or none, is the only one that starts a work VM then.
