# ADR-3765: The platform decides who reaches a repository, by an admin's assignment to workgroups

Status: Proposed (2026-12-28), on the owner's five decisions of that day (rule [E-103](../KONZEPT.md#e-103)); nothing of it is built.
It changes no code, no runtime behaviour and no right by itself; the packages RA-01 to RA-10 of the [specification](../repository-access/specification.md) build it.
Lifts the owner's decision of 2026-11-23 in [ADR-054](054-repository-list-optional.md): an empty repository list means nothing, no longer everything.
Section 9 names the points that are not the owner's decisions and wait for the owner's confirmation.

- [KONZEPT](../KONZEPT.md): [E-103](../KONZEPT.md#e-103), [E-11](../KONZEPT.md#e-11), [E-29](../KONZEPT.md#e-29), [E-83](../KONZEPT.md#e-83), [E-87](../KONZEPT.md#e-87), [E-101](../KONZEPT.md#e-101), [E-102](../KONZEPT.md#e-102), [§8](../KONZEPT.md#k-8), [§9 Punkt 3](../KONZEPT.md#k-9-b3)
- Deviates from DESIGN.md: no
- Summary: Whether a person or a task reaches a repository through the platform is decided by the platform alone.
  An admin of the organization assigns a repository to every workgroup whose people need it; without an assignment only admins reach it, and an empty list means nothing.
  The hub holds the assignments in the clear and enforces them before every access, for every GitHub identity and on every path, and its read routes show a repository only to those who reach it.
  A member asks for a repository for their own workgroup, and a task that needs one waits and goes on by itself after the assignment.
  The rollout first restores exactly what every workgroup reaches today.

(Numbered after its pull request, `adr/README.md`.)

## Context

### The owner's decisions (2026-12-28)

1. The platform has its own rights management, independent of GitHub: „agent muss eigene rechteverwaltung besitzen die unabhängig von github ist“.
2. Only what is released explicitly is reachable: „neue repos zuerst nur für admins, nutzer haben nur auf das zugriff was ihnen explizit freigegen wird, nutzer sollen um zugriffsrecht bitten können“.
   The requirement behind it: „niemals darf es passieren dass ein mitarbeiter der nicht explizit für dieses repo freigegeben worden ist über umwege dann doch zugriff auf die inhalte von diesem repo bekommt“.
3. The GitHub App belongs to the organization: „die github app gehört in die dfx orga, nicht auf den workspace gekoppelt“.
   "Workspace" is today's workgroup, as the owner confirmed.
4. The assignment, confirmed word for word:
   - the workgroup is the group of people, and a repository is assigned to every workgroup whose people need it, also to several;
   - every assignment is explicit and made by an admin of the organization;
   - a user asks for a repository for their own workgroup, not for admission to another one;
   - a task may touch several repositories as long as all of them are assigned to its workgroup.
5. The rollout restores today's state: „beim rollout muss einfach direkt die aktuelle ist situation wiederhergestellt werden, so dass alles repos die heute im dfx workgroup sind bzw benutzt werden es nachher auch wieder sind“.
   This replaces the owner's earlier „bei null beginnen“.

### The state of today

Read in the code at `develop` 09c2b48; the [inventory](../repository-access/inventory.md) lists every place.

- **Where the list lives.**
  `repositories` is a field of the `settings.workgroup` event, sealed with the workgroup key.
  The hub stores the event and cannot read it.
- **What empty means.**
  `WorkgroupSettings.allows` (`src/agent_runner/operations/settings.py`) allows every repository while the list is empty, and that is the default ([ADR-054](054-repository-list-optional.md)).
  An event that no longer opens allows none.
- **Who enforces it.**
  Only the device: `src/agent_runner/operations/checks.py` ends an operation with `repo_not_allowed`.
  The registration of an operation at the hub (`src/agent_hub/operations/register.py`) checks the task owner's write right, the profile, the GitHub identity and the dedupe, and no repository list; the hub knows `repo_not_allowed` only as a code a device reports.
- **What bounds the hub's own access.**
  Its scope is what the organization's installations reach and the organization lists ([ADR-1778](1778-github-access-is-the-organizations-decision.md) section 1); it knows the organization, not the workgroup.
- **Who reads.**
  The routes about pull requests, repositories and GitHub owners ask for `org:member` alone, so every member of the organization reads names, titles, branches, checks and review findings of every repository the hub keeps, a private one included ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 8).
- **Which rules multiply.**
  Protected branches, the draft default, unsigned commits, the merge criteria, separate duties and the fixed task of a repository are settings of a workgroup.
  With a repository in several workgroups each of them would exist several times, and the weakest would win.

## Decision

### 1. Two levels

- The **organization** holds the GitHub connection and one **repository record** per repository, keyed by GitHub's repository ID, so a rename keeps the record.
- The **workgroup** has its members and its **assignments**.
  An assignment is an explicit row of a workgroup and a repository record, made by an admin of the organization.
- "Admin of the organization" is the member with the right `org:admin` ([ADR-058](058-admins-read-every-workgroup.md)).
- An assignment has no levels of its own: who may write in the workgroup may let a task write to the repository, and who reads the workgroup reads what the platform shows of it.
- No right is derived from GitHub: no collaborator, no team and no reach of an installation gives access on the platform.
  GitHub stays the outer technical bound: the platform cannot do what the acting identity may not do there.

### 2. The reach

- The reach of a **task** is exactly the set of repositories assigned to its workgroup.
  Its GitHub identity decides who acts, never whether it may: the organization's App and a person's own account released to a workgroup have the same bound.
- The reach of a **person** is the union over the workgroups the person can read by explicit or default access.
- An **admin** reaches every repository record of the organization.
- An empty list means nothing.
- Subagents and every other session of the task have the task's reach.

### 3. The hub decides, before every access and on every path

- The assignments lie in the hub's database in the clear, because the hub must decide and cannot open sealed settings.
  The field `repositories` of `settings.workgroup` stops deciding.
- The hub asks one access decision (organization, workgroup of the task, repository) before each of these:
  - the registration of an operation that names a repository;
  - the minting of a GitHub token, also for the central executor ([ADR-538](538-a-runner-is-only-hardware.md)), whose tokens name exactly the repositories that passed;
  - git transport and every call of GitHub's API for a task;
  - an answer from the hub's own copy of GitHub's state;
  - the hub's own readers and executors that act for a task or a workgroup, merge and release included;
  - attachments and context objects that carry a repository's content;
  - links of pull requests, repository watches and the start of checks.
- The hub's readers that act for the organization alone (the pull reader, webhooks, the lists of test runs) go on reading every repository of the organization's scope.
  What they store is shown and used only within the reach.
- A device may keep its check as a second line, never as the only one.
- Without a readable answer the decision is no.

The tables, whose columns the specification fixes:

| Table | Holds |
|---|---|
| `hub.org_repository` | the repository records |
| `hub.workgroup_repository` | the assignments |
| `hub.repository_access_request` | the requests and their outcome |
| `hub.repository_reach` | the prepared reach per person and per workgroup |
| `hub.org_repository_rule` | the rules of a repository |
| `hub.repository_cutover_proposal` | what admins see before the cutover |

**Within 100 ms.**
The decision reads only prepared data of the hub's database, `hub.repository_reach`, and never asks GitHub ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)).
The hub rebuilds the rows in the background on every change of a membership, an admin role, an assignment or a record, as [ADR-1963](1963-the-access-decision-reads-a-prepared-candidate-list.md) does for its candidates.
As there, a stale row is never trusted: the statement that reads a row also proves that it was built from the current state, and a row that was not is judged from the assignments and memberships themselves.
A withdrawal therefore holds from its own commit on, not from the next rebuild.

### 4. New repositories

- The hub learns of a repository from GitHub's webhook events and from a background read of what the organization's installations reach.
- A new repository gets a record and no assignment.
  Only admins reach it, and they see it under "new repositories" until they assign it or put it aside.
- A repository the connection no longer reaches keeps its record and its assignments, marked as not reachable.

### 5. Requests, and tasks that wait

- Any member of a workgroup may ask for a repository, for that workgroup only.
  Admins of the organization decide; a request and its decision are audited.
- An operation of a task on a repository that is not assigned is held, not failed.
  The hub creates a request of the task's workgroup or joins the open one, and lets the operation go on by itself once the repository is assigned.
  The 15 minutes of [ADR-066](066-held-github-operations.md) do not bound this wait, because a person decides.
- A refusal ends the wait with a plain text: the repository is not released to this workgroup, and the admins of the organization decide that.
- The task gets the same answer whether or not the organization has a record of the name, so neither the wait nor the refusal reveals that a repository exists ([ADR-1778](1778-github-access-is-the-organizations-decision.md) section 1.5).
  Whether a record exists is shown to admins alone.
- The request is the hub's record and no question of a session, so [ADR-2911](2911-sessions-ask-nothing-open-steps-for-a-person.md) stays as it is.

### 6. Admins are never locked out

- An admin sees and manages every record, every assignment and every request.
- A task of an admin is bound to the assignments of its workgroup like any other, because its contents are visible to all members of that workgroup.
- The admin makes a missing assignment in one step, also directly from the waiting task, which then goes on.
  So the platform refuses an admin nothing for good that GitHub allows ([E-102](../KONZEPT.md#e-102)).

### 7. What people see

- **Per repository** an admin sees every workgroup it is assigned to and every person who reaches it, with the workgroup the person reaches it through.
- **Per workgroup** an admin sees the same from the other side: its repositories and its people.
- **On every admission** of a person the admin sees, before confirming, which repositories the person gains.
  That holds for an invitation into the organization too, because it gives the default workgroup.
- **Every read route** shows a repository, and everything the platform knows about it, only to members of a workgroup it is assigned to and to admins.
  Everybody else gets the answer of an unknown repository.
  Lists leave out what the reader does not reach, and a count, a total or a chart counts only what its reader reaches, because a number can reveal a repository.
- The same holds for every other way out of the hub: notifications, reports, audit views, search and the Telegram bridge.

### 8. Rules that belong to the repository

| Today per workgroup | From now on |
|---|---|
| `repositories` | the assignments |
| `protected_branches`, `pr_draft_default`, `unsigned_commits`, `merge_criteria`, `separate_duties` | rules of the repository, in the clear |
| `fixed_tasks` | a rule of the repository; the named task must belong to a workgroup the repository is assigned to |
| `hub.wg_merge_constraints` with its publication and its dispute | ends: the hub holds the rules themselves |
| auto-merge switch and merge account (`hub.auto_merge_release`) | rules of the repository |
| merge grants and merge orders | name person, repository and base; the workgroup no longer decides |
| release requests, approvals and exceptions (`hub.release_*`) | belong to the repository; who sees them follows the reach |
| start of checks (`hub.ci_start`) | belongs to the repository; the workgroup that asked stays named |

- An admin sets the rules of a repository.
- They are carried over with today's values.
  Where exactly one workgroup reaches the repository, nothing changes.
  Where several do with different values, the strictest value is carried over, and the proposal of section 10 names each difference to the admins before the cutover.
- **Whether the hub leads** the pull requests (`hub.wg_hub_leads`) stays a setting of the workgroup.
  The owner ordered that level on the same day ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum of 2026-12-28); it says how the tasks of a workgroup work and opens no repository.
- The **link of a pull request to its task** stays with the workgroup and sealed, because the task belongs to it.
  A pull request may have links of several workgroups, and a reader sees only those of their own.
- The **enablement of the organization's GitHub record** (`hub.github_enablement`) and the **agent default** (`hub.wg_agent_default`) stay per workgroup: they say with which account and which model a workgroup works.
  Neither gives access to a repository.

### 9. Open for the owner's confirmation

These are no decisions of the owner.
They hold until the owner decides otherwise.

1. **Public repositories.**
   Reading the public content (clone, fetch and public data of GitHub) needs no assignment.
   Every write needs one, and so does everything the platform knows about the repository: links to tasks, pull request records, reviews, to-dos, check starts and the views.
   Reason: anybody reads the public content without the platform, and tasks read foreign public repositories all the time; what the platform adds is not public.
2. **Deploy targets.**
   A target belongs to the repository at the level of the organization, with an explicit release per workgroup that may roll out.
   Reason: with the target in one workgroup ([ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) section 4), a second workgroup with the same repository would need a copy, and every member who writes there can create one.
   Assigning a repository must not by itself allow a rollout.
3. **Contents that exist already.**
   What today's workgroups hold in task messages, whiteboards, checkpoints and reports stays readable for their members.
   Reason: it is sealed with a key the members already have, and it is their own work.
4. **The default workgroup.**
   It has no special reach: exactly its assignments, and at the cutover what it reaches today.
   A task without a named workgroup lands there as today.
   Reason: a special reach would be a second rule beside the assignment.
   Every member of the organization belongs to it, so whatever is assigned to it is open to the whole organization, also to everybody admitted later.
   A repository not everybody may see must not be assigned to it.
5. **Further organizations.**
   Records, assignments and requests belong to one organization.
   A repository that the connections of two organizations reach has two independent records.
   The hub's provider goes on serving one organization ([ADR-1759](1759-one-github-app-for-dfx-agent.md)) until a decision of its own.
   A private organization has its own records and assignments, also where an admin's private organization uses the organization's subscriptions and model accesses ([ADR-1907](1907-an-admins-private-organization-uses-the-organizations-accesses.md)); the organization's GitHub connection serves it only through an assignment of the organization.
   Reason: this decision must widen nothing across organizations.

### 10. The rollout restores today's state

1. The records, the assignments, the views and the requests come first and enforce nothing.
2. The hub builds a **proposal** per workgroup:
   - with an empty list, every repository the GitHub connection reaches at that moment;
   - with a list, exactly that list, which a client that holds the workgroup key publishes, as it publishes the merge constraints today ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md), amendment of 2026-12-19).
   A list nobody published is shown as unknown, never taken as empty: taking it as empty would open every repository to the workgroup.
3. Admins see the proposal with every difference of rules, and can take single repositories out.
4. The package RA-05 applies the proposal in its migration on deployment.
   From then on the hub enforces, and empty means nothing.
5. Every repository that appears afterwards follows section 4.

There is no feature switch: the owner ordered none, and the rollout is a sequence of deployed pull requests and migrations.
The order, the check of each step and the way back are in the specification.

## What stays with the workgroup, and why

- **Members and keys.**
  The workgroup is the group of people, and its key seals what they share.
- **Tasks and their contents, the whiteboard, milestones and reports.**
  They are the work of these people; a task may touch several repositories, so it belongs to none.
- **The session VM.**
  A VM belongs to exactly one workgroup for its life, which keeps the workgroups apart ([ADR-075](075-resource-choice.md)).
- **The releases of sensitive access**: production data, logs, mailboxes, vault, host bridge and support.
  They are given to people for a purpose, not to a repository.
- **Costs.**
  They follow the tasks.

Smaller workgroups give a finer bound, and each one costs something:

- Each workgroup with running sessions has at least one session VM of its own, by default with 4 cores and 8 GiB ([ADR-1872](1872-soft-target-of-open-sessions-per-session-vm.md)); two workgroups never share one, so many small ones use the devices worse than one large one.
- A dedicated Mac is booked per workgroup for at least 24 hours ([ADR-1106](1106-whole-mac-mini-booked-24-hours-per-workgroup.md)), so two workgroups that need one book two.
- A task, a whiteboard and a report are not shared between workgroups; people who work on both are members of both.
- Several workgroups may share a repository, and then its rules, its pull requests and its checks are the same for all of them.

So a new workgroup is worth it where the people differ, not where only the repository differs.

## What the rebuild cannot undo

- Whoever could read a repository until the cutover may have its contents: in the history of a task, in a whiteboard, in a checkpoint, or in a copy outside the platform.
  Taking the assignment away ends every new access and takes nothing back.
- The rollout restores today's reach.
  A private repository that a large workgroup reaches today stays open to all its members until an admin takes it out, before the cutover or after it.
- The platform's decision binds the platform.
  Who has rights at GitHub itself, a clone or an own token still reaches the repository there.
- A member who leaves a workgroup loses its key by rotation, not what they read before.

## Relation to other decision records

**Lifted**

- [ADR-054](054-repository-list-optional.md): the list is no option any more, and empty means nothing.

**Changed**, each with a line or a section in the record itself:

- [ADR-015](015-github-app-device-flow-rest-only.md): which repositories are released.
- [ADR-065](065-github-existing-token.md), [ADR-077](077-github-every-repository.md), [ADR-078](078-github-identities.md): the assignment is the bound of a connection inside the platform.
- [ADR-066](066-held-github-operations.md): an unassigned repository is held, no longer refused at once.
- [ADR-084](084-fix-conflicts-by-merge-commit.md), [ADR-352](352-base-into-task-branches-in-seconds.md): the repository check of a merge into a branch is the hub's.
- [ADR-094](094-rights-profiles-and-agent-roles.md), [ADR-670](670-fixed-task-in-the-workgroup-settings.md): merge criteria, separate duties and the fixed task belong to the repository.
- [ADR-107](107-captured-tasks.md): suggestions name only repositories within the reach.
- [ADR-538](538-a-runner-is-only-hardware.md): the hub decides on the assignment before the central executor gets a token.
- [ADR-695](695-auto-merge-per-task-and-pull-request.md), [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md), [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md), [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) D-7: the merge rules are those of the repository.
- [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md), [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md): the level of a deploy target (open for confirmation).
- [ADR-1035](1035-central-repository-overview.md), [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md), [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md), [ADR-2032](2032-webhook-deliveries-replace-github-reads.md), [ADR-2895](2895-the-overview-page-of-a-github-owner.md), [ADR-2925](2925-notes-about-a-pull-request-stay-on-the-platform.md), [ADR-3368](3368-every-open-pull-request-shows-its-next-step.md): who reads.
- [ADR-1759](1759-one-github-app-for-dfx-agent.md), [ADR-1778](1778-github-access-is-the-organizations-decision.md), [ADR-2842](2842-the-hub-acts-through-further-installations-of-its-app.md): the scope of the organization is the outer bound, and the assignment decides within it.

**Kept unchanged**

- [ADR-014](014-pull-request-model-deferred.md), [ADR-1145](1145-one-review-comment-per-head.md): the model of a pull request and the reviews of a head.
- [ADR-058](058-admins-read-every-workgroup.md): the rights in the organization and its workgroups; the reach follows them.
- [ADR-072](072-session-context-resume.md): checkpoints; a restored session checks its repositories out again and passes the decision again.
- [ADR-113](113-github-account-private-org-and-company.md), [ADR-628](628-github-identity-of-the-task-owner.md), [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md), [ADR-681](681-github-app-company-identity.md): which identity acts.
- [ADR-896](896-workspace-members-see-the-use-of-the-workspace.md): the use of a workgroup stays visible to its members.
- [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md): the conditions of a merge.
- [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md): 100 ms for every call and statement.
- [ADR-1259](1259-sessions-start-allowed-workflows.md): which workflows a session starts; the assignment is one more condition before it.
- [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md): whether the hub leads is a setting of the workgroup.
- [ADR-1907](1907-an-admins-private-organization-uses-the-organizations-accesses.md): it concerns subscriptions and model accesses, not repositories.
- [ADR-1937](1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md): every delivery is stored whole; it also tells the hub of new repositories.
- [ADR-1963](1963-the-access-decision-reads-a-prepared-candidate-list.md): the model for the prepared reach.
- [ADR-2784](2784-the-hub-reads-the-lists-of-test-runs-and-response-times.md), [ADR-3234](3234-ignored-measurements-and-tests-per-repository.md): what is read and counted; who sees it follows ADR-1137 and ADR-2895 as amended.

## Consequences

- A new private repository is closed to everybody but the admins until one of them assigns it.
- A person not released for a repository learns nothing of it through the platform from the cutover on, except what section "What the rebuild cannot undo" names; the [threat model](../repository-access/threat-model.md) lists each detour with the package that closes it.
- Admins get work they do not have today: they assign new repositories and decide requests.
- Members see fewer pull requests and smaller numbers where a repository is not theirs.
- The hub knows in the clear which workgroup works with which repository, and the merge rules of each; until now both were sealed.
  A hub that cannot read them cannot enforce them.
- A device that still reads the sealed list may only be stricter than the hub until RA-10 retires the field, so the cutover must leave no device with an older, narrower answer for an assigned repository.

## Alternatives considered

- **Rights of a person on a repository, without the workgroup**: a task and its contents belong to a workgroup, so its members would read what such a person fetched.
- **Reading GitHub's collaborators and teams**: the owner decided that the platform's rights are independent of GitHub.
- **Keeping the sealed list and checking it on the device**: the hub's own readers, executors and views would stay open.
- **Starting with nothing assigned**: the owner replaced this with the restored state.
- **One workgroup per repository**: a task could no longer touch two repositories, and every person would need many memberships.
- **A feature switch**: the owner ordered none.
