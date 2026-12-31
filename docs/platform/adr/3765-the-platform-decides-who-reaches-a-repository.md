# ADR-3765: The platform decides who reaches a repository, by an admin's assignment to workgroups

Status: Proposed (2026-12-28), on the owner's five decisions of that day (rule [E-103](../KONZEPT.md#e-103)); nothing of it is built.
It changes no code, no runtime behaviour and no right by itself; the packages RA-01 to RA-12 of the [specification](../repository-access/specification.md) build it.
Lifts the owner's decision of 2026-11-23 in [ADR-054](054-repository-list-optional.md): an empty repository list means nothing, no longer everything.
Section 9 names the points that are not the owner's decisions and wait for the owner's confirmation.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): where an admin decides or confirms in person, their agent with full access does it with the same effect; only an agent that acts as a session is refused.

- [KONZEPT](../KONZEPT.md): [E-103](../KONZEPT.md#e-103), [E-11](../KONZEPT.md#e-11), [E-29](../KONZEPT.md#e-29), [E-83](../KONZEPT.md#e-83), [E-87](../KONZEPT.md#e-87), [E-93](../KONZEPT.md#e-93), [E-101](../KONZEPT.md#e-101), [E-102](../KONZEPT.md#e-102), [§8](../KONZEPT.md#k-8), [§9 Punkt 3](../KONZEPT.md#k-9-b3)
- Deviates from DESIGN.md: no
- Summary: Whether a person or a task reaches a repository through the platform is decided by the platform alone.
  An admin of the organization assigns a repository to every workgroup whose people need it; without an assignment only admins reach it, and an empty list means nothing.
  The hub holds the assignments in the clear and decides by them before an access, for every GitHub identity, and its read routes show a repository only to those who reach it.
  The packages bring this path by path: from RA-05 for the operations of tasks, and for the other paths with RA-06, RA-07 and RA-09.
  A member asks for a repository for their own workgroup, and a task that needs one waits and goes on by itself after the assignment.
  The rollout first restores what every workgroup reaches today, from a list an admin of the organization confirms.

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

Read in the code at `develop` 9daef3ca; the [inventory](../repository-access/inventory.md) lists every place.

- **Where the list lives.**
  `repositories` is a field of the `settings.workgroup` event, sealed with the workgroup key.
  The hub stores the event and cannot read it.
  It holds a published copy of the merge criteria, separate duties and protected branches in the clear (`hub.wg_merge_constraints`), but none of the repository list.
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
- **Who mints tokens.**
  The hub's provider mints for exactly one repository, but a runner device opens the organization's App record as well and mints tokens itself (`src/agent_runner/github/app.py`).
  The tokens of the hub's reader App (`src/agent_hub/pulls/github_app.py`) and of the controller of checks (`src/agent_runner/ci/github.py`) are not narrowed to a repository.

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
  That is what the person may read.
  To **write**, the person needs one workgroup, not archived, that holds the assignment and in which that same person has write access.
  Reading in the workgroup with the repository and writing in another one allows no write.
  This holds for what the hub writes for the person; the person's own act through their own GitHub account follows section 6.
- An **admin** reaches every repository record of the organization, to read and to write, by role.
- An empty list means nothing.
- Every session has the reach of its task's workgroup, a subagent included, also when the task owner is an admin and also on the routes of the organization.

### 3. The hub decides, before every access and on every path

- The assignments lie in the hub's database in the clear, because the hub must decide and cannot open sealed settings.
  The field `repositories` of `settings.workgroup` stops deciding.
- One access decision of the hub (organization, workgroup of the task, repository) comes before each of these:
  - every call of GitHub's API and every git transport for a task: the device asks before its first request to GitHub, and the hub decides again, binding, when the operation is registered;
  - the minting of a GitHub token for a task, which names exactly the repositories that passed;
  - an answer from the hub's own copy of GitHub's state;
  - the hub's own readers and executors that act for a task or a workgroup, merge and release included;
  - attachments and context objects that carry a repository's content;
  - links of pull requests and the start of checks.
- This is the state after the packages; section 10 says which package brings which path, and until then a path is open as today.
- **Every repository an operation touches is decided for itself.**
  Where `github.rebase` names no `upstream`, the parent of the fork takes its place; that parent needs its own decision before anything is read from it, and the assignment of the fork does not cover it.
- **At the source of tokens.**
  As long as devices hold the App's key, a manipulated device can mint a token without asking the hub.
  The hub cannot mint for the device instead, because no raw token leaves its provider ([ADR-1759](1759-one-github-app-for-dfx-agent.md)).
  So the minting on devices ends once the central executor of [ADR-538](538-a-runner-is-only-hardware.md) runs the sessions' GitHub operations (its steps P4 to P6); it asks the hub's decision before every token (RA-12).
- **No wide tokens.**
  The tokens of the hub's reader App and of the controller of checks are narrowed to the repository they are used for; only the list of repositories is read with a wide one, limited to metadata (RA-11).
- The hub's readers that act for the organization alone (the pull reader, webhooks, the lists of test runs) go on reading every repository of the organization's scope.
  What they store is shown and used only within the reach.
- A device may keep its check as a second line, never as the only one.
- That devices call GitHub for a task at all is the built state and an open deviation from [E-93](../KONZEPT.md#e-93); this decision bounds those calls and permits none.
- Without a readable answer the decision is no.

The main tables; the specification fixes their columns and the helper tables beside them:

| Table | Holds |
|---|---|
| `hub.org_repository` | the repository records |
| `hub.workgroup_repository` | the assignments |
| `hub.repository_access_request` | the requests and their outcome |
| `hub.repository_reach` | the prepared reach per person and per workgroup |
| `hub.org_repository_rule` | the rules of a repository |
| `hub.repository_cutover_proposal` | what admins see before the cutover |

**Within 100 ms.**
The decision reads only the hub's own database and never asks GitHub ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)).
The decision about **one repository** reads the live assignment by key, so it cannot be stale; a write that relies on it locks the assignment, so none commits after its removal.
**Lists** read the prepared reach, `hub.repository_reach`, which the hub rebuilds in the background on every change of a membership, an admin role, an assignment or a record, as [ADR-1963](1963-the-access-decision-reads-a-prepared-candidate-list.md) does for its candidates.
Every such change raises a revision of the organization in its own transaction.
As in ADR-1963, a stale row is never trusted: the statement that reads a row compares its revision with the organization's in the same snapshot, and where they differ it judges from the assignments and memberships themselves.
A withdrawal therefore holds from its own commit on, not from the next rebuild.
Only what GitHub already received finishes, and a token already minted lives for at most one hour.
**A shown count, total or chart** is computed in the background per reach and stored with its revision; a request only reads it and computes nothing ([E-101](../KONZEPT.md#e-101)).

### 4. New repositories

- The hub learns of a repository from GitHub's webhook events and from a background read of what the organization's installations reach.
- A new repository gets a record and no assignment.
  Only admins reach it, and they see it under "new repositories" until they assign it or put it aside.
- A repository the connection no longer reaches keeps its record and its assignments, marked as not reachable.

### 5. Requests, and tasks that wait

- Any member of a workgroup may ask for a repository, for that workgroup only.
  Admins of the organization decide in person, never a session; a request and its decision are audited.
  They can also release a repository the hub has no record of, such as one only a person's own account reaches; its record is made from the ID GitHub gives, which the central side reads and no device ([E-93](../KONZEPT.md#e-93) point 3).
- An operation of a task on a repository that is not assigned is held, not failed; a read tries the public content first (section 9).
  The hub creates a request of the task's workgroup or joins the open one, and lets the operation go on by itself once the repository is assigned.
  The 15 minutes of [ADR-066](066-held-github-operations.md) do not bound this wait, because a person decides; after 14 days without a decision the wait and its request lapse.
- A refusal or a lapse ends the operation, never the task, with a plain text: the repository is not released to this workgroup, and the admins of the organization decide that.
- The task gets the same answer whether or not the organization has a record of the name, so neither the wait nor the refusal reveals that a repository exists ([ADR-1778](1778-github-access-is-the-organizations-decision.md) section 1.5).
  Whether a record exists is shown to admins alone.
- The request is the hub's record and no question of a session, so [ADR-2911](2911-sessions-ask-nothing-open-steps-for-a-person.md) stays as it is.

### 6. Admins are never locked out

- An admin sees and manages every record, every assignment and every request.
- A task of an admin is bound to the assignments of its workgroup like any other, because its contents are visible to all members of that workgroup.
- The admin makes a missing assignment in one step, also directly from the waiting task, which then goes on.
- A merge request of a session is judged for its task's workgroup, and one a person makes by that person's own write decision (section 2).
  An admin passes by role, so a merge an admin asks for in person needs no assignment.
  So the platform refuses an admin nothing for good that GitHub allows ([E-102](../KONZEPT.md#e-102)).

**A person's own act on GitHub** ([ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md)) is judged differently from a merge request of the hub:

- It needs that the person **reaches** the repository, and nothing more: reading in one workgroup with the assignment is enough, and an admin always reaches it.
  No write access in a workgroup, no further assignment and no merge grant is asked for.
  Reason: the person's own account writes, and GitHub judges its right at the write; a second condition would make the platform stricter than GitHub ([E-102](../KONZEPT.md#e-102)).
- Outside the reach, the page and the order of an act answer exactly as for a repository the hub does not know, before any other reason is named.
  Reason: the page shows the pull request, its branches, its open conditions and earlier acts, and nobody may get contents of a repository not released to them by a detour (the owner's decision 2).
- The central executor's question right before the write makes the same decision again, so an act ordered before a withdrawal is not written after it.
- The right GitHub gives an account (`hub.github_right`) decides only which acts the page offers.
  It never gives reach, because no right on the platform is derived from GitHub (section 1).
- What follows for a member with rights at GitHub but without reach: they act on github.com, or ask for the repository (section 5).
  This takes no right from them, and the owner is an admin and never meets it.

### 7. What people see

- **Per repository** an admin sees every workgroup it is assigned to and every person who reaches it, with the workgroup the person reaches it through.
- **Per workgroup** an admin sees the same from the other side: its repositories and its people.
- **On every admission** of a person the admin sees, before confirming, which repositories the person gains.
  That holds for an invitation into the organization too, because it gives the default workgroup.
- **Every read route** shows a repository, and everything the platform knows about it, only to members of a workgroup it is assigned to and to admins.
  Everybody else gets the answer of an unknown repository.
  Lists leave out what the reader does not reach, and a count, a total or a chart counts only what its reader reaches, because a number can reveal a repository.
- The same holds for every other way out of the hub: notifications, reports, audit views, search and the Telegram bridge.
  The export of one organization holds only the hashes of other organizations' audit rows, so its chain stays provable without their contents.

### 8. Rules that belong to the repository

| Today per workgroup | From now on |
|---|---|
| `repositories` | the assignments |
| `protected_branches`, `pr_draft_default`, `unsigned_commits`, `merge_criteria`, `separate_duties` | rules of the repository, in the clear |
| `fixed_tasks` | a rule of the repository; the named task must belong to a workgroup the repository is assigned to |
| `hub.wg_merge_constraints` with its publication and its dispute | ends: the hub holds the rules themselves |
| auto-merge switch and merge account (`hub.auto_merge_release`) | rules of the repository |
| auto-merge of one pull request, kept per link | one setting and one state per pull request; "off" on any link today becomes "off" of the pull request |
| merge grants and merge orders | name person, repository and base; the workgroup only says where they came from |
| release requests, approvals and exceptions (`hub.release_*`) | belong to the repository; who sees them follows the reach |
| start of checks (`hub.ci_start`) | belongs to the repository; the workgroup that asked stays named |
| the claim of a review (`hub.review_claim`) | one per repository, so two workgroups do not review the same head twice |
| watched repositories (`hub.repo_watch`) | end; the organization's overview setting took their place |

The overview setting is the one of [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md).

- An admin sets the rules of a repository.
- They are carried over with today's values.
  Where exactly one workgroup reaches the repository, nothing changes.
  Where several do with different values, the strictest value is carried over, and the proposal of section 10 names each difference to the admins before the cutover.
- The verdict profile, the fixed task and the merge account have no order of strictness: where they differ, the rule is marked undecided, and the hub never picks a value.
- The hub's merge executor refuses every merge while passed verdicts are asked for or separate duties are on, because it can judge neither ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md)).
  Where the workgroups differ and one of them has neither rule, the strict value would stop that workgroup's merges, so this rule is marked undecided too.
- Merge constraints of a workgroup that are missing, stale or disputed give no value: the rules stay undecided, and the hub refuses its merges in the repository.
  Today it refuses only those of that workgroup.
  **During the cutover stale constraints of one workgroup therefore stop the hub's merges in a shared repository for every workgroup.**
  Reason: a carried-over guess could be weaker than what the workgroup set.
  The publication ends it, or an admin in one step by setting the rules, so it never locks an admin out ([E-102](../KONZEPT.md#e-102)).
- A workgroup that gets a repository while the cutover runs contributes its rules from that assignment on.
  The set of contributing workgroups has a version, and no workgroup is switched over on rules that miss one of them.
- An undecided rule waits for an admin's choice, and RA-05 is not released before it is made.
- Every open merge grant and merge order is kept, because it is a permission; the proposal names each whose effect gets wider.
- **A stored name is no proof of the repository**, because another repository can take the name after a rename.
  An older row gets its repository only by an immutable ID of GitHub bound to the row itself or to an immutable object it refers to, such as the webhook delivery of exactly its event.
  The same name before and after the row, or the same number and head of a pull request, prove nothing.
  A later read of GitHub replaces only pure copies of GitHub; it never says which repository an older setting, record, order or rule meant.
  Without such an ID it grants nothing until an admin names the repository, and an "off" on it still holds.
  An admin can also answer "none of these": the row then grants nothing for good, and what it restricts stays.
- **Whether the hub leads** the pull requests (`hub.wg_hub_leads`) stays a setting of the workgroup.
  The owner ordered that level on the same day ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum of 2026-12-28); it says how the tasks of a workgroup work and opens no repository.
- The **link of a pull request to its task** stays with the workgroup and sealed, because the task belongs to it.
  A pull request may have links of several workgroups, and a reader sees only those of their own.
- The **enablement of the organization's GitHub record** (`hub.github_enablement`), the **default GitHub identity** (`hub.github_default`) and the **agent default** (`hub.wg_agent_default`) stay per workgroup: they say with which account and which model a workgroup works.
  None gives access to a repository.

### 9. Open for the owner's confirmation

These are no decisions of the owner.
They hold until the owner decides otherwise.

1. **Public repositories.**
   Reading the public content (clone, fetch and public data of GitHub) needs no assignment.
   Every write of a task or of the hub needs one, and so does everything the platform knows about the repository: links to tasks, pull request records, reviews, to-dos, check starts and the views.
   A read of an unassigned repository first tries the public content, whatever the hub knows of the name, and with a credential that opens no private content, never with a person's own account; only then is it held.
   So a private repository and a name that does not exist look the same.
   Reason: anybody reads the public content without the platform, and tasks read foreign public repositories all the time; what the platform adds is not public.
2. **Deploy targets.**
   A target belongs to the repository at the level of the organization, with an explicit release per workgroup that may roll out.
   Reason: with the target in one workgroup ([ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) section 4), a second workgroup with the same repository would need a copy, and every member who writes there can create one.
   Assigning a repository must not by itself allow a rollout.
   Each released workgroup gets a copy of the target's record sealed with its own key, never one sealed with the key of the organization, because every member of the organization can open that.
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
6. **A person's own act outside their reach.**
   The platform does not offer it, also where GitHub would allow it (section 6).
   Reason: the owner's decision 2 and E-102 meet here, and offering the act would show that the repository exists and what its pull request holds.

### 10. The rollout restores today's state

1. The records, the assignments, the views, the rules and the requests come first and enforce nothing.
   For at least 14 days the devices also report which repositories each workgroup uses.
2. The hub builds a **proposal** per workgroup:
   - with an empty list, every repository the organization's installations reach at that moment, and the repositories the workgroup verifiably used, because a person's own account can reach more than the installations;
   - with a list, exactly that list.
3. The hub cannot open the sealed list, so a client publishes it.
   Any person with `wg:write` who holds the workgroup key may do that for exactly the newest settings event, and so may an admin.
   This differs from the merge constraints of [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md), which only the author of the event can set: a workgroup whose author left could never publish.
   Two different publications of one event make the list disputed, and an admin's publication settles it.
4. A list nobody published is **unknown**, never empty: taking it as empty would open every repository to the workgroup.
5. An admin of the organization **confirms** the proposal of each workgroup, in person.
   Before that, admins see every difference of rules, choose where section 8 asks them to, and can take single repositories out.
   The proposal has a version: the settings event it comes from, the repository IDs its names resolved to, and the exclusions.
   The confirmation records the version the admin saw, and it stays usable when the proposal changes later; a newer confirmation takes its place.
   Reason: every assignment is made by an admin (the owner's decision 4), and a publication by a member of the workgroup alone must not open a repository.
6. The package RA-05 is released only when every workgroup that is not archived has a confirmation, no list is unknown or disputed, the merge constraints of every contributing workgroup are current and undisputed or an admin set the rules, no rule is undecided (section 8), and every active device (one that served a session in the last 7 days) runs the runner that asks the hub.
7. After the deployment of RA-05 the hub applies, workgroup by workgroup, the **newest confirmation** of each:
   - It leaves out what an admin excluded or removed from the workgroup since, and what the newest published list no longer names; an empty list still names everything.
   - What is new since the confirmation is never assigned, only reported to the admins; its use waits for their release (section 5).
   - So a save of the settings or a new use of a repository between confirmation and cutover takes no other confirmed repository from the workgroup, and nobody's work on those is interrupted.
   - Only a workgroup that was never confirmed gets nothing, and the release condition of point 6 excludes that case.
   - One short transaction per workgroup checks the newest list, the confirmation and the exclusions under their lock and fixes the set, so no change falls between check and decision.
   - The set is then assigned in small batches.
     A last transaction checks under the lock of a settings save that the rules rest on the present settings and on all contributing workgroups, and switches the workgroup over.
     Until then its operations are decided as today, so nobody meets a half-assigned workgroup, and a merge needs the rules of the repository and the workgroup's own.
   - A step that cannot finish holds up no other workgroup, and the admins are told.
   - From then on empty means nothing for this workgroup, and the devices no longer read its sealed list.
   - Reason for the short transactions: one transaction over all workgroups would make every request about repositories wait for the whole cutover, against the 100 ms of [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md).
8. The protection comes package by package, and the [threat model](../repository-access/threat-model.md) names the package that closes each detour:
   - from RA-05 the hub decides git transport, the GitHub operations of tasks and the minting of their tokens;
   - RA-06 adds the hub's own readers and executors, merges and check starts included;
   - RA-07 adds the read routes and every other way out of the hub;
   - RA-09 adds the rollout of deploy targets; one without a named repository follows with RA-10.
9. A revert of RA-05 after a later package keeps what the later packages protect; the specification says how.
10. Every repository that appears afterwards follows section 4.

A repository that only a person's own account reaches and that no task used in those days is not in the proposal, because listing it would show the organization that person's other repositories.
Its first use after the cutover waits for an admin's release.

There is no feature switch: the owner ordered none, and the rollout is a sequence of deployed pull requests and migrations.
The state of a workgroup's cutover is none either: it goes one way, and nobody sets it.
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

## What the rebuild cannot undo or enforce

- Whoever could read a repository until the cutover may have its contents: in the history of a task, in a whiteboard, in a checkpoint, or in a copy outside the platform.
  Taking the assignment away ends every new access and takes nothing back.
- The rollout restores today's reach.
  A private repository that a large workgroup reaches today stays open to all its members until an admin takes it out, before the cutover or after it.
- The platform's decision binds the platform.
  Who has rights at GitHub itself, a clone or an own token still reaches the repository there.
- **A key or token from the agent vault, used in a work VM, passes no decision of the hub.**
  It opens whatever it opens at GitHub, also a repository not assigned to the task's workgroup.
  The hub sees neither the command nor the host, and it cannot tell what a sealed key opens, so this cannot be closed.
  What bounds it: the item's owner releases it in person, to one task, for a limited time, only in a workgroup in which nobody else may write, and every use is audited.
  `web.request` with such an item is refused to the hosts of GitHub from RA-05 on (T67 of the [threat model](../repository-access/threat-model.md)).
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
- [ADR-101](101-agent-vault.md): `web.request` with an item of the agent vault goes to no host of GitHub.
- [ADR-107](107-captured-tasks.md): suggestions name only repositories within the reach.
- [ADR-538](538-a-runner-is-only-hardware.md): the hub decides on the assignment before every token, and its steps P4 to P6 also end the minting of the App's tokens on devices.
- [ADR-695](695-auto-merge-per-task-and-pull-request.md), [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md), [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md), [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) D-7: the merge rules are those of the repository.
- [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md), [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md): the level of a deploy target (open for confirmation).
- [ADR-1035](1035-central-repository-overview.md), [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md), [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md), [ADR-2032](2032-webhook-deliveries-replace-github-reads.md): who reads.
- [ADR-2895](2895-the-overview-page-of-a-github-owner.md), [ADR-2925](2925-notes-about-a-pull-request-stay-on-the-platform.md), [ADR-3368](3368-every-open-pull-request-shows-its-next-step.md): who reads.
- [ADR-2852](2852-the-hub-measures-develop-every-night.md) point 11 and the concept [pull request records](../pull-request-records.md): who reads the measuring runs, the records and the state of the release reviews.
- [ADR-1049](1049-milestones.md): the figures and the shown state of a milestone follow the reader's reach, and hidden pull requests are not counted.
- [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md): the switch and the opt-out of auto-merge, and the write decision a merge request needs.
- [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md): a person's own act needs the person's reach, no longer only the membership in the organization; everything else of it stays (section 6).
- [ADR-1145](1145-one-review-comment-per-head.md): the claim of a review is unique per repository, no longer per workgroup.
- [ADR-1759](1759-one-github-app-for-dfx-agent.md), [ADR-1778](1778-github-access-is-the-organizations-decision.md), [ADR-2842](2842-the-hub-acts-through-further-installations-of-its-app.md): the scope of the organization is the outer bound, and the assignment decides within it.

**Kept unchanged**

- [ADR-014](014-pull-request-model-deferred.md): the model of a pull request.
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
- The cutover alone does not make a repository confidential.
  From RA-05 the hub decides git transport, the GitHub operations of tasks and the minting of their tokens; the hub's own executors, the read routes and the deploy targets stay open as today until RA-06, RA-07 and RA-09.
- Once RA-05 to RA-09 are deployed, a person not released for a repository gets nothing of it through the platform.
  Excepted is what the [threat model](../repository-access/threat-model.md) leaves to RA-10, RA-11 and RA-12 or calls not closable, and what section "What the rebuild cannot undo or enforce" names.
- Admins get work they do not have today: they assign new repositories and decide requests.
- Members see fewer pull requests and smaller numbers where a repository is not theirs.
- The hub holds the assignments and the rules of each repository in the clear, as the source it decides by; a hub that cannot read them cannot enforce them.
  - **Sealed today:** the settings event of a workgroup, with its repository list and its rules.
  - **In the clear already today, among others:**
    - a published copy of the merge criteria, separate duties and protected branches per workgroup (`hub.wg_merge_constraints`);
    - workgroup and repository together, wherever work left a row: linked pull requests (`hub.pr_link_pull`), pull request records outside the core repositories (`hub.pull_record_pull`), merge requests (`hub.merge_request`), merge grants (`hub.merge_grant`) and starts of checks (`hub.ci_start`).
      These rows say what a workgroup did or may merge, and none of them is an assignment.
  - **New in the clear:** the complete assignments, also of repositories without any such row, and the rules that have no published copy today, such as the draft default, unsigned commits and fixed tasks.
- Until RA-12 the bound holds for every device that runs the platform's runner, and not for a manipulated one, which could mint a token with the App's key.
  That is a known gap of high effect; it needs control over a device of the organization.
- From RA-05 on a runner that does not ask the hub is refused, and no current one reads the sealed list, so an old, narrower list never refuses an assigned repository.

## Alternatives considered

- **Rights of a person on a repository, without the workgroup**: a task and its contents belong to a workgroup, so its members would read what such a person fetched.
- **Reading GitHub's collaborators and teams**: the owner decided that the platform's rights are independent of GitHub.
- **Keeping the sealed list and checking it on the device**: the hub's own readers, executors and views would stay open.
- **Starting with nothing assigned**: the owner replaced this with the restored state.
- **One workgroup per repository**: a task could no longer touch two repositories, and every person would need many memberships.
- **A feature switch**: the owner ordered none.
