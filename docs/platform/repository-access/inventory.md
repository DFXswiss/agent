# Repository access owned by the platform: inventory

This document lists what exists today and where it goes when the platform itself decides who reaches a repository.
The decision is [ADR-3765](../adr/3765-the-platform-decides-who-reaches-a-repository.md), the overview is the [README](README.md), the exact tables, routes and work packages are in the [specification](specification.md), and the attacks are in the [threat model](threat-model.md).

- **Part 1** lists everything that is kept per workgroup today although it names or decides something about a repository.
- **Part 2** lists what stays with the workgroup, and what many small workgroups cost.
- **Part 3** lists every place where a repository name, a pull request title, a branch name, a check name or a review finding leaves the hub.

## How to read this document

- **State.**
  The inventory was verified in the code of `develop` at commit `fba869415f6b9fa678c4ffb557dc899bef9898c3`, on which this branch began.
  It was completed after the merge of `develop` at commit `9daef3ca5feb79f0b975a00b053622ae95dcf36a`: every new route, migration and exit in between was read for repositories.
  Line numbers are those of the second commit.
- **What the code does not prove.**
  It is listed in "Verified by a package" at the end, each point with its package and the check, and is marked where it is used.
- **Paths.**
  `H/` stands for `src/agent_hub/`, `M/` for `src/agent_hub/db/migrations/`, `R/` for `src/agent_runner/`.
- **Sealed and clear.**
  Sealed means encrypted with a key of the workgroup, the organization or a person, so the hub stores it and cannot read it.
  Clear means the hub reads the value.
- **Words.**
  Repository record, assignment and reach have the meaning of ADR-3765.
  "Record" alone means a repository record.
- **Work packages.**
  RA-01 to RA-12 are the packages of the specification.
  The number is a name and not the order: RA-08 is deployed before RA-05, and RA-11 and RA-12 come last.
- **Proposed tables.**
  Section 2 of the specification alone defines their columns, types, defaults and checks.
  This document only names the table or column that takes over a value of today.

### The three moments of every item

The entries of Part 1 name only what differs from these rules.

- **Before the cutover** (RA-01 to RA-04 and RA-08 deployed): records, assignments, the proposal, the repository rules and the requests exist, and every decision is still made from today's place.
- **At the cutover** (a job of RA-05): the repository rules take effect beside the values of the workgroup.
  Until the workgroup is `done`, a merge needs both the effective rule and the workgroup's own current constraints; from then on the repository rules alone decide.
  What an admin confirmed of the proposal is applied workgroup by workgroup in short transactions, and the assignments decide for a workgroup once its last one is made (section 10.3 of the specification).
- **After the cutover**: today's place decides nothing any more.
  It stays stored until RA-10, which ends its writes and removes the code that read it.
  No revert opens what a deployed package closed, and none returns to the sealed list (section 10.5 of the specification).
- **Items of RA-06, RA-07 and RA-09** keep today's behaviour until their own package is deployed.
  Until RA-10 the names in `repo` and the setting in `hub.pr_link_auto_merge` are written beside the new places, so the way back of RA-06 loses no change (section 10.5 of the specification).

No feature switch exists for any step, and none is missing.

### When a person may write

Several items say that a person may merge or write in a repository.
Each of them means the same decision (section 3.2 of the specification):

- The person needs one workgroup that is not archived, that holds the assignment and in which the same person has `access = 'write'`.
  Reading in the workgroup with the repository and writing in another one is not enough.
- An admin of the organization passes by the role, without an assignment.
- The right or the grant a route asks for today stays a second condition.
- A session is judged for the workgroup of its task, and never as its person.
- **A person's own act** through their own GitHub account ([ADR-3726](../adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md)) is no write of the hub.
  It needs only that the person reaches the repository, and GitHub judges the right at the write (ADR-3765 section 6).

## Part 1: what is kept per workgroup and belongs to the repository

### Summary

| # | Item | Today | Target level | Package |
|---|---|---|---|---|
| 1 | List of allowed repositories | sealed setting | organization: assignment | RA-02, RA-03, RA-05, RA-10 |
| 2 | Protected branches | sealed setting and clear copy | repository | RA-04, in force with RA-05 |
| 3 | Pull requests start as draft | sealed setting | repository | RA-04, in force with RA-05 |
| 4 | Unsigned commits | sealed setting | repository | RA-04, in force with RA-05 |
| 5 | Merge criteria and separate duties | sealed setting and clear copy | repository | RA-04, in force with RA-05 |
| 6 | Fixed task of a repository | sealed setting | repository | RA-04, in force with RA-05 |
| 7 | Published merge constraints | clear table | ends | RA-04, RA-05, RA-10 |
| 8 | Auto-merge switch and merge account | clear table | repository | RA-04, in force with RA-05 |
| 9 | Merge orders | clear table | repository | RA-06 |
| 10 | Merge grants | clear table | repository | RA-06 |
| 11 | Merge requests | clear table | repository, workgroup named | RA-06 |
| 12 | Auto-merge of one pull request | clear table | pull request | RA-06, RA-10 |
| 13 | Release requests, approvals and exceptions | clear tables | repository | RA-06, RA-09 |
| 14 | Start of checks | clear table | repository, workgroup named | RA-06 |
| 15 | Watched repositories | sealed table | retired | RA-06, RA-10 |
| 16 | Deploy targets | sealed table | organization, release per workgroup | RA-09, RA-10 |
| 17 | Pull request records outside the core list | clear table | repository | RA-06 |
| 18 | Repository keyed by name | clear tables | repository record | RA-01, RA-06, RA-10 |
| 19 | Responsible task of a pull request | clear column | pull request | RA-06 |
| 20 | Links of pull requests | sealed table | workgroup, assigned repositories only | RA-06 |
| 21 | Pull requests of a milestone | clear table | workgroup, counted once | RA-07 |
| 22 | Review claims, notes, to-dos, repairs | mixed tables | claim: repository, the rest: workgroup | RA-06, RA-07 |
| 23 | Release of the organization's GitHub record | clear table | workgroup | RA-05 |
| 24 | Default GitHub identity | clear table | workgroup | RA-05 |
| 25 | Release of a person's own GitHub account | sealed credential | workgroup, assigned repositories only | RA-05, RA-06, RA-08, RA-12 |
| 26 | GitHub App of the organization | sealed and clear | organization | RA-05, RA-06, RA-11, RA-12 |
| 27 | Whether the hub leads pull requests | clear table | workgroup | none |
| 28 | Agent default | clear table | workgroup | none |
| 29 | Fixed place of a repository in the controller of checks | file on a device | repository | RA-06 |
| 30 | Repository lists that ship with the code | versioned files | organization or platform | RA-01 |

### One table for the rules of a repository

Items 2 to 6 and 8 go into one row per record in `hub.org_repository_rule`.
The hub reads the row in the statement that decides, so no copy and no publication is needed.

Section 2.10 of the specification defines the table; this list only says which item goes into which column.

| Item | Column |
|---|---|
| 2 | `protected_branches` |
| 3 | `pr_draft_default` |
| 4 | `unsigned_commits` |
| 5 | `passed_verdicts`, `verdict_profile`, `checks_green`, `github_approvals`, `separate_duties` |
| 6 | `fixed_task_id` |
| 8 | `auto_merge`, `merge_identity_id` |

- An admin of the organization sets a rule, no session does.
  Today any person with `wg:write` publishes items 1 to 6.
- `hub.core_merge_rule` (`M/20261227090552_core_merge_rule.sql:21`) is the precedent: a rule per organization, repository and base branch, set by an admin with `PUT /v1/orgs/{org}/merge-rules`.
  It is no item of this list, because it never was per workgroup; only its key changes from the name to the record (item 18).
- A record without a row in force has the defaults of section 2.10, which are today's.

### Which value is strict

At the cutover several workgroups may bring different values for one repository.
The strictest value wins, and the proposal names every difference.

| Rule | Strictest | Merged value |
|---|---|---|
| `protected_branches` | more patterns | union of all patterns |
| `pr_draft_default` | `true` | `true` when one says so |
| `unsigned_commits` | `false` | `false` when one says so |
| `passed_verdicts` | larger number | maximum |
| `github_approvals` | larger number | maximum |
| `checks_green` | `true` | `true` when one says so |
| `separate_duties` | `true` | `true` when one says so |
| `auto_merge` | `false` | `false` when one says so |
| `verdict_profile` | no order | admin chooses |
| `fixed_task_id` | no order | admin chooses |
| `merge_identity_id` | no order | admin chooses |
| merge grants, merge orders | permissions, no order | every open row is kept |

- **A stricter value can hold merges.**
  The hub's merge executor refuses every merge while `passed_verdicts` is above 0 (`merge_verdicts_unread`) or `separate_duties` is on (`separate_duties_unread`), because it cannot judge either (`H/mergepolicy/constraints.py:140-145`).
  Carrying such a value into a repository that another workgroup merges freely today stops the hub's merges there.
  The proposal therefore marks these two rules as "the hub stops merging" (`stops_merging`), and does not only show a different value.
- **A union can exceed the bound.**
  Two lists of up to 100 patterns can make 200.
  Nothing is cut off: the rule is undecided, and until an admin shortens it every branch of the repository counts as protected.
- **No order means no guess.**
  Different values leave the rule empty and name it in `undecided`.
  `verdict_profile` needs a choice only where `passed_verdicts` is above 0.
- **The cutover waits for the admins.**
  RA-05 is released only when every contributing workgroup has current and undisputed constraints or an admin set the rules, and no proposed repository has an undecided rule or a stop of merges that no admin has set (section 10.2 of the specification).
  Should an empty rule come into force all the same, it is safe: without a merge account nothing merges by itself, without a fixed task the controller refuses, and a merge that needs verdicts of an unnamed profile is refused.

### Items 1 to 7: the settings of the workgroup

All seven keys of the event `settings.workgroup` are about repositories (`contracts/events/objects.json:1339-1416`).
After the cutover the event has nothing left to hold.

Common to all of them today:

- **Where.**
  The event is one row of `hub.event`, sealed with the workgroup key.
  The newest event of the workgroup holds.
- **Who writes.**
  Any person with `wg:write` in the workgroup, never a device or a session (`H/log/events.py:159`).
  The web writes it in `web/src/core/wg-settings/settings.ts:439-477`, the command line in `src/agent_platform/wgsettings.py:209-227`.
- **Who reads.**
  The runner opens it and keeps it as `runner.workgroup_settings` (`R/operations/settings.py:182` and `:209`).
  An event that no longer opens allows no repository.
- **Who enforces.**
  The runner, except where item 7 gives the hub a copy.

#### 1. The list of allowed repositories

- **Today.**
  Field `repositories`, at most 500 names (`contracts/events/objects.json:1342`).
  Commands `agent-platform repos list|allow|disallow --wg`.
- **Enforced by the runner only.**
  - every operation with a field `repo` or `upstream`: `R/operations/checks.py:91` and `:1353`, refusal `repo_not_allowed`
  - rebase, watch, auto-merge and pull request outcomes: `R/github/rebase.py:150`, `R/github/watch.py:1165`, `R/github/automerge.py:481`, `R/contexts/outcomes.py:244`
  - `github.list_repositories` shows every repository the identity reaches, with a flag `allowed` (`R/github/repos.py`)
- **Does the description hold?**
  Yes: the list is sealed, only the device enforces it, and an empty list means every repository (`R/operations/settings.py:97-98`, [ADR-054](../adr/054-repository-list-optional.md)).
  One point goes beyond the description: the list is a setting of the workgroup and not of an admin, so everybody with `wg:write` there maintains it.
- **Target.**
  The assignment at organization level, and no rule: several workgroups with the same repository are no conflict.
- **Table.**
  `hub.workgroup_repository`, defined in section 2.5 of the specification.
  A workgroup has at most one active row per repository, and a removed assignment stays as a row.
- **Migration.**
  See "The cutover of the list" below.
- **At the cutover.**
  A workgroup whose list was empty holds one row per repository an admin confirmed from its proposal, and an empty set means nothing from then on.
- **After.**
  From RA-05 on the runner asks the hub before its first request to GitHub and does not read the sealed list any more, so an older, narrower list refuses no assigned repository.
  An older runner is refused, and the release of RA-05 waits until every active device (one that served a session in the last 7 days) has the new one (section 10.2 of the specification).
  RA-05 also ends the commands `repos allow` and `repos disallow` (`src/agent_platform/wgsettings.py:386-412`): they answer with an error that names `repos assign` and `repos request`, and `repos list` reads the assignments.
  The sealed list stays unchanged until RA-10 ends the field, and no revert reads it again (section 10.5 of the specification).
- **Package.**
  RA-02 for the table, RA-03 for the proposal, RA-05 for the decision and the end of the two commands, RA-10 for the end of the field.

#### 2. Protected branches

- **Today.**
  Field `protected_branches`, at most 100 patterns (`contracts/events/objects.json:1352`), with a clear copy in item 7.
- **Read by.**
  The runner for branch creation, commit, push, rebase, the head of a new pull request and workflow starts (`R/operations/checks.py:1063-1070` and `:1356`), and for merges (`R/github/merge.py:407`, `R/github/merge_base.py:576`).
  The hub for merges, there also without regard to case (`H/mergepolicy/constraints.py`).
- **Does the description hold?**
  Yes.
  The patterns have no repository today: one list holds for every repository of the workgroup.
- **Target and migration.**
  `hub.org_repository_rule.protected_branches`.
  Every repository of a workgroup receives the workgroup's patterns; several workgroups give the union.
- **Package.**
  RA-04.

#### 3. Pull requests start as draft

- **Today.**
  Field `pr_draft_default` (`contracts/events/objects.json:1362`), sealed, without a clear copy.
- **Read by.**
  `R/operations/checks.py:1328-1329` and `R/github/text_gate.py:348`.
- **Does the description hold?**
  Yes.
  The hub does not know the value at all today, so a client has to publish it for the proposal.
- **Target and migration.**
  `hub.org_repository_rule.pr_draft_default`; `true` is strict.
- **Package.**
  RA-04.

#### 4. Unsigned commits

- **Today.**
  Field `unsigned_commits` (`contracts/events/objects.json:1393`), sealed, without a clear copy.
- **Read by.**
  `R/github/commit.py:69`, `:211` and `:772`.
- **Does the description hold?**
  Yes, with the same gap as item 3.
- **Target and migration.**
  `hub.org_repository_rule.unsigned_commits`; `false` is strict.
- **Package.**
  RA-04.

#### 5. Merge criteria and separate duties

- **Today.**
  Fields `merge_criteria` (`contracts/events/objects.json:1365`) and `separate_duties` (`:1389`), with a clear copy in item 7.
- **Read by.**
  The runner in `R/github/merge.py:409` and `:704-721`, and the hub through item 7.
- **Does the description hold?**
  Yes.
  The hub reads the copy and cannot judge two of the five values (section "Which value is strict").
- **Target and migration.**
  The columns `passed_verdicts`, `verdict_profile`, `checks_green`, `github_approvals` and `separate_duties` of `hub.org_repository_rule`, by the order above.
- **Package.**
  RA-04.

#### 6. The fixed task of a repository

- **Today.**
  Field `fixed_tasks`, a map from a repository to a task ID, at most 500 entries (`contracts/events/objects.json:1397`, [ADR-670](../adr/670-fixed-task-in-the-workgroup-settings.md)).
- **Read by.**
  One consumer only: the platform browser of the controller of checks (`R/ci/area.py:1555-1572`).
- **Does the description hold?**
  Yes.
  Two workgroups with the same repository can name two different tasks today, and nothing notices it.
- **Target and migration.**
  `hub.org_repository_rule.fixed_task_id`.
  The task must belong to a workgroup the repository is assigned to; when that assignment ends, the hub empties the column.
  Two different tasks have no order: the admin chooses.
- **Package.**
  RA-04.

#### 7. The published merge constraints

- **Today.**
  `hub.wg_merge_constraints` (`M/20261219132049_wg_merge_constraints.sql:20-36`), one row per workgroup, clear.
  It holds items 2 and 5 only: `protected_branches text[]`, `passed_verdicts integer`, `verdict_profile text`, `checks_green boolean`, `github_approvals integer`, `separate_duties boolean`, and the event they come from.
- **Who writes.**
  `PUT /v1/workgroups/{wg}/merge-constraints` (`H/mergepolicy/routes.py:59`, `wg:write`, never a session).
  Only the author of the newest settings event sets the row; another person can only confirm it, and different values make the row disputed and stop merges (`H/mergepolicy/constraints.py:281-360`).
- **Read by.**
  The merge executor and its assessment, `H/merging/conditions.py:98-112`, and `H/coordinator/finish.py:69`.
- **Does the description hold?**
  Only in part.
  The table is described as a copy of the settings, but `repositories`, `pr_draft_default`, `unsigned_commits` and `fixed_tasks` are not in it.
- **Target.**
  The table ends: the hub holds the rules themselves.
- **Migration.**
  It is one source of RA-04, for items 2 and 5.
  A missing, stale or disputed row is no source: the rules it would give stay undecided, and the hub refuses its merges in the repository, for every workgroup that shares it.
  The publication, or an admin who sets the rules, ends that (section 2.10 of the specification).
  The cutover checks it again when it switches a workgroup over, and an assignment made meanwhile brings the constraints of its workgroup in.
- **After.**
  The table and its routes stay until RA-10 and decide nothing for a workgroup that is `done`.
  Until the last workgroup is `done`, they still count for a repository assigned after that (section 2.10 of the specification).
- **Package.**
  RA-04 reads it as a source, RA-05 ends its effect with the last `done`, RA-10 removes the routes.

### The cutover of the list

The hub cannot read item 1, so somebody who holds the workgroup key has to tell it.
Today's mechanism of item 7 is the model, and four of its properties need a change.

1. **Who may publish.**
   Item 7 accepts the values only from the author of the newest settings event.
   A workgroup whose author left could then never publish its list.
   `hub.wg_repository_list` accepts any person with `wg:write` and any admin who names exactly the newest event.
   Two people with different values make it disputed, as today, and the publication of an admin settles the dispute.
2. **When a client publishes.**
   Item 7 is published only right after a save.
   The proposal needs it without a save, so the web and the command line also publish when a person with the right opens the workgroup, and an admin's page publishes for every workgroup that is still missing.
   No device publishes.
3. **Unknown is a state of its own.**
   A list is empty, listed, unknown or disputed.
   A list nobody published is unknown: neither empty, which would open every repository, nor silently nothing, which would stop the workgroup's work.
   An admin may enter the list of such a workgroup by hand, and RA-05 waits until no list is unknown or disputed and every workgroup that is not archived has a confirmation by an admin, of any version (section 10.2 of the specification).
   A later change of the list, of the use or of the exclusions never requires a new confirmation.
   The cutover applies the newest confirmation of each workgroup, without what an admin excluded or removed later and without what the newest published list no longer names (section 10.3 of the specification).
   An empty list still names everything, so it takes nothing out.
   What is new since the confirmation is not assigned, only reported to the admins.
   A repository first used after the confirmation waits for an admin's release: from the cutover on the task is held with an access request.
   Use alone assigns nothing, and assignments admins made independently stay.
4. **An empty list is more than the reach of the App.**
   A workgroup with an empty list also works on repositories it reaches only through a person's own account (item 25), and the list of the organization's installations does not contain them.
   The proposal is therefore the union of the repositories the installations reach and the repositories the workgroup verifiably used.
   For a workgroup with a list the proposal is exactly that list, and use adds nothing.

The use is kept in `hub.workgroup_repository_use` (RA-02).
Its rows come from what the runners report with each operation from RA-02 on, for at least 14 days before the cutover, and once from the clear traces the hub already holds per workgroup:

| Table and column | Names |
|---|---|
| `hub.pr_link_pull.repo` | the repository of each pull request a task linked |
| `hub.pull_record_pull.repo` | pull requests outside the core list |
| `hub.core_pull_task.repo_id` | pull requests of the core list, through the task |
| `hub.ci_start.repo` | started checks |
| `hub.merge_request.repo`, `hub.merge_grant.repo` | merges and permissions to merge |
| `hub.auto_merge_order.repo` | standing merge orders |

- A clear name counts only with an ID of GitHub bound to its row (section 2.14 of the specification), because another repository may bear the name today or may have borne it then.
  Most of these rows have none, so they stay unresolved in the proposal, and what the runners report counts.
- `hub.operation` is no source for the past: its parameters are sealed, so a repository a task only read left no name at the hub before RA-02.
  A repository only a person's own account reaches and that no task used in the time of collection is missing from the proposal, and its first use after the cutover is held with an access request.
- `hub.installation_reach` (`M/20261222193000_pr_link_pull.sql:90-95`) is the only clear list of what the installations reach.
  It holds names without GitHub IDs, one row per organization, and the hub reads at most 1000 repositories (`MAX_INSTALLED`, `H/github_access.py`).
  RA-01 therefore reads the installations itself and stores the ID of each repository.
- The proposal is kept in `hub.repository_cutover_proposal`, one row per workgroup and name, with the reason of each entry and with what an admin took out (section 2.9 of the specification).
  The state of a workgroup's list and the counts of its entries are stored in `hub.repository_cutover_count`.
  What an admin confirmed is kept in `hub.repository_cutover_confirmation`, one row per confirmation; the newest one of a workgroup is the source of the cutover, which assigns nothing outside it.
  How far the cutover of a workgroup is, is kept in `hub.repository_cutover_state`.
- A name of a list without a record is not assigned, and the admins see it as unresolved.

### Items 8 to 14: merging, releasing and checks

#### 8. The auto-merge switch and the merge account

- **Today.**
  `hub.auto_merge_release` (`M/20261211124936_auto_merge.sql:26-33`): `wg_id` as primary key, `org_id`, `enabled boolean`, `identity_id uuid NULL`, clear.
  Without a row it is on and has no merge account (`H/automerge/store.py:2090`).
- **Who writes.**
  An admin with `PUT /v1/workgroups/{wg}/auto-merge` (`H/automerge/routes.py:64`).
- **Read by.**
  The auto-merge pass and the executor, which reads only the switch of the workgroup that asked (`H/merging/executor.py:191` and `:303`).
- **Does the description hold?**
  Yes, and the conflict exists already: with a pull request linked in two workgroups, "off" in one does not stop the automatic merge of the other.
  The merge account is only a condition: the hub merges with the token of the organization's App (`H/merging/github_writer.py:6-9`).
- **Target and migration.**
  `auto_merge` and `merge_identity_id` of `hub.org_repository_rule`.
  "Off" is strict.
  A repository whose workgroups name different accounts is a difference the admin settles.
- **After.**
  The route of the workgroup answers `409 moved` once the workgroup has an assignment and each of its repositories has a rule in force, which the cutover brings (section 8.2 of the specification).
- **Package.**
  RA-04, in force with RA-05; RA-10 ends the writes of `hub.auto_merge_release`.

#### 9. Merge orders

- **Today.**
  `hub.auto_merge_order` (`M/20261216200512_auto_merge_orders.sql:18-31`): workgroup, person, `repo text`, `base text`, `until timestamptz NULL`, clear.
- **Who writes.**
  An admin with `POST /v1/workgroups/{wg}/merge-orders` (`H/automerge/routes.py:133`).
- **Read by.**
  Auto-merge, only for links of the same workgroup (`H/automerge/orders.py:45-53`).
- **Does the description hold?**
  Yes.
  The order names person, repository and base already, so the workgroup adds nothing but a narrower effect.
- **Target.**
  The same table with `repository_id`; `wg_id` stays as the place of origin and no longer decides.
- **Migration.**
  Every open order is kept; one whose repository is not proven has no effect until an admin names it (item 18).
  An order that covered one workgroup's pull requests covers all pull requests of the repository afterwards, so the proposal lists each one with this widening, and an admin can end it.
  It has effect only while its person may write to the repository ("When a person may write").
- **Package.**
  RA-06.

#### 10. Merge grants

- **Today.**
  `hub.merge_grant` (`M/20261218170000_merge_requests.sql:19-38`): workgroup, person, `repo text`, `base text`, `release boolean`, `until`, clear.
  The repository was limited to a fixed list at first and is any name of the form `owner/name` since `M/20261219110644_merge_repo_scope.sql`.
- **Who writes.**
  An admin or a merge manager of the organization, no session (`H/merging/managers.py`, `require`); a member who is neither gets `not_merge_manager` (ADR-1660, amendment of 2026-12-29).
- **Read by.**
  Merge requests and the executor, only for a pull request linked to a task of the same workgroup (`H/merging/requests.py:200-205`, `H/merging/executor.py:295-315`).
- **Does the description hold?**
  Yes: the grant is per workgroup.
  The right to set one lies with every admin and with a merge manager.
- **Target.**
  The same table with `repository_id`; `wg_id` stays as the place of origin and no longer decides.
  The person needs the grant and must be allowed to write to the repository ("When a person may write"); reading it is not enough.
- **Migration.**
  Every open grant is kept, and grants of two workgroups with the same person, repository, base and `release` become one with the later end.
  A grant whose person may not write to the repository has no effect, and neither has one whose repository is not proven, until an admin names it (item 18).
  The proposal names each grant whose effect gets wider.
- **Package.**
  RA-06.

#### 11. Merge requests

- **Today.**
  `hub.merge_request`: `wg_id`, `repo text`, `number`, state, clear.
  One live request per organization, repository and number, and one running merge per base (`M/20261218170000_merge_requests.sql:78`).
  `person_act uuid NULL` (`M/20261228123000_person_acts.sql:93`) marks the merge request of a release that the person's own account merges or merged at GitHub.
  Such a request needs no merge grant, and the hub's executor never claims it (`H/merging/executor.py:158-163`).
- **Does the description hold?**
  The rows carry the workgroup, but uniqueness is per organization already, so two workgroups do not merge twice.
- **Target.**
  The request belongs to the repository and keeps the workgroup that asked.
  Its reader needs the reach of the repository, no longer the workgroup of the request.
  A person who asks for a merge must be allowed to write to the repository ("When a person may write"), whichever link the request was opened from.
  A merge an admin asks for in person needs no assignment.
  A request with `person_act` needs only the reach of its person.
  A merge a session asks for is judged for the workgroup of its task, and the task's owner needs the write right there, as today.
- **Migration.**
  A row gets `repository_id` by the proof of item 18; an open request without it merges nothing.
  The executor makes the same decision once more before it merges, so an assignment or a write access removed in between stops the merge.
- **Package.**
  RA-06.

#### 12. Auto-merge of one pull request

- **Today.**
  `hub.pr_link_auto_merge` and `hub.auto_merge_state` (`M/20261211124936_auto_merge.sql:36` and `:48`), both keyed by workgroup, epoch and tag of a link.
  "Off" on one link holds the pull request for the whole organization (`H/merging/requests.py:553-584`), and the state is computed once per link.
- **Does the description hold?**
  Yes: with two workgroups the same pull request has two settings and two states, and the first merge request wins.
- **Target.**
  One setting and one state per pull request in the new table `hub.repository_pull_merge`, keyed by `repository_id` and `number` (section 2.15 of the specification).
  A person who changes it must be allowed to write to the repository ("When a person may write"); switching it off stays allowed without the assignment, because it opens nothing.
- **Migration.**
  "Off" on any link becomes "off" of the pull request.
  "On" stays only when no link says "off".
  A link whose repository is not proven keeps today's row until it is, and its "off" holds meanwhile (item 18).
  Until RA-10 every change is also written to `hub.pr_link_auto_merge` of each live link, and a link made later takes over the "off" of its pull request.
- **Package.**
  RA-06; RA-10 ends the double writes.

#### 13. Release requests, approvals and exceptions

- **Today.**
  `hub.release_request`, `hub.release_approval`, `hub.release_approval_again` and `hub.release_exception` carry the workgroup (`M/20261219170459_release_approvals.sql:24-58`, `M/20261224102037_release_review.sql:60`, `M/20261224111936_release_page.sql:48`).
  `hub.release_fact` and `hub.release_overview` are per organization.
- **Who writes.**
  `POST /v1/workgroups/{wg}/release-approvals` (`H/release/routes.py:150`): `wg:write`, a release grant in this workgroup and a live production target in this workgroup (`H/release/approvals.py:557-574`).
  With the person's own act in the body (`act`) no release grant is needed; `wg:write` and the target are still required.
- **Does the description hold?**
  Only in part: the request names no repository.
  The whole release process serves one repository, a constant in the code (`H/release/text.py:36`).
- **Target.**
  `hub.release_request`, `hub.release_fact`, `hub.release_overview` and `hub.release_exception` get `repository_id`; approvals follow their request.
  The reach of the repository decides who sees them.
  Who may approve, and with which passkey, stays as it is; the deploy target follows item 16.
  The release grant follows item 10, so it has effect only while its person may write to the repository ("When a person may write").
  An approval with the person's own act needs the reach of the repository instead of the grant; `wg:write`, the target and the passkey stay its conditions.
- **Migration.**
  Every row receives the record of that one repository.
- **Package.**
  RA-06, and RA-09 for the target.

#### 14. The start of checks

- **Today.**
  `hub.ci_start` (`M/20261223180000_ci_start.sql:21-50`): `wg_id`, `repo text`, `number`, `head_sha`, checks and state, clear.
- **Who writes.**
  `POST /v1/workgroups/{wg}/ci-starts` (`H/cistart/routes.py:136`), and the hub itself for the workgroup of the responsible task (`H/cistart/jobs.py:60-98`).
- **Read by.**
  Only controllers on devices that are assigned to the same workgroup (`H/cistart/store.py:479-497`).
- **Does the description hold?**
  Yes.
  The duplicate check is per organization already.
  The effect is another one than a duplicate: a start of a workgroup whose devices run no controller is never taken.
- **Target.**
  The start belongs to the repository and keeps the workgroup that asked.
  That workgroup must have the assignment, and the person needs `wg:write` in it, as today; a start the hub makes without a workgroup needs at least one assignment.
  A controller takes the starts of the repositories it serves, on a device that serves the asking workgroup or the whole organization.
- **Migration.**
  None; open starts end normally.
- **Package.**
  RA-06.

### Items 15 to 22: repositories and their pull requests

#### 15. Watched repositories

- **Today.**
  `hub.repo_watch` (`M/20261212121117_repo_overview.sql:13-27`): the name is sealed with the workgroup key, at most 50 per organization, set by an admin.
- **Does the description hold?**
  No longer: nothing reads GitHub for these rows any more.
  The device's reader went with [ADR-1137](../adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md), so `hub.repo_snapshot`, `hub.repo_item` and `hub.repo_change` get no new rows, and two watches cause no double work.
- **Target.**
  Retired.
  Its place is taken by the organization's overview setting `hub.core_pull_overview.repos text[]` ([ADR-1516](../adr/1516-open-pull-request-overview-from-an-organization-setting.md)), which keeps its names and is resolved to records when it is read.
- **Migration.**
  None: the hub cannot open the names, and the rows stay as history.
- **Package.**
  RA-06 stops the writes, RA-10 removes the routes.

#### 16. Deploy targets

- **Today.**
  `hub.deploy_target` (`M/20261219165955_deploy_mailbox.sql:17-38`).
  Clear: `wg_id`, the keys of the deploying device, `ask uuid[]`, version, times.
  Sealed with the workgroup key: label, repository, environment, branch, target of the release gate and the reader's private key.
- **Who writes.**
  Any person with `wg:write` (`POST /v1/workgroups/{wg}/deploy-targets`, `H/deploy/routes.py:143`, `H/deploy/targets.py:249-276`).
- **Read by.**
  Readers of the workgroup, the deploying device by its signature (`H/deploy/routes.py:278`), and the release process, which requires a live target in the approver's workgroup.
- **Does the description hold?**
  Yes.
  The hub cannot see that two targets name the same repository, because the name is sealed.
- **Target.**
  A target belongs to the repository at the level of the organization, with an explicit release per workgroup.
  An assignment alone allows no rollout, and a release needs the assignment of the target's repository.
  From RA-09 on an admin creates a target and names its repository.
- **Table.**
  `hub.deploy_target` gets `repository_id`.
  A new table `hub.deploy_target_release` holds one sealed copy of the target per released workgroup (section 2.13 of the specification).
  Each copy is sealed with the key of its workgroup.
  No copy is ever sealed with the key of the organization, because every member of the organization holds that key.
- **Migration.**
  Every active target gets a release for its present workgroup with its present sealed body, which the hub can do without opening it.
  The hub cannot name the repository: an admin's client opens the body and sets `repository_id`.
  For a further workgroup an admin's client seals a copy with that workgroup's key, and seals it again after a change of the target or a rotation of that key.
  Until its repository is named, a target works as before for its own workgroup.
  RA-10 waits until every active target is named, and from then on no rollout passes without the assignment.
- **At the cutover of RA-05.**
  Nothing changes for deploy targets; they move with RA-09.
- **Package.**
  RA-09, and RA-10 for the end of the unnamed targets.

#### 17. Pull request records outside the core list

- **Today.**
  `hub.pull_record_pull` (`M/20261223213000_pull_record_pull.sql:38-52`): unique per organization, repository and number, with one `wg_id` and one `task_id`.
  A newer registration overwrites both (`H/records/outside.py:52-63`).
- **Read by.**
  The merge path admits such a pull request only for the workgroup in the row (`H/merging/requests.py:209-213`).
- **Does the description hold?**
  It was not described; it is an addition of this inventory.
  With two workgroups the last push decides who may merge.
- **Target.**
  `wg_id` stops deciding, and who may merge is decided as in item 11.
  The row names the repository by `repository_id`.
- **Package.**
  RA-06.

#### 18. A repository keyed by its name

- **Today.**
  These places hold the repository as text and lose it when it is renamed at GitHub:
  - `hub.merge_grant`, `hub.merge_request`, `hub.merge_operation`, `hub.auto_merge_order`, `hub.core_merge_rule`
  - `hub.pr_link_pull`, `hub.pull_record_pull`, `hub.ci_start`, `hub.workflow_run_request`, `hub.workflow_run_outside`, `hub.orchestrator_lead`
  - `hub.person_act` (`M/20261228123000_person_acts.sql:28-63`): one row per act of a person at GitHub, with `repo text`, number, branches, head and the conditions passed over
  - `hub.core_pull_overview`, `hub.installation_reach`, `hub.github_delivery_raw`
- **IDs that exist.**
  `hub.gh_repo` has GitHub's ID, but only from deliveries.
  `hub.core_repo.github_id bigint NULL` exists only for listed repositories, and the reader still matches by name (`H/pulls/sync.py:143-147`).
- **Target.**
  `hub.org_repository` with one row per organization and GitHub ID, and `hub.org_repository_name` for old and present names.
  The tables of the first three lines get `repository_id`, and so does `hub.core_repo`.
- **Migration.**
  RA-01 creates the records from the installations and joins `hub.core_repo`; RA-05 adds and fills the column of the other tables, and it decides from RA-06 on.
  A row gets a repository only by an ID of GitHub bound to the row itself or to an immutable object it refers to, never by its name, nor by number and head of a pull request (section 2.14 of the specification).
  `hub.core_repo.github_id` binds nothing, because every read overwrites it.
  The tables that refer to `hub.core_repo` get a column of their own in RA-01, empty for every older row.
  Only pure copies of GitHub (branches, pull requests, checks, review comments, lists, markers and rights) get it when a full read replaces them.
  Settings, records, orders, rules, acts and task links from before are never resolved by a later read.
  A row without such an ID keeps `repository_id` empty, grants nothing and is shown to admins only, who can name the repository or answer "none of these"; an "off" on it still holds in both cases.
  `hub.core_pull_overview` keeps its names, `hub.installation_reach` is replaced by the records in RA-10, and `hub.github_delivery_raw` is never changed after it is written.
- **Package.**
  RA-01, RA-05, RA-06 and RA-10.

#### 19. The responsible task of a pull request

- **Today.**
  `hub.core_pull_task` (`M/20261214110324_core_pulls.sql:187-205`) and `hub.core_pull.responsible_task uuid`.
- **Does the description hold?**
  No: `hub.core_pull_task` is not one task per pull request.
  It is a history to which rows are only added, with many tasks of any workgroup.
  The one task is derived from it without looking at the workgroup (`H/pulls/tasks.py:29-38`) and stored in `responsible_task`.
- **What hangs on it.**
  The workgroup of the responsible task decides who may switch auto-fix (`H/autofix/setting.py:53-63`), whose hub-leads setting holds (item 27) and for whom the hub starts checks (item 14).
- **Target.**
  Still one responsible task per pull request, chosen only among tasks of workgroups the repository is assigned to.
  When the assignment of its workgroup ends, the next linked task becomes responsible, or none.
- **Migration.**
  RA-06 computes the column once after the cutover.
- **Package.**
  RA-06.

#### 20. Links of pull requests

- **Today.**
  `hub.pr_link` (`M/0019_session_context.sql:47-55`), keyed by workgroup, epoch and tag, with a sealed body.
  `hub.pr_link_watch`, `hub.pr_link_notice`, `hub.pr_involvement` and `hub.pr_link_outcome_*` follow the same key.
  `hub.pr_link_pull` adds repository and number in the clear.
- **Does the description hold?**
  Yes.
  The tag is computed with a key of the workgroup, so the same pull request has a different tag in each workgroup, and the hub joins them only through `hub.pr_link_pull`.
- **Target.**
  Stays with the workgroup, for assigned repositories only.
  A link is a statement of a task about its own work, and a reader sees only the links of workgroups they read.
- **Migration.**
  None.
  A link of a repository that is not assigned stays, is not refreshed, and is shown to the workgroup as "not released".
- **Package.**
  RA-06.

#### 21. Pull requests of a milestone

- **Today.**
  `hub.milestone_pr` names a link, so a pull request linked in two workgroups counts twice in a milestone of the organization.
  Pull requests of workgroups the reader cannot read are hidden and still counted.
- **Does the description hold?**
  It was not described; it is an addition of this inventory.
- **Target.**
  The milestone stays where it is.
  Its figures and its shown state count each pull request once and only within the reader's reach, so two readers can see different ones.
  A pull request outside the reach is neither shown nor counted.
  The hub stores both per reach set in `hub.milestone_reach`; the recorded transition over all rows stays one fact, which only admins see (section 2.17 of the specification).
  This changes [ADR-1049](../adr/1049-milestones.md) section 5, by which hidden rows are counted and the state is the same for every reader; ADR-3765 amends it.
- **Package.**
  RA-07.

#### 22. Review claims, notes, to-dos and repairs

- **Today.**
  - An open `hub.review_claim` is unique per workgroup, tag, head, run, result and model (`M/20261219191839_review_claim_model.sql:35`), so two workgroups can review the same head at once.
  - `hub.pull_note` shows its facts to every member and seals its text for the author's workgroup (`H/records/notes.py:4-31`).
  - `hub.task_todo_item` belongs to a task and names the repository.
  - `hub.pr_fix*` is one per pull request and has no conflict.
  - `hub.pull_record` is unique per repository, number, head and run for the whole organization, so the first review counts for all.
- **Does the description hold?**
  They were not described; they are additions of this inventory.
- **Target.**
  Notes and to-dos stay with their workgroup, for assigned repositories only.
  The review claim gets `repository_id` and `number` (section 2.14 of the specification), and they replace workgroup and tag in the unique index of open claims.
  Everything else of the index stays: `head`, `run`, `defects`, `blocks_merge` and `model`.
  `model` must stay, because a Review 2 of another model is owed and no repetition (`H/operations/reviews.py:392`, [ADR-1145](../adr/1145-one-review-comment-per-head.md), addendum of 2026-12-19).
- **Migration.**
  Live claims get both columns; where two workgroups hold a claim with the same result, only the older one gets them, and both keep holding in their workgroup.
- **Package.**
  RA-06 for the claim and the work on repairs, RA-07 for the views of notes, to-dos and records.

### Items 23 to 30: identities, defaults and files

#### 23. The release of the organization's GitHub record

- **Today.**
  `hub.github_enablement` (`M/0060_github_enablement.sql:13-20`): `identity_id` and `wg_id` as primary key, clear.
  An admin sets it with `PUT /v1/github-identities/{id}/workgroups` (`H/github/routes.py:326`).
- **Does the description hold?**
  Yes: it multiplies per workgroup.
  It names no repository, and with the assignment in force it gives none.
- **Target.**
  Stays with the workgroup.
  It says with which account the workgroup works, and ADR-3765 section 8 keeps it.
  The access decision is a second condition after it.
- **Package.**
  RA-05 adds the second condition; the table does not change.

#### 24. The default GitHub identity

- **Today.**
  `hub.github_default` (`M/0022_github_identities.sql:30-37`) with the scope `org` or `wg`; a person with `wg:write` sets the one of the workgroup (`H/github/identities.py:394-407`).
- **Does the description hold?**
  Yes, for the same reason as item 23.
- **Target.**
  Stays as it is.
  Two workgroups may act with different accounts in one repository, and that is no conflict: each action has one actor.
- **Package.**
  RA-05 without a change of the table.

#### 25. The release of a person's own GitHub account

- **Today.**
  The list of workgroups is sealed in the person's credential (`use.wgs`, at most 50, `contracts/credentials/github.json`), and the runner checks it (`R/credentials/acting.py:485-489`).
  No clear table exists, so the hub does not know which account a workgroup may use ([ADR-628](../adr/628-github-identity-of-the-task-owner.md)).
  `hub.github_account` (`M/20261228123000_person_acts.sql:68-73`) holds one account number per person in the clear, for the person's own acts only, and names no workgroup and no repository.
  For such an act the central executor opens the account without looking at the list of workgroups (`R/credentials/acting.py:128-136`).
- **Does the description hold?**
  Only in part: it is no table of the hub, and no admin sees it.
- **Target.**
  Stays with the person and the workgroup; the assignment limits the repositories.
  A person's account can reach repositories the organization's App does not reach.
  Such a repository needs a record too, with the source `account`.
  After an admin has released its name, the hub reads the ID in the background, never a device; for a repository the hub cannot see, the admin enters the ID.
  From RA-12 on the central executor reads it with the identity of the person who asked (section 7.3 of the specification).
  With the ID the hub makes record and assignment.
  A person's own act belongs to no workgroup, so the reach of the person limits it, and the hub decides that before the order and again before the write (exit 31).
  The token of such an account cannot be narrowed by the platform; the runner sends it only for a repository the hub allowed, and never to try public content.
- **Migration.**
  See "The cutover of the list", point 4.
- **Package.**
  RA-08 for the request, RA-05 for the decision, RA-06 for a person's own act, RA-12 for the read by the central executor.

#### 26. The GitHub App of the organization

- **Today.**
  `hub.github_app` (`M/0080_github_app.sql:11-17`) is per organization already.
  The hub mints tokens after checking the organization and its installations, and never the workgroup (`H/dfx_app/provider.py:924-1036`, `H/github_access.py:529-629`).
- **Does the description hold?**
  Yes for the level.
  One fact changes the work: a runner opens the sealed App record too and mints tokens itself (`R/github/app.py`).
  Two further places use tokens for a whole installation: the hub's reader App (`H/pulls/github_app.py`) and the controller of checks (`R/ci/github.py`).
- **A reader that takes rights from GitHub.**
  The job `personacts.rights` reads the collaborators of the coordinated repositories with the reader App every 120 seconds (`H/personacts/jobs.py:51-85`, `H/personacts/rights.py:120-163`).
  It keeps the role of each named account in `hub.github_right`, keyed by `hub.core_repo` and account (`M/20261228123000_person_acts.sql:79-86`).
  The role decides only which own acts the platform offers and takes from a person.
  It is a right derived from GitHub, so it never gives reach and never replaces an assignment.
- **A reader of every repository the installation reaches.**
  The jobs `pulls.covered_read` and `pulls.lives` (the times of the pull requests for the chart, ADR-1516 section 17) take their client from `covered_client_for` (`H/github_access.py`), with a token of exactly the read permissions ([ADR-4518](../adr/4518-the-pull-requests-page-covers-every-repository-of-every-webhook-owner.md)).
  It works for the organization and no workgroup, and what it reads is only shown, so it never gives reach either.
- **Target.**
  Stays at the organization, in four steps:
  - RA-05: the runner asks the hub before its first request to GitHub, and mints only for the repository ID of the decision.
    This binds every device that runs the platform's runner.
    The hub's provider decides in the transaction of the order.
  - RA-06: the hub's own App client decides first when it works for a workgroup (`H/github_access.py`).
  - RA-11: the reader App, also in the job `personacts.rights`, and the controller of checks get tokens for the one repository they work on.
  - RA-12: devices mint no tokens any more, and the decision is made at the source of the token, after packages P4 to P6 of [ADR-538](../adr/538-a-runner-is-only-hardware.md).
- **Until RA-12.**
  A device holds the App's key; section 6 of the [threat model](threat-model.md) says what follows from that.
- **Package.**
  RA-05, RA-06, RA-11 and RA-12.

#### 27. Whether the hub leads pull requests

- **Today.**
  `hub.wg_hub_leads` (`M/20261228084800_wg_hub_leads.sql:15-24`), one row per workgroup, off without a row, set by an admin.
- **Does the description hold?**
  Yes: it is per workgroup.
  It causes no conflict, because a pull request has one responsible task and that task has one workgroup (item 19).
- **Target.**
  Stays with the workgroup.
  The level was ordered on 2026-12-28 ([ADR-1417](../adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), last addendum), and it says how tasks work, not who reaches a repository.
- **Effect to know.**
  When the responsible task changes to another workgroup, the pull request may change between led and not led.
- **Package.**
  None.

#### 28. The agent default

- **Today.**
  `hub.wg_agent_default` (`M/20261212110500`, lines 54-69): program, provider, kind of access and model, set with `PUT /v1/workgroups/{wg}/agent-default` (`H/workgroups/routes.py:109`).
- **Does the description hold?**
  It multiplies with the number of workgroups, and it has nothing to do with a repository.
- **Target.**
  Stays with the workgroup.
- **Package.**
  None.

#### 29. The fixed place of a repository in the controller of checks

- **Today.**
  A file on the device of the controller names for each repository one organization, one workgroup, one task and one session (`R/ci/repos.py`).
  A repository named twice is refused.
- **Does the description hold?**
  It was not described; it is an addition of this inventory.
- **Target.**
  The place comes from the repository's fixed task (item 6), whose workgroup must have the assignment.
- **Migration.**
  The operator's file stays valid until the hub delivers the same facts; a difference is reported, and the hub's value holds.
- **Package.**
  RA-06.

#### 30. Repository lists that ship with the code

- **Today.**
  `H/pulls/core_repos.json`, `H/measuring/repositories.json`, `R/github/approval-policy.json` with its hub twin `H/automerge/rules/policy.py`, and `.github/auto-merge.json`.
- **Does the description hold?**
  They were not described.
  None of them is per workgroup, and none multiplies.
- **Target.**
  They stay with the platform or the organization.
  A list decides what the hub reads or measures, never who sees it.
  `core_repos.json` names private repositories only by an alias, and the records of RA-01 hold the real names in the database only.
- **Package.**
  RA-01 joins the list with the records.

### Examined and not moved

- `hub.merge_freeze`, `hub.merge_manager`, `hub.core_pull_overview`, `hub.github_app`: at the organization already.
- `hub.merge_obligation`: unique per workgroup and tag, and also per repository and number, so the first one wins and nothing doubles.
- `hub.measuring_run`, `hub.workflow_run_request`, `hub.workflow_run_outside`: per organization and repository; only who sees them changes (Part 3).
- `hub.merge_operation`: the history of the merge path, to which rows are only added; it follows item 11.
- `hub.release_canary`, `hub.release_review_run`: part of the release process; they follow item 13.
- `hub.attention_org_total`, `hub.attention_org_due`: per person, how many open tasks of a situation each organization has, among them those that wait for a merge; the filter of Part 3 comes before the count.
- `hub.attention_org_day`, `hub.attention_org_done`, `hub.attention_org_done_due`: per person and start of a day, how many tasks of each organization were closed since; the filter of Part 3 comes before the count.
- `hub.pr_task_part`, `hub.pr_part_total`: which tasks took part in a pull request the hub knows only by its tag, and how many; they follow `hub.pr_involvement`.
- `hub.pr_same_tag`, `hub.pr_same_part`, `hub.pr_same_total`: which tags of a workgroup are one pull request, and the same tasks and number for all of them; they follow `hub.pr_involvement`.
- `hub.release_total`, `hub.release_total_due`: per person, how many of the person's organizations keep a release and how many of the person's grants hold for it; the filter of Part 3 comes before the count.
- `hub.core_pull_next`, since #4386 `hub.core_pull_shown`: the next step of a pull request, computed by the hub; the column `wgs` hides details from readers of other workgroups, and the filter of Part 3 comes before it.
- `hub.core_pull_merge_after` (ADR-1153): by which level Review 2 follows the merge of a pull request, worked out by the hub; the filter of Part 3 comes before it.
- `hub.core_pull_wait` (#4684): what the next step of an own open pull request waits for and since when, worked out by the hub for its guard; no route shows it.
- `hub.core_pull_shown`, `hub.core_pull_counted`, `hub.core_repo_worked`, `hub.core_pull_figure`, `hub.core_pull_open_slot`, `hub.core_pull_open_point`, `hub.core_pull_open_window` (#4386): what the page of the open pull requests shows, worked out by the hub from rows examined here.
  Their scopes are the setting, a workgroup and a person in it; the figures per reach of Part 3 become one more scope.
- `hub.core_pull_person_figure` (#4725): the figures of the same page per responsible person, already per reach, here the workgroups a member reads; the repositories of Part 3 become a second part of that reach.
- `hub.pull_life`, `hub.pull_life_repo`, `hub.pull_course`, `hub.pull_course_line` (#4735): when the pull requests of the repositories that page counts were open, and its chart over time per the same reach; Part 3 changes that reach alone.
- `hub.covered_repo`, `hub.covered_pull`, `hub.covered_cursor` ([ADR-4518](../adr/4518-the-pull-requests-page-covers-every-repository-of-every-webhook-owner.md)): per organization and repository, for display only.
  Every member of the organization sees their names and titles until the filter of Part 3 applies to them as to the core repositories.
  Since [ADR-4675](../adr/4675-the-hub-keeps-the-state-of-every-pull-request-the-platform-created.md) they also hold the pull requests the platform created in any further repository, whose name every member sees with the reason why the hub cannot read it.
- `hub.covered_pull_shown` (ADR-4518): what the page shows of these pull requests, worked out by the hub as `hub.core_pull_shown`; the filter of Part 3 comes before it.
- `hub.core_branch_head`, `hub.core_branch_red`, `hub.core_branch_red_cause` ([ADR-4679](../adr/4679-the-hub-names-a-red-branch-with-its-cause.md)): bound to a listed branch of a core repository, for display only; they follow `hub.core_branch`.
- `hub.core_branch_repair`, `hub.core_branch_repair_order` ([ADR-4983](../adr/4983-the-hub-orders-the-repair-of-a-red-branch.md)): bound to a cause of such a branch and to the task that repairs it; they follow `hub.core_branch`.
- `hub.core_branch_repair_owner` (ADR-4983): a setting per core repository; the named owner needs the right to write in its workgroup each time the hub creates a task.
- `hub.core_branch_notice` ([ADR-4979](../adr/4979-the-responsible-people-hear-once-of-a-red-branch.md)): one row per red phase and side with the people told; its rows in `hub.notification` name the repository and the branch.
  They go to admins of the organization and to people whose task is responsible for a pull request of that repository.
- `hub.core_branch_rule` (ADR-4679): a rule per repository by its name, for one organization or, without one, for every organization that lists the repository.
- `hub.moved_target_event`: a report of one session about its own task, with the IDs of pull requests.
- `hub.person_act`, `hub.github_right`: per organization and repository, not per workgroup; items 18 and 26 say what changes.
- `hub.github_account`: per person, without a repository (item 25).
- `hub.vault_item`, `hub.monitor`, `hub.event`, `hub.task`: a column looks like a repository or a number of a pull request and is none.
- The sealed list of repositories in a person's `orchestrator_repositories` (`src/agent_platform/mission.py`): a note of that person which decides nothing.

A scan of all 472 tables of the hub found 27 with both a workgroup and a column that looks like a repository, a pull request, a branch or a check.
All are in the list above or in this section.

## Part 2: what stays with the workgroup, and why

### What stays

- **Members and their rights.**
  `hub.wg_access` and `hub.wg_device` (`M/0001_hub.sql:225-242`), written from signed entries of the membership log that only an admin can add (`H/log/verify.py:613-626`).
  Reason: the group of people is what a workgroup is, and the assignment of a repository points at it ([ADR-058](../adr/058-admins-read-every-workgroup.md)).
- **Keys.**
  `hub.scope_epoch`, `hub.key_wrap` and `hub.scope_head` (`M/0001_hub.sql:252-280`); removing a member rotates the key (`H/log/rotation.py:3-34`).
  Reason: the key seals what the members share, and a key per repository could not seal a task that touches two.
- **Tasks and their contents.**
  `hub.task.wg_id`, `hub.event`, `hub.attachment_object` and `hub.context_object`.
  Reason: a task may touch several repositories, so it belongs to none, and its contents are readable by whoever holds the workgroup key.
  No code changes the workgroup of a task, and a subtask has the workgroup of its parent (`M/20261212172315`, lines 141-143).
- **The session VM.**
  `hub.vm.wg_id`; a VM never serves two workgroups (`H/scheduler/sessionvms.py:3-6`, `R/vm/lifecycle.py:64-66`, [ADR-075](../adr/075-resource-choice.md)).
  Reason: checked-out repositories and opened keys lie in it, so sharing it would undo the assignment.
- **Production data.**
  The credential `dfx_debug` names its workgroups in a sealed list ([ADR-110](../adr/110-dfx-debug-queries-by-the-platform.md)).
  Reason: it releases customer data to people, and no repository implies it.
- **Production logs.**
  `hub.logs_release`, set by an admin (`H/loki/release.py`, [ADR-775](../adr/775-production-logs-through-the-hub.md)), for the same reason.
- **Mailboxes.**
  `hub.mailbox_use.wgs` (`M/0040_mailboxes.sql`, [ADR-099](../adr/099-mailboxes-read-by-the-platform.md)): a person releases their mail to people.
- **Vault.**
  `hub.vault_item.policy_wgs` (`H/vault/store.py:314-325`, [ADR-101](../adr/101-agent-vault.md)): the owner of a secret chooses the group.
- **Host bridge.**
  The release of a person's own device works only in a workgroup of a private organization whose one writer is that person (`H/hostbridge/service.py:760-770`).
  Reason: whoever writes there acts on the person's own computer.
- **Support.**
  `hub.support_release` (`M/0038_support.sql:21-36`, [ADR-096](../adr/096-support-release.md)) opens one workgroup to support persons, and ending it rotates the key.
  Reason: the release hands out the workgroup key.
- **Whiteboard.**
  Sealed per workgroup or organization (`M/0001_hub.sql:465-482`), for the reason of the tasks.
- **Milestones.**
  `hub.milestone.wg_id`, empty for the organization ([ADR-1049](../adr/1049-milestones.md)): they plan the work of people, and only their figures touch pull requests (item 21).
- **Reports.**
  The tables `hub.report_*` hold IDs and numbers of tasks ([ADR-906](../adr/906-work-management.md)).
- **Costs.**
  Balance and budget belong to the organization (`H/usage/budget.py:1-15`); the workgroup on a charge only says where it arose.
  A charge follows its task, and a task belongs to no single repository.
- **Rules, skills, profiles and defaults.**
  The rules of a workgroup ([ADR-478](../adr/478-harness-rules-on-four-levels.md)), its choice of skills ([ADR-433](../adr/433-organization-skill-sets.md)), its rights profiles ([ADR-094](../adr/094-rights-profiles-and-agent-roles.md)), its size of the session VM and its agent default.
  Reason: they say how people work, and give access to no repository.
- **The release of GitHub identities, and whether the hub leads.**
  Items 23, 24, 25 and 27, with their reasons there.

### What many small workgroups cost

- **Session VMs.**
  Two workgroups never share a VM, so ten workgroups with one running session each need ten VMs where one workgroup needs one.
  A default VM has 4 cores, 8 GiB of memory and up to 60 GiB of disk (`H/vm_size.py:8-11` and `:56-59`).
  A workgroup without a running session costs no memory: the VM starts on demand and stops after 30 idle minutes (`M/20261221211500_device_decision.sql:34`), but its disk stays on the device.
  The number is not one VM per workgroup: a workgroup under load has several.
- **Capacity.**
  No rule bounds the number of VMs of a workgroup or an organization; measured memory and disk do, with a reserve (`H/scheduler/diskroom.py`).
  Badly filled small VMs therefore reach that bound with fewer sessions.
- **Work VMs and test runs.**
  Unchanged: they are bounded per device, not per workgroup.
- **A booked Mac.**
  One live booking per workgroup, for at least 24 hours (`M/20261214091252_mac_booking.sql:41`, `H/billing/mac.py:58`), and it is passed on only inside the workgroup (`H/macbooking/store.py:14-20`).
  Two workgroups that need a Mac on one day pay twice the minimum.
- **Subscriptions and model accesses.**
  They belong to a person or the organization and are released to organizations, so more workgroups buy no more of them.
  Their keys are wrapped for the devices of each workgroup, which is work of the hub and no cost (`H/log/wraps.py:4-7`).
- **Work with keys.**
  Removing a person from the organization rotates the key of every workgroup they were in and that of the organization.
- **GitHub's limits.**
  They count per identity, so workgroups change nothing.
- **What people notice.**
  A task cannot move to another workgroup, and a whiteboard or a milestone of one workgroup is not visible in another.
- **Bounds that become reachable.**

| Bound | Value | Where |
|---|---|---|
| workgroups in one list of tasks | 100 | `H/tasks/routes.py:828` |
| rows of the counts by status, cut above | 1000 | `H/tasks/kept.py:1598`, `:1617` |
| rows of a report, refused above | 2000 | `H/reports/view.py:97-99` |
| workgroups in the check of a workflow start | 20 | `H/workflowruns/target.py:51` |
| workgroups of a person's own GitHub account | 50 | `contracts/credentials/github.json` |

### The default workgroup

- Every active member of the organization has write access to it, and nobody can be taken out of it (`H/log/state.py:212-220`, `H/log/verify.py:383-394`).
- A repository assigned to it is therefore open to every member, now and later, for reading and for writing.
- The cutover restores today's reach, so a private repository with sensitive content stays open to the whole organization as long as it is assigned there.
  The protection starts when an admin takes it out and assigns it to a smaller workgroup.
  The proposal says so beside every private repository of the default workgroup.
- Audit rows about all coordinated repositories are booked to the default workgroup (`pr.parity`, `H/prflow/parity_store.py:98-101`), so every member reads them (Part 3, exit 1).

## Part 3: every place where repository data leaves the hub

### How the routes were found

- All declarations of the hub's router were read, and the contract lists 620 endpoints (`contracts/api/INDEX.json`).
- The declared right of a route is only a label.
  The check is in the handler (`H/http/routing.py:3-5`, `H/orgs/rights.py`).
- The tables name every route that reveals a repository, a pull request, a branch, a check or a finding, and every route whose answer or count tells that one exists.
- The answer of every endpoint in the contract was compared with the tables by its fields for repositories, pull requests, branches, commits, checks and reviews.
- Paths are written without `/v1`; `{pull}` stands for `{owner}/{name}/{number}`.
  A route with `GET` also answers `HEAD`.

### The filters

The reader is the person, or for a session the workgroup of its task, also when the task's owner is an admin.

- **Row.**
  The answer holds only rows whose repository is in the reader's reach.
  A single object outside the reach gets the same answer as an unknown one, `404 not_found`, also when a write is refused.
- **Count.**
  Every shown count, total and chart covers only the reader's reach.
  The hub computes it in the background for each reach set, when the data or the reach changes, and stores it (`hub.reach_figure`, `hub.milestone_reach`, `hub.core_pull_open_day`).
  A request reads the stored value and adds up nothing ([E-101](../KONZEPT.md#e-101)).
  While the reader's reach has an older revision than the organization, the value is withheld as "being updated" (section 2.17 of the specification).
- **Task.**
  The row belongs to a task and stays visible to the readers of its workgroup.
  Facts about a pull request in it are shown only while its repository is assigned to the workgroup of the task.
  A link the task itself made keeps its number and the state "not released" (item 20).
- **Device.**
  A device gets only repositories in the reach of the workgroups it is assigned to.
  An answer for a session is bound by the reach of the session's task.
- **Platform.**
  The route serves the operator of the platform or a platform device.
  It keeps its right, and names of repositories are left out where the caller is no admin of the organization.

The filter of rows is applied inside the statement that reads, never on the finished page; it uses the prepared reach while that is current, and the live assignments otherwise (section 3.3 of the specification).
Otherwise the length of a page or its cursor tells how much was left out.
Each filtered statement stays within its maximum ([ADR-4525](../adr/4525-every-endpoint-has-its-own-maximum-response-time.md)).

### Read routes with `org:member`, open to the whole organization today

These routes are built for an organization whose members all see the same pull requests ([ADR-1137](../adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 8).
RA-07 gives all of them the filter of the reach.

| Route | Handler in `H/` | Reveals | Filter |
|---|---|---|---|
| `GET /orgs/{org}/pulls/summary` | `pulls/routes.py:228` | repositories, private or not, branches, counts | Row, Count |
| `GET /orgs/{org}/pulls` | `pulls/routes.py:256` | titles, authors, branches, checks, reviews, task of any workgroup | Row, Task, Count |
| `GET /orgs/{org}/pulls/changes` | `pulls/routes.py:309` | feed of changes with repository and number | Row |
| `GET /orgs/{org}/pulls/ignores` | `pulls/routes.py:333` | own ignored pull requests with title | Row |
| `GET /orgs/{org}/pulls/open-counts` | `pulls/routes.py:397` | open pull requests per repository | Row, Count |
| `GET /orgs/{org}/pulls/open-list` | `pulls/routes.py:431` | number, title, author, base | Row, Count |
| `GET /orgs/{org}/pulls/open-all` | `pulls/routes.py:462` | every open pull request with task and workgroup ID | Row, Task |
| `GET /orgs/{org}/pulls/open-history` | `pulls/routes.py:510` | daily counts of the organization | Count |
| `GET /orgs/{org}/pulls/states` | `pulls/routes.py:561` | titles, authors, branches, checks, reviews, task of a readable workgroup | Row, Task |
| `GET /orgs/{org}/pull-overview` | `pulls/routes.py:543` | list of repositories in the setting | Row |
| `GET /orgs/{org}/github/{owner}` | `pulls/routes.py:579` | repositories of an owner, counts, lists of tests | Row, Count |
| `GET /orgs/{org}/github/{owner}/entries` | `pulls/routes.py:599` | rows per repository and branch, number of the task | Row, Task |
| `GET /orgs/{org}/pulls/{pull}` | `pulls/routes.py:637` | the whole pull request, checks and reviews | Row |
| `GET /orgs/{org}/pulls/auto-fix` | `autofix/routes.py:81` | state of auto-fix, and that the pull request exists | Row |
| `GET /orgs/{org}/person-acts` | `personacts/routes.py:53` | state, branches and open conditions of a pull request, who acted | Row |
| `GET /orgs/{org}/pulls/{pull}/todos` | `records/routes.py:244` | to-dos with task ID | Row, Task |
| `GET /orgs/{org}/pulls/{pull}/records` | `records/routes.py:408` | head, reviews, models, GitHub login, session ID | Row, Task |
| `GET /orgs/{org}/records/{record}/findings` | `records/routes.py:459` | texts of review findings | Row |
| `GET /orgs/{org}/repairs/{owner}/{name}` | `records/routes.py:524` | open repairs with numbers | Row, Task |
| `GET /orgs/{org}/pulls/{pull}/notes` | `records/routes.py:547` | head, task and workgroup of a note, text sealed | Row, Task |
| `GET /orgs/{org}/merge-rules` | `automerge/routes.py:158` | rules, and the names of all coordinated repositories | Row |
| `GET /orgs/{org}/pr-intents` | `merging/routes.py:328` | repository, number, head, planned step | Row |
| `GET /orgs/{org}/release-reviews` | `release/routes.py:128` | releases with number, head and review state | Row, Task |
| `GET /orgs/{org}/measuring-runs` | `measuring/routes.py:137` | repository, head, number, list of measured ones, names of the rows that need a person | Row |
| `GET /orgs/{org}/workflow-runs` | `workflowruns/routes.py:98` | workflows, runs, branches | Row |
| `GET /orgs/{org}/workflow-run-requests/{request}` | `workflowruns/routes.py:85` | repository, workflow, branch, result | Row |

### Read routes with `org:member` that narrow to readable workgroups today

RA-07 adds the filter of the repository, except where the table names an item that is retired or RA-09.

| Route | Handler in `H/` | Reveals | Filter |
|---|---|---|---|
| `GET /orgs/{org}/repo-watches` | `repos/routes.py:128` | number and time of watches, name sealed | retired |
| `GET /orgs/{org}/repo-overview` | `repos/routes.py:181` | old counts and check states, names sealed | retired |
| `GET /orgs/{org}/deploy-attention` | `deploy/routes.py:247` | open rollouts by ID | RA-09 release |
| `GET /orgs/{org}/tasks` | `tasks/routes.py:885` | number of pull requests, reasons for attention | Task |
| `GET /orgs/{org}/tasks/counts` | `tasks/routes.py:740` | counts of tasks waiting for a merge | Count |
| `GET /orgs/{org}/attention` | `attention/routes.py:76` | reasons such as red checks or a conflict | Task |
| `GET /orgs/{org}/attention/summary` | `attention/routes.py:126` | counts of open merges and pull requests | Count |
| `GET /orgs/{org}/boards/{board}/view` | `boards/routes.py:233` | cards with pull request state | Task |
| `GET /orgs/{org}/boards/{board}/columns/{column}/cards` | `boards/routes.py:268` | the same | Task |
| `GET /orgs/{org}/boards/{board}/backlog` | `workplan/routes.py:260` | task rows with number of pull requests | Task |
| `GET /orgs/{org}/boards/{board}/backlog/tasks` | `workplan/routes.py:291` | the same | Task |
| `GET /orgs/{org}/session-starts` | `sessions/routes.py:130` | task rows with number of pull requests and reasons | Task |
| `GET /orgs/{org}/main-agents` | `mainagents/routes.py:75` | task rows with number of pull requests | Task |
| `GET /orgs/{org}/topics/{topic}/timeline` | `dates/routes.py:43` | the same | Task |
| `GET /orgs/{org}/rules/{rule}/runs` | `automation/routes.py:227` | runs started by an opened or merged pull request | Task |
| `GET /orgs/{org}/audit` | `audit/routes.py:85` | repository, number and head in the detail | Row |
| `GET /orgs/{org}/milestones` | `milestones/routes.py:149` | counts of pull requests, hidden ones included | Count |
| `GET /orgs/{org}/milestones/{milestone}` | `milestones/routes.py:178` | the same | Count |
| `GET /orgs/{org}/milestones/{milestone}/prs` | `milestones/routes.py:193` | state of each pull request, name sealed | Task, Count |
| `GET /orgs/{org}/milestones/{milestone}/tasks` | `milestones/routes.py:208` | the counts | Count |
| `GET /orgs/{org}/milestones/{milestone}/items` | `milestones/routes.py:223` | the counts | Count |
| `GET /stream` | `stream/routes.py:87` | task rows and signals of changes | exit 12 |

### Read routes with `wg:read`

They show rows of one workgroup.
Closed by RA-06 where the item of Part 1 moves, else by RA-07.

| Route | Handler in `H/` | Reveals | Filter |
|---|---|---|---|
| `GET /workgroups/{wg}/tasks` | `tasks/routes.py:593` | task rows with pull request state | Task |
| `GET /workgroups/{wg}/pr-links` | `contexts/routes.py:778` | links with watch state and counts, body sealed | Task, Count |
| `GET /workgroups/{wg}/pr-links/{epoch}/{tag}` | `contexts/routes.py:689` | the same, and GitHub's answer to a merge | Task |
| `GET /workgroups/{wg}/pr-involvement/{epoch}/{tag}` | `contexts/routes.py:1161` | who created, pushed, reviewed or merged | Task |
| `GET /workgroups/{wg}/pulls/{pull}/merge-conditions` | `merging/routes.py:230` | checks, reviews and freeze | Row |
| `GET /workgroups/{wg}/merge-grants` | `merging/routes.py:101` | person, repository, base | Row |
| `GET /workgroups/{wg}/merge-requests` | `merging/routes.py:169` | repository, number, head, state | Row |
| `GET /workgroups/{wg}/merge-orders` | `automerge/routes.py:111` | person, repository, base | Row |
| `GET /workgroups/{wg}/merge-constraints` | `mergepolicy/routes.py:37` | patterns of protected branches | ends with item 7 |
| `GET /workgroups/{wg}/ci-starts` | `cistart/routes.py:97` | repository, number, head, names of checks | Row |
| `GET /workgroups/{wg}/release-approvals` | `release/routes.py:68` | releases of the one repository | Row |
| `GET /workgroups/{wg}/release-overview` | `release/routes.py:90` | head, checks, contained pull requests, the reader's role at GitHub | Row |
| `GET /workgroups/{wg}/deploy-targets` | `deploy/routes.py:164` | targets, content sealed | RA-09 release |
| `GET /deploy-targets/{id}` | `deploy/routes.py:194` | one target, content sealed | RA-09 release |
| `GET /deploy-targets/{id}/entries` | `deploy/routes.py:278` | proposals, sealed, also for the deploying device | RA-09 release |

### Read routes with `task:read`

Closed by RA-07.

| Route | Handler in `H/` | Reveals | Filter |
|---|---|---|---|
| `GET /tasks/{task}` | `tasks/routes.py:1029` | task row with pull request state | Task |
| `GET /tasks/{task}/glance` | `glance/routes.py:40` | repository, title, branches, reviews, checks | Task |
| `GET /tasks/{task}/history` | `tasks/routes.py:1056` | number of pull requests and their outcome | Task |
| `GET /tasks/{task}/todos` | `records/routes.py:223` | repository, number and head | Task |
| `GET /tasks/{task}/operations` | `operations/routes.py:109` | kinds of GitHub operations and results, content sealed | none, own work |
| `GET /operations/{id}` | `operations/routes.py:124` | the same for one | none, own work |
| `GET /tasks/{task}/ci-runs` | `contexts/routes.py:608` | number and time of check runs, content sealed; repository, pull request, commit and name of checks waiting for a device | none, own work |
| `GET /tasks/{task}/rule-runs` | `automation/routes.py:269` | that a pull request was opened or merged | Task |
| `GET /sessions/{session}/terminal/{request}` | `terminal/routes.py:100`, WebSocket | that a release review runs | none, own work |

### Read routes of the person

Closed by RA-07.
The routes of tasks, counters, attention and boards in this and the two tables above also select by attention: exit 32.

| Route | Handler in `H/` | Reveals | Filter |
|---|---|---|---|
| `GET /me/tasks/counts` | `tasks/routes.py:965` | counts of tasks waiting for a merge | Count |
| `GET /me/attention/summary` | `attention/routes.py:152` | the counts of all organizations | Count |
| `GET /me/attention/organizations` | `attention/routes.py:166` | the count of every organization, also of tasks waiting for a merge | Count |
| `GET /me/open-steps` | `attention/routes.py:191` | open steps with reasons | Task |
| `GET /me/release-reviews` | `release/routes.py:141` | releases with number, head and review state | Row, Task |
| `GET /me/audit` | `audit/routes.py:160` | own actions with repository and number | Row |
| `GET /me/pr-involvement` | `contexts/routes.py:1250` | involvement across workgroups | Task |
| `POST /me/pr-involvement` | `contexts/routes.py:1266` | the same page for more tags than an address carries, it writes nothing | Task |
| `GET /me/orchestration` | `orchestration/routes.py:226` | leads with repository and number, and a lookup by name | Row |
| `GET /notifications` | `notifications/routes.py:93` | IDs of rollouts and pull requests | exit 10 |

### Read routes of devices

A device that serves the whole organization reads for every workgroup, so the bound of the session's task is the one that counts.
RA-05 closes the reads of an operation (`github-mirror`, and `core-pulls` with `operation`), RA-06 the other reads of a device, and RA-07 `github-events`.
The two routes with the filter Platform name no repository and stay as they are.

| Route | Handler in `H/` | Reveals | Filter |
|---|---|---|---|
| `GET /device/github-mirror/{pull}` (as `pulls/{number}`) | `ghmirror/routes.py:296` | text and state of a pull request | Device |
| `GET /device/github-mirror/{owner}/{name}/issues/{number}/comments` | `ghmirror/routes.py:319` | comments | Device |
| `GET /device/github-mirror/{owner}/{name}/pulls/{number}/reviews` | `ghmirror/routes.py:350` | reviews | Device |
| `GET /device/github-mirror/{owner}/{name}/checks` | `ghmirror/routes.py:402` | checks of a commit | Device |
| `GET /device/github-mirror/{owner}/{name}/ci-reports` | `ghmirror/routes.py:420` | names and results of the App's own checks of a commit | Device |
| `POST /device/github-mirror/{owner}/{name}/ci-reports` | `ghmirror/routes.py:439` | the same, and what becomes of the device's own creations there | Device |
| `GET /device/github-mirror/{owner}/{name}/actions/runs` | `ghmirror/routes.py:475` | workflow runs | Device |
| `GET /device/github-mirror/{owner}/{name}/pulls` | `ghmirror/routes.py:516` | list of pull requests | Device |
| `GET /device/core-repos` | `contexts/routes.py:995` | names of all coordinated and all installed repositories | Device |
| `GET /device/core-pulls/{pull}` | `contexts/routes.py:1047` | title, branches, checks | Device |
| `GET /device/core-reviews/{owner}/{name}/{head}` | `contexts/routes.py:1088` | reviews of a head | Device |
| `GET /device/core-local-ci/{pull}` | `contexts/routes.py:1015` | head and records of local checks | Device |
| `GET /device/core-writer/{owner}/{name}` | `contexts/routes.py:1229` | the company account that writes the repository | Device |
| `GET /device/pr-watch` | `contexts/routes.py:481` | watched pull requests and names of core repositories | Device |
| `GET /device/pr-links/{wg}/{epoch}/{tag}` | `contexts/routes.py:468` | link with outcome, body sealed | Device |
| `GET /device/ci-starts` | `cistart/routes.py:141` | repository, number, head, checks | Device |
| `GET /device/fix-orders` | `autofix/routes.py:125` | repository, number, head, base | Device |
| `GET /device/notices` | `notices/routes.py:76` | texts with repository, number and head | exit 9 |
| `GET /device/state` | `device/routes.py:257` | merge rules and repositories of open pull requests | Device |
| `GET /device/pull` | `device/routes.py:362` | sealed events with parameters of operations | none, sealed |
| `GET /device/tasks/{task}` | `device/routes.py:430` | task row | Device |
| `GET /device/tasks/{task}/ci` | `device/routes.py:442` | sealed events of checks | none, sealed |
| `GET /device/workgroups/{wg}/tasks` | `device/routes.py:405` | task rows | Device |
| `GET /device/workgroups/{wg}/audit` | `analysis/routes.py:109` | repository and number in the detail | Device |
| `GET /device/workgroups/{wg}/operations` | `analysis/routes.py:144` | kinds of GitHub operations | none, own work |
| `GET /device/github-events` | `webhooks/routes.py:277` | owners, deliveries sealed for the platform key | Device |
| `GET /device/release-update` | `release/routes.py:162` | commit of the platform's own release | Platform |
| `GET /device/images` | `images/routes.py:140` | commits of the platform's images | Platform |

### Read routes of the platform's operator

They stay with `platform:admin` or `root`.
RA-07 leaves out the name of a repository where the caller is no admin of its organization.

| Route | Handler in `H/` | Reveals | Filter |
|---|---|---|---|
| `GET /platform/fleet` | `platform/routes.py:360` | names of checks, and repository and number for members | Row |
| `GET /platform/github-hooks` | `webhooks/routes.py:335` | owners and number of deliveries | Platform |
| `GET /platform/github-mirror` | `deliveryledger/routes.py:125` | health of webhooks, kinds of missing deliveries | Platform |
| `GET /platform/github-budgets` | `github_budgets/routes.py:271` | owners and number of open pull requests | Platform |
| `GET /platform/github-quota` | `github_budgets/routes.py:437` | App and account | Platform |
| `GET /platform/github-capacity` | `github_budgets/routes.py:396` | installation and labels of endpoints | Platform |
| `GET /platform/github-capacity/breakdown` | `github_budgets/routes.py:319` | the same in detail | Platform |
| `GET /platform/build-rules` | `central/routes.py:320` | repository and branch of a build rule | Platform |
| `GET /platform/images` | `images/routes.py:194` | commits of the platform's images | Platform |

### Write routes whose answer tells that something exists

The rule for all of them but the routes of a GitHub owner: the access decision comes first, and everything outside the reach gets the answer of an unknown object.
RA-06 closes them, except where the table names another package.

| Route | Handler in `H/` | What the answer tells today | Package |
|---|---|---|---|
| `POST /orgs/{org}/pulls/ignores` | `pulls/routes.py:341` | whether the pull request is known | RA-07 |
| `PUT /orgs/{org}/pulls/{pull}/auto-fix` | `autofix/routes.py:109` | whether the pull request is known | RA-07 |
| `PUT /orgs/{org}/pull-overview` | `pulls/routes.py:554` | list of repositories, to admins | none |
| `PUT /orgs/{org}/merge-rules` | `automerge/routes.py:181` | whether a repository is listed, to admins | none |
| `POST /orgs/{org}/measuring-runs` | `measuring/routes.py:162` | whether a repository is measured, to admins | none |
| `POST /orgs/{org}/workflow-run-requests` | `workflowruns/routes.py:72` | whether a repository and a run exist | RA-06 |
| `POST /orgs/{org}/person-acts` | `personacts/routes.py:77` | whether a pull request or run exists, and its open conditions | RA-06 |
| `POST /orgs/{org}/pulls/{pull}/rules-release` | `personacts/routes.py:205` | whether a pull request exists, whether it changes rules documents, and the caller's own right | RA-06 |
| `PUT /orgs/{org}/github-owners/{owner}` | `ghmirror/routes.py:151` | whether another organization has the owner, to admins | RA-07 |
| `POST /workgroups/{wg}/merge-requests` | `merging/routes.py:201` | state of a linked pull request | RA-06 |
| `POST /workgroups/{wg}/ci-starts` | `cistart/routes.py:136` | state of a linked pull request | RA-06 |
| `POST /workgroups/{wg}/pr-links/pulls` | `contexts/routes.py:945` | whether a link names a given pull request | RA-06 |
| `POST /tasks` | `tasks/routes.py:313` | state of a release named in the task | RA-06 |
| `POST /tasks/{task}/todos/{todo}/done` | `records/routes.py:294` | whether repository, number and head exist | RA-07 |
| `POST /tasks/{task}/todos/{todo}/drop` | `records/routes.py:320` | the to-do with its pull request | RA-07 |
| `POST /tasks/{task}/todos/{todo}/reopen` | `records/routes.py:334` | the same | RA-07 |
| `PUT /tasks/{task}/modes/{mode}` | `modes/routes.py:120` | that an open pull request exists | RA-07 |
| `POST /me/orchestration/leads` | `orchestration/routes.py:318` | only the given name again | RA-06 |
| `POST /orgs/{org}/milestones/{milestone}/prs` | `milestones/routes.py:271` | state of the pull request | RA-07 |
| `POST /orgs/{org}/milestones/{milestone}/prs/{link}/end` | `milestones/routes.py:280` | the same | RA-07 |
| `POST /device/pr-watch` | `contexts/routes.py:495` | takes repository and number in the clear | RA-06 |
| `POST /device/pr-involvement` | `contexts/routes.py:970` | takes repository, number and head in the clear | RA-06 |
| `POST /device/pr-outcomes` | `tasks/routes.py:1112` | names of the core repositories of the organization | RA-06 |
| `POST /device/operations` | `operations/routes.py:44` | whether a repository is a core repository | RA-05 |
| `POST /device/ci-starts/{start}` | `cistart/routes.py:151` | state of the pull request | RA-06 |
| `POST /device/measuring-jobs/{id}/start` | `measuring/routes.py:236` | repository and head of the placed job | RA-06 |
| `POST /device/requests/{id}/release-review` | `requests/routes.py:279` | state of a release and its approvers | RA-06 |
| `POST /device/requests/{id}/person-act` | `personacts/routes.py:103` | the stored act with repository, or why it ended | RA-06 |
| `POST /device/github-budgets` | `github_budgets/routes.py:215` | owners, to platform devices | none |

These write routes answer with the stored object, which names a repository or shows the state of a pull request:

| Route | Handler in `H/` | Right today | What the answer reveals | Target | Package |
|---|---|---|---|---|---|
| `POST /workgroups/{wg}/merge-grants` | `merging/routes.py:132` | `org:admin` or merge manager | person, repository, base | Row | RA-06 |
| `POST /workgroups/{wg}/merge-grants/{grant}/revoke` | `merging/routes.py:147` | `org:admin` or merge manager | the same, of a stored grant | Row | RA-06 |
| `POST /workgroups/{wg}/merge-orders` | `automerge/routes.py:133` | `org:admin` | person, repository, base | Row | RA-06 |
| `POST /workgroups/{wg}/merge-orders/{order}/end` | `automerge/routes.py:147` | `org:admin` | the same, of a stored order | Row | RA-06 |
| `POST /workgroups/{wg}/merge-requests/{request}/cancel` | `merging/routes.py:218` | `wg:write` or `org:admin` | repository, number, base, head, state | Row | RA-06 |
| `POST /workgroups/{wg}/release-approvals` | `release/routes.py:150` | `wg:write`, release grant or own act | repository, number, head, merge request | Row | RA-06, RA-09 |
| `POST /workgroups/{wg}/pr-links` | `contexts/routes.py:860` | `wg:write` | watch state, checks and outcome of a link | Task | RA-06 |
| `PUT /workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge` | `automerge/routes.py:261` | `wg:write` or `org:admin` | checks, conditions and merge order | Task | RA-06 |
| `PUT /workgroups/{wg}/merge-constraints` | `mergepolicy/routes.py:59` | `wg:write` | protected branches, merge criteria | ends with item 7 | RA-10 |
| `POST /tasks/{task}/todos` | `records/routes.py:282` | `task:write` | repository, number and head | Task | RA-07 |
| `DELETE /orgs/{org}/github-owners/{owner}` | `ghmirror/routes.py:180` | admin or operator | the owner | none | none |
| `POST /platform/github-owners/{owner}/confirm` | `ghmirror/routes.py:166` | `platform:operator` | owner and organization | Platform | RA-07 |
| `POST /platform/github-hooks` | `webhooks/routes.py:293` | `platform:operator` | the owner | Platform | none |
| `POST /platform/image-builds` | `images/routes.py:175` | `root` | commit of the platform's images | Platform | none |

- The first six routes decide on the repository before they write.
  A stored grant, order or request is judged by its own `repository_id`; outside the caller's reach it is `404 not_found`, as an unknown ID.
- The two routes of a link show facts about the pull request only while its repository is assigned to the workgroup (item 20).
- `POST …/merge-requests` and `PUT …/pr-links/{epoch}/{tag}/auto-merge` need the decision of "When a person may write", except for switching auto-merge off.
- The two routes of a person's own act need only the reach of its person (section 5.2 of the specification).
  Outside it the order answers `404 not_found` as for an unknown repository, before any other reason, and the executor's question ends the act without a write.
- `PUT /me/github-account` (`personacts/routes.py:91`) names the caller's own account and answers empty, so it reveals no repository.
- A merge manager who is no admin needs the reach of the repository to set or revoke a grant; an admin reaches every repository.
  The grant or order itself has effect only while the person it names may write to the repository.
- The routes of a GitHub owner do not look at the reach, because a new owner has no record yet.
  From RA-07 on `PUT …/github-owners/{owner}` gives the same answer whether or not another organization has the owner, and only the confirmation by the operator answers `409` (section 5.7 of the specification).
- Routes that answer only with an ID or a flag, such as `pulls/ignores/{id}/remove` and the end of a link, reveal no repository.
- All other writes of a milestone answer with its counts, so they follow the filter Count of their read route.
- Every write that answers with a task row follows the filter Task: `tasks/{task}/fields`, `/close`, `/handling`, `/placement` and `tasks/rank`.
- `GET /orgs/{org}/repo-watches` and its two write routes end with item 15.

### The other exits

Each entry names what leaves, who gets it today, the target rule and the package.

1. **Audit.**
   Rows such as `pr.*`, `pr.parity` and `org.merge_rule` carry repository, number and head in the clear.
   A row `pr.person_act` carries number, head and the conditions passed over; its repository is only in the act it points at (`H/personacts/store.py:312-344`).
   An admin reads all rows, a member their own rows and those of workgroups they read (`H/audit/query.py:270-337`).
   Target: the filter Row, with a new column `repository_id` on new rows; an old row without it that names a repository in its detail is shown to admins and to its actor only.
   An old row `pr.person_act` counts as one that names a repository.
   A row out of reach is left out whole, not only its detail, because its action, its time and the count of the list would still tell of the repository.
   Leaving rows out changes no row, so the chain stays provable (section 6.3 of the specification).
   Rows about all coordinated repositories are booked to the organization and no longer to the default workgroup.
   Package: RA-07.
2. **Stored deliveries of GitHub's webhooks.**
   `hub.github_delivery_raw` keeps each delivery whole and in the clear, for every repository, for good ([ADR-1937](../adr/1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md)).
   No route gives it to people; persons with access to the database or a backup read it.
   Target: no route is ever added without the filter Row; what is derived from it falls under the filters above.
   Package: RA-07 keeps this as a tested rule.
3. **Deliveries sent to platform devices.**
   `GET /device/github-events` sends them sealed with the platform key, to platform devices only.
   Target: the filter Device; the hub finds the repository of a delivery in `hub.github_delivery_raw` by the delivery's ID, because the feed itself is sealed.
   Package: RA-07.
4. **GitHub's state answered to a session from the hub's copy.**
   The hub answers when GitHub proved the right of the operation's identity within the last minutes (`H/ghmirror/sessionread.py:4-16`).
   That is a right derived from GitHub, which ADR-3765 excludes as a source of access.
   Target: the access decision comes before it, and GitHub's proof stays only as the outer bound.
   Package: RA-05.
5. **The runner's cache of GitHub's answers.**
   The runner keeps answers in memory per installation, repository and permissions, not per workgroup (`R/github/quota.py:340`, `R/github/client.py:419`), and answers objects named by their hash without asking GitHub.
   Two workgroups on one device share these answers.
   Target: the access decision comes before the cache is read, so a withdrawn repository is not answered from memory, and the runner discards its cached archive for that workgroup.
   Package: RA-05.
6. **The hub's process log.**
   Lines name repository and number (`H/automerge/hubfacts.py:2684`, `H/cistart/jobs.py:144-148`, `H/pulls/page_link.py:607`, `H/prflow/ready.py:473`, `H/records/outside_write.py:184`, `H/records/outside_read.py:357`).
   Operators read it.
   Target: a line names the ID of the record.
   Package: RA-07.
7. **Production logs queried by a session.**
   `loki.query` reads the log store with one login for a released workgroup ([ADR-775](../adr/775-production-logs-through-the-hub.md)).
   The repository does not tell whether the hub's own log is in that store.
   Target: the target of exit 6 covers it in either case.
   Lines written before RA-07 stay in the store as they are.
   Package: RA-07, which verifies in the hub's log and in the store that no new line names a repository.
8. **Telegram.**
   The hub itself sends nothing about repositories.
   The runner mirrors the texts of a person's own orchestrator session to that person's linked chats (`R/telegram/mirror.py`), and a session can write with `telegram.send`.
   Target: the reach binds what the session can read; what it may already read, it may write to its owner.
   A text the platform itself builds for Telegram is built after the decision for its receiver, at the time of sending.
   Package: RA-05 through the session's reads, RA-07 for texts of the platform.
9. **Notices to sessions.**
   The hub orders work with texts that name repository, number and head (`H/notices/pull.py:45-63`, `moved_target.py:51`, `supervision.py:61`, `note.py`).
   A notice of an open pull request also names the test rows the hub refuses for it (`H/notices/pull.py:140-158`).
   A note goes to the responsible task, which can belong to another workgroup than its author.
   Target: a notice goes only to a task whose workgroup has the assignment.
   Package: RA-06.
10. **Notifications in the app.**
    They hold a kind and IDs, for example of a pull request that cannot be repaired (`H/autofix/notification_kinds.py:4-10`).
    Target: the recipient must reach the repository when the notification is sent and when it is read.
    Package: RA-07.
11. **Web push.**
    It carries a kind and IDs, no name (`H/push/sender.py:13-20`).
    Target: the same recipients as exit 10.
    Package: RA-07.
12. **The live stream.**
    Task frames go to readers of the workgroup.
    The frame `pulls` goes to every member of the organization and says only that something changed (`H/pulls/frames.py:3-5`).
    Its rhythm still tells that somebody works in a repository the reader does not reach.
    The frames `task`, `session`, `operation`, `attention`, `pr_watch` and `repo_overview` go only to readers of their workgroup (`H/stream/sse.py:344-373`).
    `task` and `attention` carry the reasons for attention, and `pr_watch` the state of a link; `operation` carries the kind, the state and the error code.
    The frames `org`, `log`, `wraps`, `metrics` and `community` carry IDs, numbers and heads of logs, and nothing about a repository.
    Target: the frame `pulls` goes only to people who reach the changed repository.
    `task`, `attention` and `pr_watch` follow the filter Task, and no frame is sent for a change the reader cannot see.
    Package: RA-07.
13. **Lists and titles of tasks.**
    Titles are sealed; reasons for attention and the number of pull requests are clear.
    Target: the filter Task, and exit 32 for what selects, groups and counts the rows.
    A title that a member wrote stays readable for the members, also after a withdrawal.
    Package: RA-07.
14. **Whiteboards.**
    Sealed, with free text that may name a repository.
    An entry of the organization level is readable by every member, and the hub can filter nothing in it.
    Target: unchanged, because people wrote it.
    The rules for sessions get one sentence: an entry of the organization level names no repository that not every member reaches.
    Package: RA-07 for the text of the rule.
15. **Milestones.**
    See item 21: hidden pull requests are counted today.
    Target: the filter Count, for the figures and the shown state, by the amendment of ADR-1049.
    Package: RA-07.
16. **Boards, timeline and overview of main agents.**
    They are made of task rows.
    Target: the filter Task, and exit 32 for the query of a board.
    Package: RA-07.
17. **Reports.**
    The tables `hub.report_*` hold tasks, times and numbers, and nothing about pull requests was found.
    Target: unchanged.
    Package: none.
18. **Views of checks.**
    The events `ci.check` are sealed with the workgroup key and name repository, check and the end of its output.
    Target: sealed content of the task; the start of new checks falls under item 14.
    Package: RA-06.
19. **Costs, use and budgets.**
    Costs name persons, tasks and workgroups, no repository.
    Budgets of GitHub name owners, to operators only.
    Target: unchanged.
    Package: none.
20. **Metrics.**
    Files for the monitoring carry the owner of webhooks as a label, no repository (`H/storage/textfile.py`).
    Target: unchanged, and no label ever holds a repository.
    Package: RA-07 keeps this as a tested rule.
21. **Backups and exports.**
    The export of one organization holds the audit rows of all organizations, because the audit is one chain (`H/backup/tables.py:838`).
    A backup of all organizations writes them once, into a file of its own (`H/backup/export.py:17-31`).
    Only an operator with the command line makes one.
    Target: the file for one organization holds its own audit rows completely and every other audit row only as `seq` and `hash`, so the chain stays provable and names nothing (section 6.3 of the specification).
    The hub-wide file and the complete backup keep every row, for operators only.
    Package: RA-07.
22. **The tools of a session.**
    `get_task` with checks, `github.list_repositories`, `pull.note`, `pull.note_list` and the reads of GitHub reach the model of a session.
    `github.list_repositories` shows every repository the identity reaches, allowed or not.
    Target: a tool shows only the reach of the task, and a repository outside it is not named.
    The hub answers `github.list_repositories` from the assignments, and the runner asks GitHub for no list.
    Every operation type that names a repository, `pull.note` and `pull.note_list` included, passes the decision (section 4.2 of the specification).
    Package: RA-05, and RA-07 for the checks of `get_task`.
23. **Writes of the hub to GitHub.**
    Merges, comments and state changes go to the same repository.
    A cross-reference in a comment could name another one; no such text of the hub was found.
    Target: a text of the hub names no other repository.
    Package: RA-06.
24. **Mail.**
    The hub sends none; `mail.send` is written by a session.
    Target: as exit 8.
    Package: RA-05, through the session's reads.
25. **Support persons.**
    A support release opens a workgroup with `wg:read` to persons who are no members (`H/orgs/rights.py:104-118`).
    Target: such a person sees the repositories of the released workgroup in its own views while the release lasts, and nothing on the routes of the organization.
    The released workgroup is the subject of these views, so support persons are no class of their own and have no row in the prepared reach (section 3.3 of the specification).
    Package: RA-07.
26. **Direct messages and the community.**
    Free text of people, sealed.
    Target: unchanged.
    Package: none.
27. **Search.**
    The hub has no search route; the web searches in what it has loaded.
    Target: search shows nothing the read routes did not give.
    Package: RA-07, through the routes.
28. **Attachments and saved session states.**
    Sealed with the workgroup key; a saved state can contain a checked-out repository.
    Target: a restored session passes the access decision before it continues in a repository.
    An object the hub or a device builds from a repository is built only after the decision.
    The bytes a member can already open stay readable for them.
    Package: RA-05 for the restored session, RA-06 for objects that are built.
29. **Clones on devices.**
    A clone stays in the session's folder until it is deleted.
    Target: a withdrawal stops every new transfer; a token already minted lives at most one hour, and the platform takes back no copy.
    Package: RA-05.
30. **The older hub in this repository.**
    `src/agent_core` has routes of its own about pull requests (`src/agent_core/app.py:750`), which ask GitHub with the reader's own account.
    They are outside the platform's hub, and its code imports nothing of `src/agent_hub` and reads none of its tables.
    The repository does not tell whether an instance still runs.
    Target: no route of it reads the platform's records, and no instance uses an App or an account of the platform.
    Package: RA-07 verifies that before its release; the older code itself is not changed.
31. **A person's own act at GitHub.**
    A person merges, marks ready, approves, closes, reopens, re-runs a run or starts a workflow in the browser, and the central executor writes it with that person's account (`R/github/person_act.py`).
    The order is the device request `github.person_act`, sealed for the central executor, and the hub keeps the act in the clear in `hub.person_act`.
    Today membership in the organization and the role at GitHub decide (`H/personacts/store.py:395-405`).
    Target: the hub decides the reach of the person when the act is ordered and again when the executor asks right before the write, so a withdrawal in between stops it.
    The role in `hub.github_right` stays a condition of the act and gives no reach.
    Package: RA-06, and RA-07 for the page.
32. **The filters over a task's attention.**
    The attention of a task (`hub.task_attention`) comes partly from its pull requests: whether one waits for a merge, is unfinished or has a conflict (`H/attention/derive.py:287-349`).
    The query of the task list filters by it through the fields `overview` and `situation` (`H/tasks/query_fields.py:94-99`).
    The views of a board take the same query (`H/boards/routes.py:240`, `:276`, `:316`), and so does the condition of a rule (`H/automation/catalog.py:158-171`, `H/automation/engine.py:582`).
    The lists and counters of tasks also take `overview`, `situation` and `work_state` as parameters of their own (`H/tasks/routes.py:606-608`, `:751-753`, `:898-900`, `:976-978`), and `GET /orgs/{org}/attention` takes the first two.
    Hiding the reason in the row is therefore not enough: whether a task is in the answer, in which group and in which count, tells the state of a hidden pull request.
    Target: query, boards, lists, groups, counters and rules judge the attention within the reach of the task's workgroup, as the filter Task does.
    It is the attention the task has without the pull requests whose repository is not assigned to that workgroup, and it is the same for every reader, also for one whose own reach is wider.
    The kept counts (`H/tasks/kept.py`) follow the same attention.
    A selection by the state of such a pull request gives the same answer as in a database without it, cursors and totals included.
    Package: RA-07.
33. **A vault item sent to GitHub.**
    `web.request` sends an item its owner released to the origin that owner named, and follows no redirect (`R/vaultuse/web.py`).
    An item can be a token or a key for GitHub, and the hub makes no decision about a repository there.
    Target: `web.request` with a vault item is refused to every host of GitHub before anything is sent.
    A command in the work VM can still use a released token or SSH key (`vault` and `ssh_keys` of `workvm_exec`); the platform cannot close that, and it stays the responsibility of the owner who released the item (threat model, T67).
    Package: RA-05.

### The number itself is information

- A count that includes a hidden repository tells that it exists, and its change tells that somebody works there.
- Today's counts over the whole organization are in `pulls/summary`, `open-counts`, `open-list`, `open-history`, `github/{owner}` and the milestones.
- `hub.core_pull_open_snapshot` behind `open-history` keeps one total per organization and time, with the names of the counted repositories but no number for each (`M/20261219191842_core_pull_open_history.sql:26-50`).
  The past cannot be split any more: from RA-07 on only admins see the old series, and everybody else sees a series of their own reach that starts with RA-07.
  The hub computes it in the background from `hub.core_pull_open_repository` and `hub.core_pull_open_repository_person`, and stores it in `hub.core_pull_open_day`.
- A gap in the numbers of tasks or pull requests tells nothing the platform could hide, because GitHub's numbers have gaps for issues too.

## Decisions this inventory adds

They are decisions of the platform's design, and none is the owner's.
The specification carries them out; where it goes further, its section 12 names the decision.

1. Any person with `wg:write` who holds the key, and any admin, may publish the list for the cutover, not only the author of the last settings event.
2. A list nobody published is a state of its own, an admin may enter it by hand, and RA-05 waits for it and for one confirmation of every workgroup that is not archived.
3. The proposal for an empty list also contains the repositories the workgroup verifiably used; like every entry, they are assigned only when an admin confirmed them.
4. Rules without an order of strictness are chosen by an admin before the cutover, and are never picked by the hub.
5. Merge grants and merge orders are permissions, so every open one is kept, and its wider effect is named.
6. `passed_verdicts` and `separate_duties` are marked as "the hub stops merging", and RA-05 waits for an admin's choice there.
7. Watched repositories are retired and not moved.
8. The rule per pull request replaces the rule per link for auto-merge, and "off" wins.
9. The open review claim becomes unique per repository, number, head, run, result (`defects`, `blocks_merge`) and `model`.
10. The runner asks the hub before it mints a token (RA-05), wide tokens are narrowed (RA-11), and the minting on devices ends with RA-12.
11. The access decision comes before the hub's copy and before the runner's cache.
12. Support persons see the repositories of the released workgroup in its own views only; that workgroup is the subject, and the prepared reach has no class for them.
13. The old series of open pull requests is shown to admins only.
14. `hub.deploy_target_release` holds one copy of a target per released workgroup, sealed with that workgroup's key and never with the key of the organization.
15. An audit row out of the reader's reach is left out whole.

## Points settled last, and what a package still verifies

The first list was settled by reading the code.
The second list cannot be settled from the repository alone, so each entry has a package and the check that package makes before it is released.

### Settled in the code

- **Filters over a task's attention.**
  They can select tasks by the state of a pull request: exit 32, RA-07.
- **A session that creates a deploy target.**
  An agent paired to a session is refused at `POST /v1/workgroups/{wg}/deploy-targets` (`H/agents/scope.py:97-98`).
  The hosted orchestrator, and a local agent of a person with a passkey, may do it only with the person's single-use confirmation of that request, while `step_confirmation` is on (`H/agents/scope.py:39-44`).
  A local agent of an account without a passkey, or while that feature is off, acts with the right `wg:write` of its person (`H/deploy/routes.py:142`).
  From RA-09 on only an admin in person creates a target.
- **Frames of the live stream.**
  Every publisher of a frame to an organization was read: no frame names a repository in the clear.
  Exit 12 names what the frames still tell: RA-07.
- **Reason codes of `POST /device/operations`.**
  `not_core`, `not_kept`, `not_own` and the reasons of the records tell a coordinated or known repository from another one (`H/operations/review_records.py`, `notice_records.py`, `release_records.py`, `local_ci_records.py`, `readying.py`, `dispatch.py`).
  From RA-05 on the decision about the repository comes before all of them, so a repository without an assignment gets one answer.
- **Reason codes of the hub's copy of GitHub.**
  `scope` tells whether the installation lists the repository (`H/ghmirror/sessionread.py`).
  The same decision comes before it: exit 4, RA-05.
- **Reason codes of `POST /device/outbox`.**
  The handlers refuse with general codes for the form, the order and the owner of an item, and none depends on whether a repository exists.
  An item carries the codes `repo_not_allowed` and `repo_not_accessible` as the device reports them (`H/outbox/bodies.py:114-115`), and the row of the operation shows them to the readers of its workgroup.
  From RA-05 on both cases have the one answer above before the device asks GitHub.
- **`hub.ci_handover` and `hub.ci_vm`.**
  They hold IDs, times, memory, state and exit code, and no repository (`M/0105_handed_runs.sql:35-51`, `M/20261215132200_runner_usage_hour.sql:35-41`).
  No package is needed.
- **Answers of the monitor operations.**
  They hold the version, the interval, the time of a mute, and the check and its result sealed with the workgroup key (`H/monitorops/routes.py:118-218`).
  A device outside the workgroup gets `404`, so no package is needed.
- **A rotation and old contents.**
  A rotation makes a new key for new contents and seals no old event or attachment again (`H/log/rotation.py`).
  Only credentials, items of a person's vault and the one link of a pull request its session holds are sealed again (`H/credentials/records.py:1065`, `H/subscriptions/orgowned.py`, `H/contexts/store.py:833`).
  A copy of a deploy target therefore stays under its old key until an admin's client replaces it, which RA-09 tests.

### Verified by a package

| Point | Package | What it verifies |
|---|---|---|
| hub's process log in the log store (exit 7) | RA-07 | no line written after its deployment names a repository, in the hub and in the store |
| an instance of the older hub (exit 30) | RA-07 | none runs, or it holds no access to the platform's database and Apps |
| all frames of the stream (exit 12) | RA-07 | for a reader without reach the frames equal those without the repository |
| all refusals of the device routes | RA-05 | for a repository without an assignment the answer equals that for an unknown name |
| cost of the hub's jobs per workgroup | RA-07 | time of every job at 200 workgroups against the same data in one workgroup |

- **What was read about the jobs.**
  The hub registers more than 130 background jobs.
  The search for loops found none that runs a statement for every existing workgroup at each pass.
  Jobs that send frames run one statement per workgroup whose links changed (`H/contexts/watch.py`, `H/pulls/linked.py:998-1003`), and `tasks.counts` compares one workgroup with its counts per check (`H/tasks/kept.py`).
  A search does not prove the cost of each statement, so RA-07 measures it, together with its own job of section 2.17 of the specification.
