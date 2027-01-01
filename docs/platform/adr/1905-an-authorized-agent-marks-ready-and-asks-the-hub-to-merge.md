# ADR-1905: An authorized agent marks a finished pull request ready and asks the hub to merge it

Status: Accepted (2026-12-21, the owner's decision of the same day).
Supersedes the session refusal of [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) ("sessions never merge") and point 1 of [ADR-1298](1298-no-ready-before-review-1-and-review-2.md) (`guard_owns_ready`).
It also supersedes the refusal of sessions in [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 2 and [ADR-1822](1822-an-authorized-agent-tells-the-hub-to-merge-now.md) section 2.
Changed by [ADR-1939](1939-the-hub-decides-and-writes-ready.md) (2026-12-21, WP-29b of ADR-1932): the Ready rule of section 1 is the hub's (`agent_hub.operations.readying`), and the hub's own writer marks the draft ready; the rule itself, the draft hold and the accounts that hold nothing stay as this ADR decides them.
It weakens no condition of ADR-1660 sections 4 and 5, [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md), [ADR-1276](1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md), [ADR-1298](1298-no-ready-before-review-1-and-review-2.md) points 2 to 6 or [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md).
Amended on 2026-12-28 by [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md): a person marks ready and merges in the browser through their own GitHub account, also past an open condition they name; for every agent this ADR stands unchanged.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): the auto-merge switch, the opt-out and the merge constraints belong to the repository or the pull request, and beside the grant the hub's write decision for the repository is needed (amendment at the end).
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): the amendment of 2026-12-22 is superseded where it keeps a grant into a release base, the freeze and the release route for the person; an agent with full access sets them on its person's word.
Until the pull request that opens it lands, the code still behaves as described here, which is a known defect listed there (section 4, B1 and B7).
Where Review 2 follows the merge, by the organization's setting or by an admin's release of the pull request or its task ([ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md), amendments of 2026-12-26 and 2026-12-30), Review 1 alone decides Ready in section 1.
Amended by [ADR-4767](4767-rules-documents-change-alone-and-with-an-admins-release.md) (2026-12-31): a session's `github.merge` of a change of rules documents waits for the release of an admin of the repository, which no session gives but the main one of the admin's hosted orchestrator.

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60), [E-88](../KONZEPT.md#e-88), [E-91](../KONZEPT.md#e-91), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: Who asks is no condition of Ready or of a merge: an authorized agent - a platform session, a locally connected agent or the hosted orchestrator, each for its person - takes a finished draft out of draft and asks the hub to merge it, and the hub's one executor merges it at exactly the pinned head once every condition holds.

(Numbered after its pull request, `adr/README.md`.)

## Context

DFXswiss/agent#1893 stayed a draft with two clean reviews of its head, signed commits and green light checks.
Two rules held it there:

- CONTRIBUTING.md "Ready for review" point 7 and ADR-1298 point 1: where the trusted `.github/pr-guard.json` sets `lifecycle.auto_ready`, the platform never marks ready and "a person does"; this repository runs no guard workflow since ADR-871 phase 3, so only a person's click remained.
- ADR-1433 and check H3d of the registration: the hub refused every `github.merge` of a session with `rights_denied`, whatever its profile; ADR-1660 and ADR-1822 refused a session's merge request (`mode_needs_instruction`).

The owner's decision of 2026-12-21 removes both completely: no person has to take a finished draft out of draft, and an agent is no longer categorically forbidden to initiate the merge.

## Decision

### 1. Ready

- The Ready rule (the hub's since ADR-1939, `agent_hub.operations.readying`; before it `agent_runner.github.ready_rule`) asks only for the reviews of exactly the head (ADR-1298 point 2): a valid Review 1 and a Review 2 without defects, of the base's model where the policy names one.
- `guard_owns_ready` and `guard_unreadable` are withdrawn; `lifecycle.auto_ready` stays a valid setting that lets a repository's own guard mark ready as well, and refuses nobody.
- An authorized session marks a finished draft ready with `github.update_pull_request` and `draft` false; a new pull request is still always a draft, and a draft without both reviews of its head stays one.
  Changed on 2026-12-30: which reviews Ready needs is in `docs/a38.md`, "Which reviews Ready and a merge need", alone.
- A person's draft hold holds before anything is sent: the Ready rule reads the issue timeline first (since ADR-1939 the hub's kept fact `ready_hold`, the runner naming the account the operation acts as)
  and refuses `draft_hold` while a person's `convert_to_draft` is newer than the newest Ready of a person (`draft_hold_unavailable` when the timeline does not read; since ADR-1939 the hub answers `facts_unavailable` for it).
  The platform's own draft events hold nothing: those of a bot or app and those of the user account the operation acts as, so a session that set its own pull request back to draft can take it out again.
  Only a person's Ready ends such a hold for the platform; the merge assessment refuses a held head as before.

### 2. The merge: one route into the one executor

- A person's merge request (ADR-1660 section 2) is sent by the person, the agent tool, a locally connected agent or the hosted orchestrator (ADR-1528) with `pr merge`; these routes stay refused to an agent acting as a session (`mode_needs_instruction`, also their cancel), so a session gains no release, no other task's pull request and no cancel of another request.
- A platform session asks with its operation `github.merge`, for its own task's pull request only.
  Its registration names the pull request, the head and the pull request's link tag (`merge_target`, `limits.api` 8); the hub asks its own merge request of the task owner - the person the session acts for ([KONZEPT E-72](../KONZEPT.md#e-72)) - under that person's merge grant, keyed by the operation's ID (`agent_hub.merging.requests.for_task`, check H3d), and answers it (`merge_request`).
  The task's own pull request is one the task names in its title or works on in a working role (created, adopted, pushed, rebased, resolved its conflicts, or asked by a person), the rule of the responsible task; a read or a comment alone never makes it the task's own.
  It refuses another task's pull request (`not_found`), a release base (`release_pull`), a link the person set `off` (`opt_out`) and a workgroup whose auto-merge switch is off (`switch_off`).
  The opt-out is read from the hub's own links of the pull request for the session's task under every key epoch they were tagged with, since a key rotation never re-tags a link; the link tag the registration names counts as well.
- The answer is pinned with the operation (`hub.merge_operation`): a repetition of the registration answers it and never asks again, also after a grant arrived meanwhile, and a repetition with another target is `409 id_conflict`.
- The device's executor returns that answer (`result_github_merge_requested`) and calls no GitHub (`agent_runner.github.merge_answer`): the device merge writer of `github.merge` is retired, and there is no second writer.
- A local agent or the orchestrator takes a draft out of draft through its task: `pr merge` of a draft names the step (`remediation`), and `pr ready <pull>` hands it to the pull request's task as a Ready order only.
  Its session first checks that the pull request is still a draft at the head the order names, then requests `github.update_pull_request` with `draft` false and reports Ready or the refusal; the Ready rule decides.
  The order asks for no merge: a merge is a separate authorized order (`pr merge`, or an instruction of the task that asks for it).
- A registration without `merge_target` (a runner before this change, whose executor would merge on the device) is rejected `runner_outdated` (fail closed).
- The hub's executor alone merges, after it revalidated person, grant, freeze, policy version, the pull request's facts and the merge assessment at exactly the pinned head, and writes once with GitHub's expected head (ADR-1660 section 4).

### 3. What stays, unchanged

- Authorization: the person's write rights in the workgroup and a merge grant of exactly the repository and base, set by a merge manager; an agent acting as a session never grants, appoints or freezes (`mode_needs_instruction` stays on those writes).
  A locally connected agent and the hosted orchestrator may grant for their person ("Amendment (2026-12-22)" below).
- No blanket auto-merge: the hub's own path stays ADR-695 with the classes of ADR-1276 and the merge orders of ADR-1433; an agent's request is a single pinned act and needs no class.
- The rights profile of a session (H2b): a profile without the class `merge` (for example `review`) is denied `github.merge`.
- Releases: a release is never a `github.merge` (H3c, and `release_pull` on the hub's own record); `staging` and `main` keep their release route (ADR-1660 section 1, ADR-1821).
- The person's opt-out of the link, checked when the session's request is asked (section 2).
- Every refusal of the executor and its assessment: draft, draft hold, Review 1 and Review 2 of exactly the head, every check green, signatures, no current change request, no conflict, no fork, no protected path, the workgroup's merge constraints, stale head and races, the freeze and the switch.
- Audit: the operation is audited with the session as actor on behalf of its person, the request with the person; the merge is confirmed only by the hub's own synchronized facts (E-93, ADR-1822 amendment).
- Every route and statement of the change stays within 100 ms at the hub (ADR-1191): H3d adds to one registration the statements of one merge request, one read of the opt-outs (the task's links of the pull request by indexed keys, the named link and the switch by their primary keys) and one insert of the pin, and a repetition one read of the pin by its key.
  `tests/platform/hub/merging/test_session_merge_timing.py` measures every path at volume (worst single call 27.3 ms on a 1-core work VM); nothing reads GitHub in a request.

### 4. When an agent proceeds

- Mark ready when Review 1 and a clean Review 2 name exactly the current head and the repository's rules for Ready hold.
- Ask for the merge when the task's instructions ask for the merge and the light checks passed on that head; ask again for a new head after any push.
- The task's instructions stay binding: an order that says draft only, no merge or Ready only (the hand-off of `pr ready`) asks for no merge; no extra step of a person is needed when they do ask for it.
- Pass on the hub's answer: a `no_grant` names who provides the grant; nothing else asks for a person.

## Consequences

- A finished pull request like #1893 is marked ready and merged without a person's click, a manual merge or a separate approval because the requester is an agent.
- What a person decided before stays a person's: the freeze, holds, the opt-out, releases.
  For grants and managers "Amendment (2026-12-22)" below holds.
- A runner and a hub of this release go together: the runner sends `merge_target` only to a hub of `limits.api` 8, and the hub refuses a merge without it.
- A guest of an older golden gets the merge request as a failed answer that names it (`without_merge_request`); the hub still carries it out.

## Alternatives considered

- **A new hub route for sessions**: a second door beside the merge requests, which ADR-1660 section 3 excludes; the operation asks the same request.
- **Letting the device merge for the session**: a second merge writer beside the executor, excluded by ADR-1660 section 7 and E-93.
- **Keeping `guard_owns_ready` for repositories with a running guard**: the guard marks ready on the same condition, so the refusal protected nothing and left drafts stuck where the guard does not run.

## Amendment (2026-12-22): an agent may set a merge grant for its person

The hub refused the merge of the finished DFXswiss/agent#2004 with `no_grant`: its task owner held a grant for `main` and none for `develop`, and the organization had no live merge manager.
The locally connected agent of the owner, an admin, could have set both at the hub, but CONTRIBUTING.md kept merge grants for a person.
The owner's words, verbatim: "diese merge verweigerung darf nicht nochmals passieren, fix das!", then on that rule: "diese regel jetzt entfernen, programmiere selbst!".

- The rule that only a person sets a merge grant is withdrawn.
- On its person's word a locally connected agent or the hosted orchestrator sets and revokes a merge grant into a base that is no release base, and appoints and ends the merge manager this needs.
- It has exactly its person's rights: the hub still asks for an admin to appoint a manager and for a live merge manager to set a grant, and audits each step.
- An agent acting as a platform session stays refused (`mode_needs_instruction`): it works on content of others, and one grant of its person covers all its tasks.
- A grant into a release base, the freeze and the release route stay a person's.
- No code changes: the hub refuses only sessions on these routes (`modes.choice.session_agent`), and the agent tool has the commands (`merge manager-set`, `merge grant-set`, `merge manager-end`).
  The hub does not tell a person from their local agent there, so the limit to a base that is no release base binds the agent by this text and not by a check.

Since the amendment of [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) of 2026-12-29 no manager has to be appointed first: every admin sets a grant by the role.
An admin's own request, also through their local agent or hosted orchestrator, needs none into a base that is no release branch.
The `github.merge` of a session still needs a grant of its task owner, also of an admin.

## Amendment of 2026-12-28 (ADR-3765)

[ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) moves the rules of a repository out of the workgroup.
Until its packages RA-05 and RA-06 are deployed, the sections above describe the built state.

- **The switch** (section 2, `switch_off`) is the auto-merge switch of the repository, no longer the one of the workgroup.
- **The opt-out** (sections 2 and 3, `opt_out`) is the one setting of the pull request, no longer one per link.
- **Authorization** (section 3):
  - A session's request needs write access in its task's workgroup, as before, and the repository's assignment to that workgroup, also when the task owner is an admin.
  - A request a person makes needs one workgroup, not archived, that holds the repository's assignment and in which that same person has write access.
    Reading there is not enough, also not together with write access in another workgroup.
    An admin of the organization passes by role, without an assignment.
  - The merge grant for exactly the repository and base stays a second condition for both, and it has effect only while the person may write to the repository by the same rule.
- **The merge constraints** (section 3) are the rules of the repository.
- The hub's executor makes this decision again right before it writes.
