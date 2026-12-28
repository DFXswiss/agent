# Repository access owned by the platform: threat model

It belongs to the binding specification of the decided rule; a detour is open until the package named beside it is deployed.
Rule: E-103 in `docs/platform/KONZEPT.md`; decision record: `docs/platform/adr/3765-the-platform-decides-who-reaches-a-repository.md`.
The packages RA-01 to RA-12 and the section numbers are those of `docs/platform/repository-access/specification.md`.

## 1. What is protected, and from whom

- **Protected:** the contents of a repository, what the platform knows about it (pull requests, branches, checks, reviews, to-dos), and the fact that a private repository exists.
- **Against:** a member of the organization who is in no workgroup the repository is assigned to, and every task of such a workgroup, also one that is steered by foreign text (a prompt injection).
- **Trusted:** organization admins, who reach everything, and the operators of the hub.
- **Partly trusted:** devices.
  They hold keys and run the runner; section 6 says what a manipulated device can do.

The word "closed" means: after the named package the platform refuses it, and a test of the package proves it.

## 2. Contents through a task

| No. | Detour | Today | Closed by |
|---|---|---|---|
| T1 | A task of another workgroup names the repository | passes when its sealed list is empty or names it; only the device checks | RA-05: ask before GitHub and binding registration |
| T2 | A person's own GitHub account, released to a workgroup, reaches more than the workgroup may | the device checks the same sealed list | RA-05: the same decision for every identity |
| T3 | A token minted for the whole installation | runner: metadata only; reader App and CI controller: not narrowed | RA-05 for tasks, RA-11 for the rest |
| T4 | An operation reaches a second repository: `upstream`, or a fork it writes through | the named fields are checked on the device, the fork is not | RA-05: both are decided, also a parent the session left out (below) |
| T5 | An old name that GitHub redirects, or a new repository under a released name | the list compares names | RA-01 and RA-05: decision and token by repository ID |
| T6 | A subagent, or a session of another workgroup, asks for it | a subagent has the workgroup of its task | RA-05: workgroup from the session, never from the request |
| T7 | A session of an organization admin reads with the admin's reach | the session acts for its owner on organization routes | RA-05 for operations, RA-07 for reads: a session has the reach of its workgroup |
| T8 | An admin's task fetches a repository into a workgroup whose members may not see it | possible | RA-05: the task is bound to the assignment |
| T9 | The hub answers from its mirror instead of GitHub | a recent proof of the identity's right at GitHub is enough (`src/agent_hub/ghmirror/sessionread.py`) | RA-05 for every read that names an operation, RA-06 for the other reads of a device (section 6.2 of the specification) |
| T10 | A cache on the device (archives, `runner.git_tree`, kept answers) serves another workgroup | the list is checked before the cache, the cache itself knows no workgroup | RA-05: the cache is read only after the decision; section 4.6 discards it after a removal |
| T11 | A golden image | holds no repository (`src/agent_runner/vm/golden.py`) | nothing to close |
| T12 | A checkpoint restored in another place | sealed with the workgroup key; repositories are fetched again | RA-05: the fetch passes the decision |
| T13 | A branch of an unassigned repository is reached through a pull request that is linked to the task | the link carries names | RA-06 |
| T14 | An attachment or context object built from the repository | built for a task on the device or the hub | RA-06: built only after the decision |
| T15 | A repository of its own contains the other one (submodule, copied code, vendored package) | possible | cannot be closed: the content then is content of the released repository |
| T16 | A workflow in a released repository checks out another one with a secret, and its log or artifact shows it | possible | cannot be closed by the platform; RA-06 bounds where a task may start workflows (below) |
| T17 | A task that reaches two repositories copies contents from one to the other | possible | cannot be closed: both are released to the same people; the target's other workgroups then see the copy |
| T67 | A key or token from the agent vault, released to the task, opens a repository without the hub's decision | possible from the work VM, a test VM and by `web.request` | RA-05 for `web.request`; **cannot be closed** for the VMs (below) |
| T68 | An operation that is not of GitHub names a repository (`review.verdict`, `security.report`, `pull.note`) | the device checks the sealed list | RA-05: every type that names a repository is decided (section 4.2 of the specification) |

- **T4:** the runner finds a fork it writes through only in the pre-check, and the session does not name it.
  From RA-05 on it reports fork ID, parent ID, owner and account after the routing and in the registration (section 4.2 of the specification).
  The fork passes only when its parent is assigned and the writing account owns it.
  `github.rebase` names the fork and may leave out `upstream`; the runner then takes the parent from GitHub's answer.
  From RA-05 on that parent is a second decision with its ID and the action `read`, before any access to it and bound in the registration.
  Without it a task could read a private parent that is not assigned, also through the shared objects of the fork network.
  Severity until RA-05: high.
  The hub cannot read a person's private fork, so a manipulated device could report wrong IDs; section 6, point 6, covers it.
- **T10:** the kept answers are kept per installation and repository, for all workgroups of the device.
- **T16:** the secret was given to that repository at GitHub, so the platform cannot take it back.
- **T67:** an item can be a personal token, a deploy key or an SSH key (ADR-101; `vault` and `ssh_keys` of `workvm_exec`, `vault` of `test.run`).
  Such a credential is outside the identities of GitHub the hub controls.
  - **What the platform cannot do.**
    The work VM and the test VM of `test.run` have open internet, and the hub sees neither the command nor the host it reaches.
    It also cannot tell what a key opens, because the item is sealed.
    So no decision about a repository can stand before that use.
  - **What the rule of the vault does.**
    The owner of the item releases it in person, to exactly one task, for 1 to 480 minutes, and only in a workgroup in which nobody else may write.
    The release is checked at every use and audited, and an SSH key only signs through a connection and never enters the VM.
    It is thus a person's own deliberate act with their own credential, like their own sign-in at GitHub (section 6).
  - **What RA-05 adds.**
    `web.request` with a vault item is refused to the hosts of GitHub, because the runner knows the host.
    The release of an item into a VM tells its owner that a key or a token can open repositories the platform does not decide on.

## 3. Contents and existence through the hub's own work

| No. | Detour | Closed by |
|---|---|---|
| T20 | A merge request, merge order or auto-merge acts on a repository that is no longer released | RA-06: decision at the request and again before the merge |
| T21 | A merge grant, or a merge request, works for a person who may not write to the repository | RA-06: the person's decision for `write` (below) |
| T22 | A check is started on it, or a workflow dispatched | RA-05 for operations, RA-06 for the hub's starts |
| T23 | A pull request link reports news of it | RA-06; the repository watches read GitHub no more and end |
| T24 | A deploy target of another workgroup rolls it out or shows its environment | RA-09: a release per workgroup, with a sealed copy of its own; RA-10 for a target without a name (below) |
| T25 | A release page shows it | RA-06, RA-07 |
| T26 | Raw webhook deliveries, stored in the clear (`hub.github_delivery_raw`) | no route gives them to members, and no export carries them (below) |
| T27 | A notice the hub writes into another task names it, also a note to the responsible task of another workgroup | RA-06: the notice is built after the decision for the receiving task's workgroup |
| T28 | The responsible task of a pull request, in a workgroup without the assignment, steers auto-fix and check starts | RA-06: chosen only among assigned workgroups |
| T29 | The export of one organization holds the audit rows of all | RA-07: only the hashes of foreign rows; until then an export goes to operators only (below) |
| T72 | A person's own act on GitHub (ADR-3726): the page shows a repository they do not reach, or the order acts on it | RA-07 for the page, RA-06 for the order and the question before the write (below) |

- **T72:** today every member of the organization reads the page and orders an act, for every coordinated repository.
  From then on a person outside the reach gets the answer of an unknown repository, whatever right GitHub gives their account.
  Between RA-06 and RA-07 the page still shows the pull request, and no act passes.
  The person can still act on github.com with their own right (section 6).
- **T21:** the person needs the right to write in a workgroup, not archived, that holds the assignment, or the role admin.
  Reading there and writing elsewhere is not enough.
- **T24:** an assignment alone allows no rollout.
  A target made before RA-09 whose repository nobody has named yet still rolls out for its released workgroups without the check of the assignment.
  This detour is open until RA-10, which is deployed only when no active target is unnamed (section 2.13 of the specification).
  A target is sealed for each released workgroup, never with the key of the organization, which every member holds.
  Only an admin's client writes a copy, because the hub cannot tell a changed one.
  What a person who left has kept is taken back only by a new target with a new reader key (section 2.13 of the specification).
- **T26:** `/device/github-events` goes to platform devices only, sealed; section 6 names what operators see.
- **T29:** the chain stays provable (section 6.3 of the specification).

## 4. Existence and contents through what people see

All of these are closed by RA-07 unless another package is named; until then they are open as today.

| No. | Detour | How it is closed |
|---|---|---|
| T30 | Lists of pull requests and repositories, the pages of an owner, single pull requests | filter in the statement; `404` as for an unknown name |
| T31 | Counts, sums, charts, "newest change" times | stored for exactly the reader's reach, and withheld while the reach is stale (below) |
| T32 | Pages, cursors, ETags and live frames that move when a hidden repository changes | built from the visible rows; frames only to people who reach it |
| T33 | Different answers or steps for "not released" and "does not exist" | the same status, code, text and steps in every route and every operation (RA-05, RA-07, RA-08) |
| T34 | Different answer times for the two | the same statement answers both; a difference of a few milliseconds remains and is not treated as a channel worth more |
| T35 | Pull request titles, branch names and check names in notifications, mail, web push and Telegram | the decision per recipient at the time of sending; what was sent before stays with its receiver |
| T36 | A Telegram group or a shared mailbox with people who do not reach the repository | the decision is made for the linked person; **cannot be closed** for other readers of the same chat or mailbox |
| T37 | Search, suggestions and names completed in a form | the same filter |
| T38 | Reports and exports | the same filter when they are made; sealed reports of a workgroup stay with it |
| T39 | Audit views whose detail names a repository | the row is left out; an old row without the record's ID goes to admins and its actor only |
| T40 | Review records, notes, to-dos, results of auto-fix, CI logs and check names | reach of the repository |
| T41 | Lists of test runs and response times of a repository | reach of the repository |
| T42 | Merge grants, ignored entries and other settings that name repositories | entries within the reach |
| T43 | The gain shown before an admission holds names | only to organization admins, who reach everything |
| T44 | A request shows a member whether a private repository exists | RA-08: the requester's own text comes back, whatever exists; only admins see the record |
| T45 | A held task shows it by waiting | RA-05: a missing name waits in the same way |
| T46 | Two workgroups share a repository, and one sees the other through it | a member sees only workgroups they read; people and all workgroups are for admins (RA-02) |
| T47 | The invitation tells an invited person what they will gain | only the inviting admin sees it |
| T48 | Support persons with a release of a workgroup (ADR-096) | they read that workgroup's own contents, as the workgroup decided; the organization's routes are not open to them |
| T49 | An error text, a log line or a metric names a hidden repository | the hub's log names the record's ID, and no metric holds a repository (below) |
| T64 | A milestone counts pull requests of a hidden repository, or its state depends on one | state and figures are those of the reader's reach (below) |
| T65 | An entry on the whiteboard of the organization names it | sealed free text people wrote: **cannot be closed** by a filter (below) |
| T66 | An admin asks for the mapping of a GitHub owner and learns from the refusal that another organization has it | always accepted as "not confirmed"; only the platform operator sees the conflict (below) |
| T73 | Tasks queried, listed or counted by `overview`, `situation` or `work_state` tell a hidden pull request's state | the attention rests on the repositories assigned to the task's workgroup (below) |

- **T31:** a figure is stored per set of repositories, so a number that counts a removed repository is never sent (section 2.17 of the specification).
  A withheld figure says that some membership or assignment of the organization changed in the last seconds, and not which one.
- **T64:** the state over all pull requests is recorded and shown to admins only.
  A notification needs both the recorded transition and the state within the recipient's reach (ADR-1049).
  What remains: a responsible person whose page says "reached" and who gets no notification can guess that something they do not reach is still open.
  It names no repository and no number; severity low.
- **T49:** whether a session can query the hub's own log today could not be verified.
- **T65:** sessions get the rule not to name such a repository there.
- **T66:** section 5.7 of the specification describes the request and its confirmation.
- **T73:** `overview` and `situation` are fields of the task query (`src/agent_hub/tasks/query_fields.py`).
  With `work_state` they are also parameters of the task lists and counters (`src/agent_hub/tasks/routes.py`).
  All three come from the stored attention of a task, which today counts every linked pull request.
  Whoever filters by "waits for its merge" learns the state although no field of the answer shows it.
  From RA-07 on task lists, boards, backlog, saved filters, counts and automation rules read an attention without that pull request, and a value from before a removal counts as none (section 2.14 of the specification).
  Severity until then: low, because it names no repository and the reader already reads the task.

## 5. Changes over time

| No. | Case | What holds |
|---|---|---|
| T50 | An assignment is removed while a task runs | no new access from the commit on, because the decision reads the live assignment (below) |
| T51 | A person leaves a workgroup, or the organization | the prepared reach is not trusted from the commit on (RA-02), so the next request is refused |
| T52 | A repository is renamed or transferred | the record keeps its ID, assignments and rules (RA-01) |
| T53 | A repository is deleted, and another one takes its name | new ID, new record, no assignment (RA-01) |
| T54 | A public repository becomes private | reads as public content fail at GitHub at once; the record follows by event or within 5 minutes (below) |
| T55 | A private repository becomes public | its content is public at GitHub; what the platform knows of it stays filtered |
| T56 | A public fork of a private repository | a commit may be readable through the fork; **cannot be closed** by the platform (below) |
| T57 | A new repository appears | no assignment, admins only (RA-01, from RA-05 on enforced) |
| T58 | The discovery misses an event | the list is read every 5 minutes; an unknown repository is not released, so a miss closes and never opens |
| T59 | The sealed list is empty at the cutover | only the confirmed proposal is assigned; from then on empty means nothing (RA-05) |
| T60 | A list nobody published is taken as empty | it is shown as unknown and never opens everything (RA-03, RA-05) |
| T61 | A repository with sensitive content that everybody reaches today | stays open after the cutover, because today's state is restored; an admin takes it out in the proposal (RA-03) or later |
| T62 | A repository is assigned to the default workgroup | everybody in the organization reaches it, also everybody admitted later; the page says so before the assignment (RA-02) |
| T63 | A revert of RA-05 opens every empty list again | no revert returns to the sealed list; the decision stays in every revert (below) |
| T69 | A revert of RA-06 forgets an `off` and auto-merge merges | the `off` is also in the old table, and a query proves it before the revert (section 10.5) |
| T70 | A revert of RA-07 shows every member everything | the filters are no part of a revert; a faulty route answers `404` to everybody but admins until it is repaired |
| T71 | A revert of RA-09 lets a workgroup without a release roll out again | the check stays, and the migration of the revert retires such a target (section 10.5) |
| T74 | One writer of a workgroup publishes a list with more repositories before the cutover | only what an admin confirmed in person is assigned (RA-03, RA-05; below) |
| T75 | The cutover brings back an assignment an admin removed after the confirmation | a removal is an exclusion by the repository's ID (RA-02, RA-03, RA-05; below) |
| T76 | An old grant, order or use names a repository whose name another one bears today | resolved only by an ID bound to the row (RA-05, RA-06; below) |
| T77 | The cutover replaces unknown or outdated merge constraints by weaker rules | the rules stay undecided and block the hub's merges (RA-04, RA-05; below) |
| T78 | A stricter workgroup gets the repository after its rules were computed | a version of the contributing workgroups makes the rules incomplete at once (RA-04, RA-05; below) |

- **T50:** a registration under way excludes the removal (section 3.5 of the specification).
  A request already at GitHub finishes, and a token already minted lives at most one hour (section 4.6 of the specification).
- **T54:** what was public before was public.
- **T63:** each package has a floor that stays in every revert, also in one of an earlier package (section 10.5 of the specification).
  A runner that got the hub's decision once for a workgroup takes an older hub's answer for none, so a rollback of the hub stops operations and opens nothing.
- **T74:** the list of a workgroup is sealed, so a person of the workgroup publishes it, and one writer is enough.
  Whatever that person adds would become an assignment for the whole workgroup, also after the admins looked at the proposal.
  Therefore an admin confirms one version with its source event, its repository IDs and its exclusions.
  The cutover applies the newest confirmation and can only narrow it: what was added since is reported to the admins and never assigned (sections 2.9 and 10.3 of the specification).
  So a later change by a writer neither opens a repository nor takes the confirmed ones from the workgroup.
  Without the confirmation the severity would be high.
- **T75:** assignments can be removed from RA-02 on, before the proposal of RA-03 exists.
  The removal is kept under the lock for requests, and RA-03 takes it over as an exclusion before the first confirmation is possible (section 2.9 of the specification).
- **T76:** a row without such an ID grants nothing until an admin names the repository; an "off" on it still holds (section 2.14 of the specification).
  Of an ambiguous merge rule only what restricts holds; one that lets the hub merge before Review 2 grants nothing, and both reviews are needed until an admin names the repository or sets its rule anew.
  An admin can also answer "none of these": the row then grants nothing for good, what it restricts stays, and an old review or task link counts for no repository.
  The same name before and after the row is no proof, because another repository can bear it unobserved in between.
  The number and head of a pull request are none either, because two repositories can share both.
  A later read replaces only pure copies of GitHub and resolves no older setting, record, order or rule.
- **T77:** constraints that are missing, stale or disputed stop the hub's merges of a workgroup today, and a published list does not prove them.
  They are checked before the release and again when a workgroup is switched over, under the lock a settings save takes (sections 2.10, 10.2 and 10.3 of the specification).
  During the cutover the block holds for every workgroup of a shared repository; an admin ends it in one step by setting the rules.
- **T78:** every change of an assignment raises the version in its own transaction.
  Until the rules are computed again, a merge also needs the own constraints of every contributing workgroup, and no workgroup is switched over on incomplete rules (section 2.10 of the specification).
- **T56:** GitHub keeps the objects of a fork network together.

## 6. What cannot be closed, and why

1. **Histories.**
   Messages, whiteboards, checkpoints, reports and attachments a workgroup already holds stay readable for its members.
   They are sealed with a key the members have; taking an assignment away does not take back what was read.
2. **Rights at GitHub itself.**
   A person who is a collaborator there reads the repository with their own browser or clone.
   The platform decides about the platform only.
3. **A person's own sign-in inside a tool.**
   A session VM has open internet, and the platform browser and the host bridge can be signed in to GitHub by their person.
   The rules of a session forbid that way and the host bridge refuses `git push`, `gh` and SSH (`src/agent_hub/hostbridge/service.py`), but a page a person opened and signed in to is that person's access.
   The older program `agent` (`src/agent_cli/`) works with the GitHub accounts on a person's own computer, outside the hub.
4. **Copies.**
   Whoever may read may copy: into another repository, a message or a file outside the platform.
5. **Public content.**
   Everybody reads it without the platform.
6. **A manipulated device, until RA-12.**
   A device holds the App's private key and can mint a token without asking the hub.
   RA-05 makes the hub's decision binding for every device that runs the platform's runner; a manipulated one is stopped only when ADR-538 takes the key from the devices (P4 to P6), which RA-12 waits for.
   Severity until then: high in effect, but it needs control over a device of the organization.
7. **Operators of the hub.**
   They read the database, its backups, logs and metrics, and there the webhook deliveries with branch names and titles in the clear (ADR-1937).
   After this rebuild the database also holds in the clear which workgroup works with which repository, because a hub that cannot read it cannot enforce it.
   People with the release of production data or logs are operators in this sense; that release is given for a purpose and audited.
8. **A device's sealed copy of the old list.**
   After RA-05 no current runner reads it, and an older runner is refused.
   A copy can therefore only be stricter, never open anything; it is retired by RA-10.
9. **An organization admin.**
   Admins reach everything by the owner's decision.
   Their assignments, decisions and removals are audited.
10. **A key or token from the agent vault in a work VM or a test VM.**
    Its owner released it to one task for a limited time; what it opens at GitHub is not decided by the hub (T67).
    Severity: medium, because it needs a person's own credential and their own release, and it reaches only what that credential reaches at GitHub.

## 7. What must be tested as an attack

Each line is a test of the named package, beside its acceptance criteria.

- RA-02: a random sequence of memberships and assignments with requests in between; never an answer from an older state.
- RA-02: a person who reads the workgroup with the assignment and writes in another one asks for a write; it is refused.
- RA-02: assignment, access, membership and admin role are removed one by one between the decision and the commit; nothing commits after the removal.
- RA-05: a member of another workgroup, with a personal account that reaches the private repository, tries every `github.*` type with its name, its old name, its name in capitals, as `upstream` and as the head of a pull request; no request with an able credential leaves the device.
- RA-05: an account that may only read writes through a fork whose parent is not assigned, a fork of another account, a fork made during the operation and a record of the connection reported as a fork.
- RA-05: `github.rebase` without `upstream` on a fork whose private parent is not assigned, with a person's account and with a company account's App; nothing of the parent is asked for, also not through the fork.
- RA-05: after the admin confirmed, a writer publishes a list with one more private repository, before and during the cutover; it is not assigned.
- RA-05: an admin removes an assignment before, during and after the cutover of the workgroup; it does not come back without an explicit assignment.
- RA-03: an admin removes an assignment before, during and after the deployment of RA-03; it is an exclusion before the first confirmation.
- RA-05: a repository is renamed and another one takes its name before older rows are resolved; no grant, order or use moves to the new one.
- RA-05: a name goes to another repository and back unobserved, and a row was written in between; it is not resolved.
- RA-05: two repositories have a pull request with the same number and head; no row is resolved by them.
- RA-05: a settings save protects a branch between the check of the constraints and the switch-over; no merge passes on the older values.
- RA-05: a workgroup with one more protected branch, and one with disputed constraints, gets the repository after its rules were computed; no merge passes on the older rules.
- RA-05: while the cutover of a workgroup is not done, its operations are decided as today; from its last step on the sealed list opens nothing more, and a workgroup without a stored state is decided by its assignments.
- RA-05: the registration names another fork than the ask did, one that is not allowed; it is refused.
- RA-05: an assignment is removed at every point between the decision and the commit of a registration; no registration commits after the removal.
- RA-05: for every type that names a repository, a device registers the operation without `repositories`, with a wrong list, with a foreign session and with a foreign ID.
- RA-05: `web.request` with a released vault item names each host of GitHub, also in capitals, with a port and by a redirect; the item is never sent.
- RA-06: the assignment is removed between every two steps of a merge, and so is the write right of the person who asked.
- RA-06: a member with admin rights at GitHub and without reach orders every act of a person, on a hidden and on an unknown repository; the answers are the same bytes.
- RA-06: the assignment is removed between the order of a person's act and the question before the write; nothing is written.
- RA-07: the same member reads the page of the acts for a hidden and for an unknown repository; the answers are the same bytes.
- RA-06: after a revert on a database with an `off` set since the deployment, also on a link made later, auto-merge merges nothing of it.
- RA-07: every value of `overview` and `situation`, alone and negated, in the query of tasks, a board, a saved filter and an automation rule, with and without a hidden pull request; the answers are the same.
- RA-07: an assignment is removed while the job of the figures is stopped; no answer holds a number that counts the repository.
- RA-07: two databases that differ only in one hidden private repository; every answer of every route, every notification and every frame for a member is the same in both, except the missing notification of a milestone (T64).
- RA-07: an admin asks for an owner nobody has and for one another organization has; the two answers differ only in the ID and the name asked for.
- RA-05 to RA-09: each package is reverted alone on a database with all of them deployed, and every attack of this section is still refused.
- RA-08: requests for an existing, a missing and a deleted name by a member, a session and a member of another workgroup.
- RA-09: a rollout by a workgroup with the assignment and without the release, and one with the release and without the assignment.
- RA-10: a rollout of a target without a repository.
