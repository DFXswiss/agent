# ADR-1433: Merging is the hub's work - merge orders of a person, sessions never merge

Status: Accepted (2026-12-16, rule of the owner).
Extends [ADR-695](695-auto-merge-per-task-and-pull-request.md) (auto-merge per task and pull request) and [ADR-1276](1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md) (auto-merge only for changes that alter nothing in production); it weakens no condition of [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md).
Follows [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (rule E-88: coordination runs on the hub only).
Amended by [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) (2026-12-17, the owner's decision): an admin's hosted orchestrator sets and ends a merge order for its admin; every other session still never does.
Superseded in part by [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md) (2026-12-21, the owner's decision): "sessions never merge" and the refusal of every session's `github.merge` (check H3d) are withdrawn; a session's `github.merge` is the hub's merge request of its task owner, and the hub's executor alone merges.
The merge orders, and that only a person sets them, stay as decided here.
Amended on 2026-12-28 by [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md): a pull request "merged by a person" (section 3) may be merged on the platform as well, through the person's own GitHub account and past an open condition they name.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): a merge order names person, repository and base and belongs to the repository, no longer to a workgroup; it has effect only while the person may write to the repository; every open order is kept, and admins see before the cutover each whose effect gets wider.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): a merge order is no longer kept for a person; an agent with full access sets and ends one with its person's rights, which the hub already admits.
No code has to change for it.
Amended by [ADR-4767](4767-rules-documents-change-alone-and-with-an-admins-release.md) (2026-12-31): no merge order covers a change of rules documents, which waits for the release of exactly that pull request.

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no (ADR-695 recorded the deviation of automatic merges)
- Summary: A person sets a merge order centrally on the hub: merge every pull request of a person in a repository into `develop`, opened until an optional end.
  The hub merges every covered pull request once the mechanical conditions of auto-merge hold, without a class, because the hub never judges the kind of a change.
  No session merges any more: the hub refuses every `github.merge` of a session.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-16, verbatim:

> das ist eigentlich etwas das zentral auf dem agent hub gesetzt und vom agent hub durchgeführt werden sollte, der claude session selbst sollte es nicht zustehen zu mergen, eigentlich ist das agent hub arbeit

> der hub hat keine inteligenz, der kann nicht die art von einem pr erkennen

Earlier the same evening the owner had ordered:

> ich will dass alle meine pr die jetzt im agent repo offen sind automatisch gemerged werden, das ist eine session spezifische regel nur für das agent repo

> alle pr sollen selbst mergen im agent repo die von mir sind, alle pr hier!

The orchestrator could only pass that on to each task's session as an instruction to merge itself (`github.merge`).
The owner then said that this is wrong: the setting belongs on the hub, and the hub merges.

What existed before this decision:

- ADR-695 and ADR-1276: the hub decides auto-merge of every link a person did not set `off`, but merges only a head in a class (`tests`, with the Markdown records of tests).
  A bug fix or a feature waited `not_eligible`, whatever was switched on.
- A session could merge with `github.merge` (profile `merge`, or any session without a profile), refused only for a release.

## Decision

### 1. A merge order is a central setting of a person

- A merge order of a workgroup names a person, a repository (`owner/name`), a base and an optional end (`until`): the hub merges every pull request of the tasks of that person in that repository into that base that was opened before the end (`hub.auto_merge_order`, `agent_hub.automerge.orders`).
- The base is `develop` by default and never `staging` or `main` (`request_invalid` `/base`); a base the repository does not list in `auto_merge.bases` still waits `base_not_allowed`.
- Only an admin of the organization sets and ends an order: `POST /v1/workgroups/{wg}/merge-orders`, `POST /v1/workgroups/{wg}/merge-orders/{order}/end`, and the agent tool `agent-platform wg merge-orders --wg <wg> [--person <user> --repo <owner/name> | --end <order>]`.
- A session never sets or ends one: an agent whose pairing belongs to a session is refused `403 mode_needs_instruction`; the admin's hosted orchestrator acts for its admin (ADR-1528).
- Every order is visible (`GET /v1/workgroups/{wg}/merge-orders`, the link's `auto_merge.merge_order`) and audited (`workgroup.merge_order`, `workgroup.merge_order_end`); an order is ended, never deleted (rule E-66).

### 2. The hub merges every covered pull request on mechanical conditions only

- A link is covered when an open order of its workgroup names the owner of the link's task, the repository and base of the link's pull request as the hub's reader keeps it (ADR-1137), and an end after the pull request's creation.
- A covered link needs no class: the order lifts exactly the condition `not_eligible` (`agent_hub.automerge.conditions.Conditions.merge_order`).
- Every other condition of ADR-695 §3 and of the owner decision of 2026-12-14 holds as for every link: Review 1 and Review 2 of exactly the head without a defect, every check green, no conflict, no draft, no fork, no release, no protected path, a merge method GitHub allows, signed commits as the merge criteria check them right before the merge call (ADR-1316 D-7).
- A person's `off` on the link always wins, and the workgroup switch stays the emergency stop.
- The hub judges no kind of change for an order.
  Where a class is still needed (auto-merge without an order), it is declared by the authoring session and confirmed by both reviews at the head, and the hub only reads those facts (task of pull request #1430).
- The hub records each decision of a covered link on the task (`pr.auto_merge`, with `merge_order` in place of the class) and tells the task's session after it merged, as it tells every merge.

### 3. Sessions never merge

- The hub refuses every `github.merge` of a session that passed the release checks with `denied` `rights_denied` (check H3d of `agent_hub.operations.register`, `agent_hub.operations.releases.session_refusal`), whatever its profile: also the built-in `merge` profile and the orchestrator session.
- The class `merge` of the profiles stays for the deploys (`cloudflare.pages_*`); the type `github.merge` stays known, so an older runner reads a refusal it knows.
- A pull request that no order covers and that is in no class is merged by a person.

### 4. Who carries the merge out

- The hub decides every merge and orders it with the organization's merge account (ADR-695 D4); the merge itself still runs where ADR-1316 P6 says: on the watching device until the hub holds a write credential of its own.
- That credential is decision D-1 of ADR-1316, which the owner took on 2026-12-18 for the merge and settled on 2026-12-19: the one App of DFX Agent through the hub's shared credential provider (ADR-1660 section 7), no separate merge App.
- Status of 2026-12-21 (WP-29a, RG-04, [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)): no device carries out the merge any more; the hub's merge executor merges covered pull requests, and while it cannot take a link, the link waits `executor_unavailable`, `out_of_scope` or `constraints_unjudged`.

## Consequences

- The owner's order of 2026-12-16 becomes one central record instead of an instruction to every session.
- A finished bug fix or feature of a covered person merges without a person's click, under the same review and check conditions as a test-only change.
- Sessions lose `github.merge`; a running session that requests it gets `rights_denied`.
- Until the hub's merge executor runs with that App (ADR-1660 section 7), the merge still depends on the watching device of the task carrying out the hub's order.
- Status of 2026-12-21 (WP-29a, RG-04, [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)): no device carries out the merge any more; the hub's merge executor merges covered pull requests, and while it cannot take a link, the link waits `executor_unavailable`, `out_of_scope` or `constraints_unjudged`.
