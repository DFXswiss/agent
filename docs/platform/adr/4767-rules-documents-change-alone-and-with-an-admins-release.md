# ADR-4767: Rules documents change alone and with an admin's release

Status: Accepted (2026-12-31), on the owner's order of that day.
It amends [ADR-695](695-auto-merge-per-task-and-pull-request.md) sections 3 and 4, [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) and [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) sections 2 and 4.
It also amends [ADR-1822](1822-an-authorized-agent-tells-the-hub-to-merge-now.md) and [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md).
Two more conditions hold every merge of the hub, and nothing those decisions grant covers them.
Amended on 2027-01-02: an admin of the organization on the platform releases too ([addendum](#addendum-of-2027-01-02-an-admin-of-the-organization-on-the-platform-releases-too)).

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60), [E-66](../KONZEPT.md#e-66), [E-88](../KONZEPT.md#e-88), [E-91](../KONZEPT.md#e-91), [E-93](../KONZEPT.md#e-93), [E-102](../KONZEPT.md#e-102), [E-108](../KONZEPT.md#e-108)
- Deviates from DESIGN.md: no
- Summary: a pull request changes the rules documents of its repository alone or not at all, and the hub merges such a change only after an admin of the repository released exactly this pull request at exactly this head.

(Numbered after its pull request, `adr/README.md`.)

## Context

The rules documents of a repository say how people and agents work in it.
An agent that writes a pull request can change them beside its code, and the hub merged such a change like any other: under a merge grant, a merge order, the setting that the hub merges every finished pull request, or as a merge owner's pull request.
A reader of a large change easily misses the changed rule, and nobody with a say over the rules had to see it.

## The rule

It holds for every repository, and no organization, repository or person can set it differently.
Its text is `docs/a38.md`, "Rules documents", which [E-108](../KONZEPT.md#e-108) links; this record says how the hub enforces it.

1. The rules documents are every file below the top-level directory `rules/` and the root files `CONTRIBUTING.md`, `REVIEW.md` and `AGENTS.md`, and nothing else.
2. A pull request changes rules documents alone, or it changes none.
3. Every pull request that changes a rules document needs the explicit release of an admin of the repository, given for exactly this pull request.
   The admin may give it through their AI agent.
4. There is no general release: no setting, grant, mode, order, period or release of a task, a repository or a base covers one.

## Decision

### 1. Two conditions of the hub's merge

- `rules_mixed`: the head changes rules documents and other files.
  Nothing lifts it; the author splits the pull request.
- `rules_release`: the head changes rules documents alone, and no admin of the repository released exactly this head.
  Only a release (section 2) lifts it.
- Both are ordinary conditions in the one ordered list of `agent_hub.automerge.conditions`, right after `protected_path`, so every place that shows why a pull request is not merged shows them: the page, the decision tree, `pr show`, `pr merge`, the merge request and what a task is told.
- The merge executor asks for them again by itself (`agent_hub.automerge.rulesrelease.held`): in its second check, in each look at a request in GitHub's merge queue and right before every send, for every origin of a request and whatever the assessment said.
  A lifted condition of the assessment therefore merges no rules document.
- The kept fact `rules_files` is worked out where `protected_path` is, from the same list of changed files: `none`, `only` or `mixed`.
  Both paths of a rename count, and paths are compared letter by letter as git names files.
  Moving a rules document out of its place is therefore a mixed change.
- An unknown list of files holds as strictly as `rules_mixed`, because no release may pass a list nobody read, and is shown as not known in the decision tree.
  Since 2027-01-01 its reason is `files_unread`: the hub does not know every changed file of the head.
  Before, such a head was named `rules_mixed`, or `protected_path` unless a merge owner opened it, though nobody knew that either was true.
  `files_unread` is no third condition: the same two conditions hold the same heads, only their name is the true one while the files are not known.

### 2. The release

- `POST /v1/orgs/{org}/pulls/{owner}/{name}/{number}/rules-release` with the head stores it in `hub.rules_release`: the person, their GitHub account, the repository, the number, the head, the time, and the agent or session it came through.
  The audit row is `pr.rules_release`.
  The hub deletes no release and changes none (rule E-66).
- **Who.**
  The person is the user of the signed request, never a name an agent hands over.
  Since 2027-01-02 an active admin of the organization the repository belongs to counts as an admin without any GitHub account (addendum); what follows holds for everybody else.
  They count as an admin only when GitHub gives their confirmed account the role `admin` in this repository, as the hub read it itself in the last 15 minutes (`hub.github_right`, [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md) point 5, [ADR-3819](3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md)).
  A missing or older reading refuses the release and names why; no request and no merge reads GitHub (rule E-93).
- **Through whom.**
  The person's local agent and their hosted orchestrator pass it on with `agent-platform pr release-rules --repo <owner>/<name> --pr <n>`, and the hosted orchestrator also with the operation `github.release_rules`.
  An agent that acts as a session is refused, and so is the operation from every session but the main one of a hosted orchestrator, whatever its rights profile says.
  A session can therefore not release the change of the rules it wrote.
- **For what.**
  It counts for one repository, one number, one head and one base, as long as the role it rests on holds.
  Every new head needs a new release.
  Since 2027-01-01 every push the hub saw ends it for good, also when the head comes back to the released commit, and so does another base.
  `hub.rules_release_scope` keeps for each release its base and the generation of the head, a number in the row of the pull request that every new head raises (`hub.core_pull.head_generation`); it counts only while both are still so.
- **What follows.**
  The store signals the hub's decision, and the hub merges the pull request once every other condition holds.
  The release lifts `not_admin` and `not_eligible` for this pull request and head, as a merge order does, and nothing else.
  Both reviews, the checks, a protected path, a hold and every other condition stay.

### 3. What stays

- A person who merges exactly this pull request with their own GitHub account acts as GitHub lets them, also past these two conditions when they name them ([ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md)).
  An admin's own merge is the release by that act.
- The protected paths of ADR-695 section 4 stay as they are, beside this rule.
- Ready and the light checks do not wait for the two conditions; only the merge does.
- A release pull request of the release automation, from a branch of the repository itself, is not asked: it carries what was merged into the integration branch under this rule before.
  Since 2027-01-01 the kept fact `release_automation` says so: the release automation's account opened it from the repository's own branch, on a pair of `docs/a38.md` that lies on the repository's release path.
  That account is `github-actions[bot]`, the author [ADR-758](758-three-environments-each-follows-its-branch.md) names and `platform-release-source.yml` demands.
  One that a person or a session of the platform opened on the same pair is asked like every other, also when the session's author is the platform's App.
- The coordinator waits for no person while the files are not known: the hub reads them again within its own hour, and then the session gets a job, since it alone can split a list GitHub never gives whole.

## Decisions and their reasons

- **The exact head, also after a merge of the base.**
  The executor merges exactly the head it checked.
  A release says what its giver saw, and a merge of the base with a conflict in a Markdown file is just where the text of a rule can change unseen.
- **An admin of the organization on the platform is no admin of the repository.**
  Replaced on 2027-01-02 by the addendum below; the reason of then was:
  The rule speaks of the repository, and the platform already takes that right from GitHub for a person's own acts.
- **The release stands in for an admin's pull request and for a class.**
  An admin decided on exactly this change, which says more than who opened it or what kind of change it is.
  Without that, the release of a member's pull request would lead to no merge.
- **The right is asked again at the merge.**
  Whoever lost it between the release and the merge no longer has a say over the rules, so the release stops counting and counts again only if the right comes back.
- **The head has a generation, neither a time nor a count.**
  The hub's processes have clocks of their own, so a time could place a push before the release that came after it.
  A count of the pushes in the change feed would be exact, but it reads rows that are never deleted and grow with every push.
  The generation is one number in the row of the pull request, compared by key.
- **The database raises the generation, not the code that writes a head.**
  A trigger does it in the same statement as the new head, so it also holds for a hub of the release before that runs beside this one during a rollout or again after a rollback.
  Increments in the writers of this version alone would miss the pushes that hub handles, and a release could then count again.
- **An operation's outcome is kept with the operation.**
  The audit row `operation.accepted` of a `github.release_rules` keeps when the release it answered was given or why it was refused, as it does for the work of a to-do operation.
  A repetition answers that by the operation's ID, also after a restart of the hub, and never the release of another operation.
- **The scope is a table of its own beside `hub.rules_release`.**
  The unique key of that table stays, because the hub before this version writes by it during a rollout and after a rollback.
- **Both migrations lock `core_pull` and `rules_release` together, first.**
  A release reads the one and then writes the other, so a migration that holds `rules_release` and waits for `core_pull` can end in a deadlock with it.
  The lock step of the release covers only a run it is part of; a database that follows develop ran it before.
  So each of the two migrations takes both tables itself, in the way of that step: without waiting, given back while a request holds one, and for at most 60 seconds.
- **The operation needs the head.**
  The hosted orchestrator shows its user a head and passes on their word for that one; the command takes the head the hub keeps when none is named and answers which one it was.
- **A repository several organizations of the person list refuses the operation** (`several_orgs`), because it would release none of the two for certain.
  The command names the organization and works there.
- **A draft may be released.**
  The release is about the content, and Ready changes none.
- **Outside the core repositories a mixed pull request is held as well, and one that changes rules documents alone waits for a person.**
  The hub keeps no rights of accounts there and reads none in a request, so it cannot judge the admin.
  The admin merges it with their own account.
- **Two reasons in place of one**, because the way on differs: split the pull request, or get the release.
- **No feature switch.**
  The conditions hold as soon as the hub runs this version.

## Limits

- Text the hosted orchestrator reads could trick it into passing on a release its user never gave, as it could with a merge.
  The exact head, the admin check, the audit row and the orchestrator's own rule to do it only on its user's word limit that; nothing proves the user's word to the hub.
- No page releases yet: an admin without an agent merges the pull request with their own account on its page.
- A pull request no open task links and no merge owner opened the hub does not take up by itself, released or not, as without this rule: after the release a person asks for its merge (`pr merge`).
- A release cannot be withdrawn before the merge; a new head or an auto-merge set to `off` stops it.
- A release from before its scope was kept counts for nothing; the admin gives it again.
  So does one that a hub of the release before stores while it runs beside this one.
- An operation that a hub of the release before registered keeps no outcome.
  Its repetition answers `first_refused` here, and a new operation gives the release.
  While such a hub still runs, a repetition that reaches it is answered by its own older rule; that answer changes nothing, and what may be merged is decided by the kept release alone.
- A pull request moved to another base and back at the same head has its release again: head and base are what was released.
- A push the hub never saw, because the next one followed before it heard of the first, ends no release; the head it then sees is the released one.
- Facts of a head built before this version name no `rules_files` and hold as `files_unread` until the hub builds them again, at the latest ten minutes later.

## Alternatives

- A comment or an approving review on GitHub as the release: rejected, because the hub would have to tell an agent's comment under the person's account from the person's.
- The protected paths of ADR-695 with the rules documents in them: rejected, because a merge owner's exemption lifts them and because they forbid the release through an agent.
- Asking only in the assessment: rejected, because each new exemption there would have to know these two conditions.

## Consequences

- An author splits a change that touches rules documents and code into two pull requests.
- A guard (`tests/platform/hub/automerge/test_rules_documents.py`) turns red when a switch of the conditions or a list of lifted conditions starts to cover one of the two.
- Raising the version of the decision engine ends merge requests that wait at the rollout (`policy_changed`); the hub or their requester asks again.
  The two conditions raised it to 9, and their change of 2027-01-01 (a release counts for its push and base, and on a release path only the release automation's pull request is not asked) to 11; revision 10 is another change.
  So a request that a hub of the release before pinned under the older rule is never merged under the new one.

## Addendum of 2027-01-02: an admin of the organization on the platform releases too

Decided by the owner on 2027-01-02.
It replaces the point "An admin of the organization on the platform is no admin of the repository" above.

**The rule.**
An active admin, on the platform, of the organization a repository belongs to releases its rules pull requests.
They need neither the role `admin` on GitHub nor a connected GitHub account.
GitHub's role `admin` in the repository, as section 2 describes it, stays the second way; one of the two is enough.

**Which organization a repository belongs to.**

- That an organization lists a repository proves nothing.
  `hub.core_repo` has one row per organization and name, so two organizations can list the same repository.
- The proof is GitHub's own answer on the organization's installation of the GitHub App (`GET /installation/repositories`), kept in `hub.installation_reach`.
  GitHub names a repository there only where the App is installed on the account that owns it, and the hub holds its installations for one organization of the platform ([ADR-1759](1759-one-github-app-for-dfx-agent.md) section 1, [ADR-1778](1778-github-access-is-the-organizations-decision.md)).
  Only the hub's synchronizer writes that table, and only for the organization its installation is bound to (`agent_hub.pulls.linked.keep_installed`); no request and no setting writes it.
- So the release asks for three things at once: the repository's row of the organization named, the person's row as its active admin, and the name of the repository in that organization's reach.
  An admin of an organization that only lists the repository fails the third and is judged by GitHub's right like everybody else.
- While no organization has such an answer, nobody releases by this way.

**How long it counts.**

- The row of `hub.rules_release` then names no account (`account_id` and `role_read_at` null).
- Every decision and the merge executor, right before the write, ask the role and the reach anew by the same condition (`agent_hub.automerge.rulesrelease.by_org_admin`).
  Whoever is no longer an active admin of the organization has no release any more, and neither has a repository the installation no longer reaches.
- The reach has no age limit, as for the re-run of [ADR-3800](3800-re-run-of-workflow-runs-in-every-repository.md).
  A failed ask keeps GitHub's last answer, and the hub writes the merge through that very installation, so one that is gone merges nothing.
- A release rests on the one role it was given with.
  Who has both roles and loses the one in the organization releases again with the other.

**The audit** names the role in `basis`: `org_admin` or `repo_admin`.

**What stays.**
One pull request, one head, one base, the end with every push and with another base (`hub.rules_release_scope` keeps a row for such a release too), both reviews, the checks, `rules_mixed`, and that no session releases by itself.
The other acts on GitHub (a person's own merge, approval and closing, ADR-3726) still need the person's own GitHub account.

**Older hubs.**
The hub of before writes only rows with an account and joins the right of that account, so it counts no release of an admin of the organization: it holds the pull request.
