# ADR-691: A page per pull request head shows every check of the platform's own CI

Status: Proposed (2026-12-06)
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): a runner device of the platform loses the workgroup key with P7, so who writes the `ci.check` events and reads the pull-request links for the CI area from then on is part of open decision D-538-3 (recommendation: the central executor); until then the CI area on the runner does it as decided here.

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: Every check of `.agent/ci.json` that the platform's own CI runs is reported on agent.dfx.swiss as the encrypted event `ci.check` (new kind, right `device_ci_run`), written by the CI area of the device that runs it;
  the task's tab "CI" shows the heads of its pull requests with each check's state, start, duration and log, and `<task_url>?tab=ci&run=<run>` is the stable address of one head, meant as the target of the aggregated commit status `agent/ci`.
  The hub binds a run to the device and task of its first event; the log of a check is stored under the job ID of its command, which the log format accepts.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner's goal: on GitHub only one status per pull request head, all detail on the platform.
A separate change adds
the aggregated status `agent/ci` next to the statuses per check (`statuses` = `checks` | `both` | `aggregate`).
Its
target needs a place on the platform that shows the detail.
There was none: a check appeared only as audit rows
`ci.job`, whose target another open change makes opaque (no pull request number, commit or check name may reach the
hub, `04-crypto.md` §7), and the check's log was not linked anywhere.
Worse, it was never kept: the CI area stored it
under the check ID (`ck-<12 hex>`), which the log manifest refuses (`04-crypto.md` §4.12 allows `tr-` and `j-`), so
every capture failed (`runner.ci capture_failed`).

## Decision

1. **New event kind `ci.check`** (workgroup scope, author device, `contracts/events/ci.check.json`): one state of one
   check - repository, pull request number, commit, check name, state (`held` waiting for Review 1, `queued`,
   `running`, `passed`, `failed`, `timed_out`, `cancelled`, `error`, `superseded`), a closed reason, the check and job
   IDs, the times, duration, exit code, the test counts and the reference of its log.
   Header: the head's task and the
   session that bears the check; `ref` = the run, one head as the CI controller follows it (`Head.run`, a UUIDv7 drawn
   anew for every head the controller accepts).
   Never the command, its environment or a line of output.
   Clarified 2026-12-16 (owner decision, [ADR-080](080-test-runs-as-operations.md) clarification): the final event of a check that ended `failed`, `timed_out` or `error` also carries `tail`, the last 8 KiB of its output with secrets masked by the runner; never the command or its environment.
   Like every
   event it is sealed with the workgroup key and signed by the device; the hub sees its header only, as for every
   event (`04-crypto.md` §7 is unchanged: the pull request number, commit and check name stay inside the ciphertext).
2. **Who writes**: the CI area of the device that runs the check, on the controller's report (op `report`).
   The
   controller names the head, the check, its state and when the head was queued; the area adds what it knows itself
   from its record of the check (start, end, duration, exit code, counts, log) and refuses a record of another task
   or check.
   The controller reports each change once, and a running check once more when its VM is ready (so the page
   shows its start); a final report waits while the area still keeps the check's log (answer `not_ready`), so the page
   always gets the log of an ended check, and the last reports of a head that ended are asked again for up to 15
   minutes; any other refused report is not repeated, a runner that is away is asked again, an older runner
   (`unknown_op`) gets none until the controller restarts.
   Nothing of it changes a check or a status.
   A restarted
   controller follows a head again under a new run and cannot end the old one (it keeps no state); the page lists the
   newest run of a head by the same device only and shows an older one, reached by its address, as replaced, with a
   link to the newest.
   A run of another device never replaces one: the hub cannot see which device a controller gave a
   head to, so a second device's run of the same head is shown next to the first, never in its place.
3. **Least privilege at the hub** (right `device_ci_run`, `agent_hub.events.store.ci_run_binding`): the author is a
   device assigned to the workgroup (E5, as readers check it); the header's session belongs to the header's task and
   workgroup and runs on the author device or registered a pull-request link - exactly the binding the hub already
   applies to the log of a CI check at its upload (CI-02); and no stored `ci.check` names the run with another author
   or another task.
   The first event of a run binds it: a device never writes into a run of another device, and a run
   never moves to another task.
   The binding is checked again under a lock of the run, which is taken before the scope heads,
   so two first events of one run that arrive at once (also in two workgroups) bind it once.
   Run IDs are random, and
   the controller reports a head's checks before it posts its statuses, so normally the run's first event is on its
   way before a status can name the run's page.
   That is not guaranteed: a runner that is away or refuses the report
   does not hold the statuses back, and a device of the same workgroup that wrote the run's first event before the
   device that runs it would bind the run to itself (the real device's reports would then be refused and the page of
   that run would show the other device's events).
   Such a device can disturb that workgroup with every other device
   kind as well.
   The hub
   cannot check which pull request a run belongs to - it never sees one (§7) - so the binding is to the device that
   runs the check and to the task its pull request belongs to, the same trust the hub gives the check's log and its
   billing.
   A person never writes the kind.
   Amended on 2026-12-29: a session the hub moved off its device (`device_failed`, `runner_not_updated`) still counts as running there for this kind (`LATE_KINDS`).
   The session only bears the checks, it does not write them: a repository's fixed session stood still from 2026-12-15 on, and the hub refused every check of its release pull requests (`author_not_writer`) while the commit statuses went on linking to the empty page.
   Amended on 2026-12-30 (#4534): a run the hub orders itself (`hub.ci_head`, ADR-1316 P11b) has its checks on several devices.
   Each device the hub placed one of its checks on writes into it, for the session and task the hub's row names, and no other device does.
   Reused: E7's `session_device` for "runs on the author device".
   Not reused:
   `agent_hub.contexts.store.own_session`, whose job is to resolve the session of a device's own HTTP route under that
   device's `DeviceView` (route answers `not_found`/`forbidden`, the main-session rule of a checkpoint) without binding
   a task; the event store has no device view and must bind the header's task and workgroup.
4. **Who reads**: the readers of the workgroup's events and of the task's logs (`wg:read`, `task:read`) - the people
   who read the task today; nothing is wider.
   Devices do not pull the kind (`GET /v1/device/pull`): none needs it,
   and an older device knows no such kind.
5. **The log** of a check is stored under the job ID of its command (`ref` `j-<12 hex>`, like a work VM job's log), so
   it is kept and every deployed hub and reader accepts it; the event names that `job_id`.
   It is shown only after the
   check ended: the platform has no channel that streams a job's output to a browser, and this change adds none.
6. **The page**: the task's tab "CI" (`06-web.md` §5.6a) and one head alone at `<task_url>?tab=ci&run=<run>`
   (`CiConfig.page`, `Controller.page_of`).
   Everything shown comes from verified events checked against the contract
   and is rendered as text; the log viewer shows the output as text in pages of at most 256 KiB.
   A pull request from a
   fork gets nothing its author could not see: the page shows no secret (a CI VM holds none) and is readable only by
   the task's readers, and nothing of the output becomes markup or a link.
7. **The aggregated status** links to the head's page.
   While the change that adds it is not merged, this change
   provides the address (`Controller.page_of(head)`); the follow-up is one line in `Controller._post`: the target URL
   of the context `agent/ci` is `self.page_of(head)` instead of the task's link.

## Compatibility

- A hub of this version takes `ci.check`; an older hub refuses it (`kind_not_allowed`): deploy the hub before the
  runners, as for every contract change.
  A refused report is logged by the runner's outbox and changes nothing else.
- An older runner answers `report` with `unknown_op`; the controller stops reporting until it restarts.
- A newer hub without any `ci.check` for a task shows an empty tab; nothing else reads the kind.
- Readers of an older version never get the kind from the hub's device pull; the web is served with its hub.
- The log manifest format is unchanged; only the CI area's choice of its `ref` changed.

## Alternatives

- More data in the audit rows `ci.job`: contradicts the opaque audit target of the open change that hides the pull
  request number, commit and check name from the hub.
- A wider read right (for example everybody in the organization): not needed and not taken.
- A run registry at the hub written by an own outbox item: the same trust (the device asserts it) with one more item
  kind and table; the first event's binding needs neither.
- A live log over a new channel: left out (decision 5).
