# ADR-1661: The hub orchestrates pull request events, and employees write through the Agent

Status: Proposed (2026-12-18).
Builds on [ADR-1316](1316-hub-work-runs-only-on-the-hub.md), [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md), [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) and [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md).
It weakens no condition of [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md), [ADR-1276](1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md), [ADR-1298](1298-no-ready-before-review-1-and-review-2.md) or [ADR-1065](1065-a38-test-and-review-protocol.md).
Nor of [ADR-1458](1458-a-merge-queue-checks-every-merge-into-develop.md) and [ADR-1471](1471-a-merge-queue-on-develop.md), the merge queue of `develop`.
Amended on 2026-12-18 by the owner's decision that no GitHub role, ACL, ruleset or setting changes for hub-only merges ([hub-only-merge-github-enforcement.md](../runbooks/hub-only-merge-github-enforcement.md)): part 5 moves nobody to Triage, and people keep their GitHub roles.
The statements below about Triage (the mandate quoted as it was, part 5, step 4 of the order and the employee's role) describe the mandate before that decision.
Amended on 2026-12-19 by the owner's decision that every GitHub function of the Agent runs under the one existing App "DFX Agent" (6080269): the hub's write credential below is a key of that App made for the hub, not the separate merge App of #1682.
Amended on 2026-12-19 by the owner's rule that DEV and STG are development environments with no real access to the DFX repositories and that the real `dfx-agent` App is PRD's alone.
Amended again on 2026-12-19 by the owner's clarifications that features keep working in every environment and that access to a repository is a decision of the organization, never of repository code; they replace the environment lists the first amendment of that day put into the code.
The orchestration's jobs run alike in every environment; the shadow reads only the hub's own tables, and the writes go only through the writer the hub's start registered for the pull request's own organization (`live.OrgWriters`), over that organization's existing installation and its authorized repository scope.
DEV and STG get no real DFX access because their own organization configuration registers no real writer, not because of a list in the code; a writer never writes for another organization, and an intent whose repository belongs to another organization is recorded `refused:foreign_org` and never written.

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-76](../KONZEPT.md#e-76), [E-60](../KONZEPT.md#e-60), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: Part 3 of the hub-only merge.
  The hub takes GitHub's events and its own reconciliation as background work and plans every side effect of the pull request process as an idempotent intent: review orders, CI dispatch and its recovery, cancellation, Ready, draft holds, release routing, an explaining status and the merge request it hands to the single merge executor.
  In a migrated repository no GitHub comment, label or bot record carries command authority; evidence still counts only after validation, and holds only restrict.
  A Triage employee publishes a signed draft and updates a feature branch through the Agent, without a write token and never on a protected ref.
  Everything ships off and unreachable until the shadow comparison shows parity.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner's mandate of 2026-12-18 for the hub-only merge, quoted from the task's order; the list of repositories is replaced by the reference to the core repositories of `src/agent_hub/pulls/core_repos.json`, which names two of them by alias only:

> DFX Hub alone coordinates and executes all normal PR merges, including releases, across [the core repositories].
> Employees use Agent with scoped internal authority, or explicit policy permits unattended merge.
> GitHub humans Triage only except narrowly designated outage administrators.
> No GitHub commands, direct employee writes, session merges or independent automation.
> Preserve every guard safety property and existing stricter release/security rules.

The work is split into six tasks of the same owner, each with its own pull request:

- Part 1, the decision engine: the policy assessment of one head, its parity with the A38 guard and the shadow comparison.
- Part 2, internal authorization and the single merge executor: rights, grants, requests and the one installation that writes protected refs.
- Part 3, this ADR: the event and coordination adapters between GitHub and the hub, and the employee write path.
- Part 4, the Agent UI and CLI.
- Part 5, GitHub enforcement and the move of people to Triage.
- Part 6, the migration of the consumers and the retirement of the guard.

What exists already and stays the base of this part:

- The webhook route stores every delivery once, checks its signature and refuses a replayed delivery ID (`agent_hub.webhooks.routes`).
- The reader of ADR-1137 keeps every pull request of the core repositories and reconciles them every 60 or 300 seconds (`agent_hub.pulls.reader`).
- Auto-merge builds the facts of a head (`agent_hub.automerge.hubfacts`), and the coordinator of ADR-1417 sequences reviews, fixes and checks for a task in its working mode.
- The core repositories and their branches are listed in `src/agent_hub/pulls/core_repos.json`; two of them by alias only, so no private name enters this public repository.

## Decision

### 1. Ownership

- This part owns the package `agent_hub.prflow`: the trigger inventory, the event fold, the release chain, the planner and the policy of the employee write path.
- It consumes the assessment of exactly one head from part 1 (`plan.Assessment`) and hands merge requests to the executor of part 2 (`plan.Intent` of kind `merge_request`).
- It owns neither the assessment nor the merge: the planner never decides whether a head is good, and it never merges.
- The contracts it consumes are named in its code as dataclasses, so the other parts can implement against them now and the names can be aligned before any switch.

### 2. The GitHub triggers and their authority

`agent_hub.prflow.triggers.TRIGGERS` lists every kind of GitHub input that starts, permits or holds something today, each with the places that act on it and whether it acts today (`acts_today`).

- Comment commands: `/agent-ci run <head> [<check> ...]` of the CI controller, and every other slash command.
- Labels: `ci` (the CI gate of ADR-902 and ADR-1145); a label `waits-for:<login>` triggers nothing (ADR-1517, amendment of 2026-12-27).
- Evidence markers: `A38-REVIEW:v1`, `DFX-LOCAL-CI:v1`, `A38-RELEASE-RECORD:v1`, `A38-VISUAL-REVIEW:v1`.
- Bot records of the guard: `PR-GUARD:A38:v1`, `PR-GUARD:LIFECYCLE:v1`, `PR-GUARD:CI-AUTH:v1`, and the reporting records `PR-GUARD:APPROVAL:v1`, `PR-GUARD:CI-CANCEL:v1`, `PR-GUARD:CI-MANUAL:v1` and `PR-GUARD:CI-RESULT:v1` (section 8).
- Commit markers: `[skip ci]` and its variants, and the trailer `skip-checks: true`.
- Events: a person's Ready click, a GitHub approval, `issue_comment`, `workflow_dispatch`, `workflow_run`, `pull_request`, `schedule` and the guard's schedule (section 8).
- The repositories that install the guard run its workflow on `issue_comment`, `workflow_run`, `workflow_dispatch` and a schedule (`docs/a38-guard.md`, section "Statuses and events"); the same entries cover them.

In a migrated repository the rule is: a GitHub input may restrict, never grant (`triggers.authority`).

- A command, the label `ci`, a bot record, a skip marker, a Ready click and a GitHub approval carry no authority: the hub decides from its own facts, and an employee asks through the Agent.
- An evidence marker counts only as evidence, which part 1 validates (poster, head, parser) before it counts; it never starts anything by itself.
- A hold any person can set keeps being honoured, since a restriction cannot widen what is allowed.
- An event only tells the hub to read again; the reconciliation covers a lost one.
  Amended on 2026-12-22: [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) section 3.2 proposes that an event carries the fact wherever its payload is complete, and that GitHub's list of deliveries covers a lost one.
- A comment longer than GitHub's limit is read from its first part only and never acts.

Until a repository is migrated, nothing changes: the switch of the migration is part 5's, and part 6 retires the guard.
`tests/platform/hub/prflow/test_triggers.py` fails on a workflow of this repository that a comment, a review, a label, `pull_request_target`, `repository_dispatch`, `workflow_run` or `workflow_dispatch` starts and that the inventory does not name, and on an evidence marker a workflow reads that it does not name.
The workflow files of the other core repositories are not scanned here; part 5 checks them per repository before the migration.

### 3. Events: duplicate, out of order, lost and hostile

- `events.fold` takes one delivery into a view of the pull request; `events.reconcile` takes the reader's snapshot, which wins over every event it is newer than.
- A delivery ID the view saw is a duplicate and changes nothing.
- A pull request event older than the view's newest state is stale and changes no field.
- A check, status, run or comment of another head changes nothing.
- A newer head keeps the head it left, so its runs are cancelled.
- A newer snapshot that differs from the view repairs it (`recovered`): lost events never leave a wrong state longer than one reconciliation period.
- `events.parse` checks every field before it enters a view; one field out of form refuses the whole event.
- A pull request event of the same second as the view whose state differs (another head, or the same head with another draft state, labels or base) changes nothing and marks the view `tied`; GitHub's time counts whole seconds, so the reconciliation or a newer event decides, and the planner plans nothing for a tied view.
- A pull request event carries the whole state, so any order of the same events ends either in the same view, apart from which intermediate head gets a cancel, or in a tied view that plans nothing.
- The planner is a function of the view and the assessment only, so the same final view yields the same intents.

### 4. Release routing from the listed branches

- The release chain of a repository is its listed branches in their order (`routes.Chain`): `develop`, `staging`, `main`; `develop`, `main` for a repository without `staging`; `main` alone for the repository that works on its default branch.
- A release step is a pull request of the repository from one branch of the chain to the next.
- The hub never merges a release step on its own: its merge request carries `needs_person`, and only a person's approval or an explicit policy of the executor releases it.
- Production stays under the one valid approval of ADR-758, and every stricter release rule of ADR-1065 stays.
- A repository whose trusted lifecycle names no light check for a base is assessed `not_required` by part 1; the planner then dispatches nothing and waits for nothing, so `main` without CI keeps working.
- Every other pull request into a later branch of the chain, a back-merge of a chain branch and a stacked pull request into a feature branch are no route: the hub plans only their explanation.

### 5. The planner and its intents

`plan.plan` is pure: the view, the assessment of exactly the view's head, the chain, what the hub recorded and the time go in; intents come out.

- `ci_cancel` cancels the runs of a head the pull request left, and of a closed or merged pull request; never the push runs of a chain branch.
- `draft_hold` returns a Ready pull request with a hold to draft.
  Amended on 2026-12-28: it is only ever a record; the hub does not write it ([below](#addendum-a-draft-hold-is-not-written-and-the-hubs-own-statuses-are-no-checks)).
- `status` writes the explanation on the context `agent/hub` whenever it differs from the one the head shows, so an explanation that comes back is written again.
  An explanation about a person or an account instead of the code (`live.INTERNAL`, `held:...`) is written as `not_merged_yet`; the reason stands only on agent.dfx.swiss (ADR-1517 section 8).
- `ready` never follows a recorded `ready` on the same head, so a view that has not caught up gets no second one, and a person who returns the pull request to draft is not overridden.
- `draft_hold` follows a recorded `draft_hold` on the same head only once a view of the head showed its draft (changed by section 8), while a hold that clears makes the pull request Ready again.
- `review_1`, `review_2` and `fix_review` order the review runs and their fixes, as the coordinator's jobs do today.
- `ci_dispatch` starts the light checks of the head once per open cycle (changed by section 8), after a clean Review 1 (ADR-902), never for a fork's head and never for a chain branch.
- `ci_approve` approves the initial runs GitHub holds for a fork's head once per head and open cycle, where the hub's own facts allow it as the guard's `workflow_approval` does (the addendum of the fork run approval below); it starts and re-runs nothing.
  Since #5132 it is never planned for a repository whose light checks the platform runs itself (`coordinator.light.PLATFORM`, DFXswiss/backend): no runner takes the GitHub runs an approval would release.
- `conflict` orders the base merge of the coordinator (ADR-1417, ADR-1469) once per head when GitHub reports a conflict for exactly that head, which only the reader's snapshot carries; nothing else is planned for the head.
- On DFXswiss/agent the ten-minute automatic budget leaves retries to a person (ADR-1467 section 2).
  A failed run gets `fix_checks` directly.
  The GitHub writer refuses earlier queued `ci_rerun` and `ci_recover` writes for this repository.
  Amended on 2026-12-31 (#4696): a start that brought no run gets the one `ci_recover` there as well (detail `no_run`), while the records decide.
  - Reason: nothing ran, so it is no retry and costs no second budget; before, a start GitHub answered with a server error or not at all left the head without checks until a person came.
  - It is planned only on facts that prove a light workflow without a run two minutes after the start (`runs.KNOWN_AFTER`), and is sent only on fresh facts of the head.
    The facts keep until when they prove it (`hub.core_pull_facts.proven_at`, #4770): where the webhook mirror answered the workflow runs, as far as GitHub's lists of deliveries were compared, less `mirrored.PROVEN_S`; else the time the build was taken, since it asked GitHub itself.
    Before, a fixed 355 seconds before the build passed for it, which a comparison over several passes, as after a long outage, exceeds.
    A renewal without a build moves it as far as the lists are compared by then, and facts without it prove nothing.
    The question `ci_lost` after the recovery needs the same proof about the recovery, so a run that exists leads to neither.
    A quiet head is built again before its facts are too old to decide on (`hubfacts.MAX_AGE_S`), so the proof comes without a change of the pull request.
    Amended on 2026-12-31 (#4863): the build remembers which of the two gave the list of the head's workflow runs (`hubfacts.Used.runs_mirrored`).
    A list the mirror proves but cannot give, because it lacks the time or the file of a run, comes from GitHub and so proves up to the time the build was taken.
    While a long comparison of the lists goes on, several builds the mirror answered may prove too little; only one that proves until two minutes after the start ends the wait.
    Amended on 2027-01-01 (#4916): the recovery keeps the time its facts prove (detail `proven_at`) and is put off while the newest facts prove less (`live._proves`).
    Before, a build the mirror answered between the plan and the claim could lack a run the plan had seen, and the recovery started that workflow again.
    A recovery recorded without that time needs facts that prove the time of its record.
  - It starts only the workflows without a run (`live._ran`); a run that ended with `startup_failure` ran no job and counts as none (`checks.without_job`).
  - When it brings no run either, `ci_lost` follows, and where the hub leads, the coordinator orders its job on it at once ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md)).
- `ci_rerun` re-runs a red light check once per head where ADR-1467 allows it; `fix_checks` follows only for a red attempt newer than that re-run, 15 minutes after it was carried out, or at once for a red run that may not be re-run.
- An unreadable light state asks a person, and Review 2 waits for green light checks, as today.
- An event that moves the head or changes the base clears the conflict flag, since GitHub has not judged the new pair yet.
- `ci_recover` dispatches once more when the assessment still reports no light run `CI_WAIT_SECONDS` (600 s) after the dispatch, also when a run of the head was seen and is gone (changed by section 8); the next wait after the recovery was carried out records the question `ci_lost`, which no code sends to a person yet.
  Amended on 2026-12-28 (#3643): the same question follows at once when every attempt of the dispatch or of the recovery was lost (`plan.TRIES`), so no head without light checks ends in silence.
  It is also recorded for the pull requests whose light checks start without a review (`measured.kept`, `unled.kept`), and on the kept facts alone, whatever their age, when every attempt of the dispatch was lost (`plan.record_dispatch`, #3667).
  Amended on 2026-12-24: while the switch `hub_leads_pulls` is on and the records decide, a red head that only the time limit of its light jobs ended gets one `ci_recover` of its own (detail `reason` = `time_limit`), also in DFXswiss/agent, whose other retries stay a person's.
  That start is the head's one retry: a head still red `RERUN_WAIT_SECONDS` after it is fixed without a `ci_rerun`; it is no recovery of a lost one and leads to no `ci_lost`.
  It is sent only on fresh facts of the head, never on the kept ones that may start a head without any light run, and waits without them.
  Amended on 2026-12-31 (#4696): a proven failure of a runner or of GitHub counts like the time limit ([ADR-1467](1467-coordinator-triage-of-red-checks.md) section 2).
  Amended on 2026-12-31 (#4916): that start leaves out each light workflow that already passed on the head, by the kept facts alone (`check_details.PASSED`).
  Amended on 2027-01-01 (#5155): it also leaves out each light workflow that still runs on the head (`check_details.RUNNING`), so none runs twice.
  A run that lost a job already cannot pass any more, so its workflow does not count as running and is started again at once.
  A workflow left out because it still ran, and lost the same way later, gets one further `ci_recover` with the same reason (`plan.RESTARTS`).
  That one follows only while no lost workflow was started once more yet (`check_details.FIRST_LOSS`), by facts proven until `runs.KNOWN_AFTER` after the start before it; so each light run is started once more at most.
  Amended on 2027-01-02: it also waits until `CI_WAIT_SECONDS` after the start before it, as the recovery of a start without a run does, since the run of that start may show late.
  A workflow that start brought no run of by then, as after one GitHub refused, gets the further one too: nothing ran, so it is no second retry.
  Amended on 2027-01-02 (#5601): the facts of the further start must be proven until the end of that wait, no longer only until `runs.KNOWN_AFTER`.
  Before, a run that began within the wait and whose webhook came late was missing in the facts, and its workflow was started twice.
  While only that proof is missing, the head waits for it until `RERUN_WAIT_SECONDS` plus `CI_WAIT_SECONDS` (25 minutes) after the start before it; then `fix_checks` follows.
  Only a check run with a known check suite counts a workflow as stopped, so two missing IDs never match.
  Since then a lost second run without a suite no longer shows in `check_details.FIRST_LOSS`, so the further start also leaves out each workflow that ran more than once (`check_details.RETRIED`).
  Amended on 2027-01-02 (#5713): every attempt of a run counts as a run there and in `check_details.FIRST_LOSS`, but for the last attempt of a run that ended without a job (`checks.without_job`).
  GitHub's list of the runs says only what became of the last attempt, so every earlier one counts.
  Since #5739 the earlier attempts count also when the last one was skipped; before, the whole run was left out and its workflow could run a third time.
  A workflow whose second run could not start therefore still counts as lost for the first time and gets the further start, and one that was re-run under the same run ID and lost again does not.
  The claim of the further start asks for the proof until the end of the wait again (`live._waited_out`), so one planned before #5601 on an earlier proof waits for newer facts.
  A workflow counts as running also while a stopped run of it may be the newest as well (no time tells which one is) and another that may be it still runs.
  The coordinator waits `RERUN_WAIT` for it as for the first one before it orders a fix (`machine._second_start`).
  Amended on 2026-12-28 ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "Whether the hub leads is a setting of the workgroup"): the switch `hub_leads_pulls` is gone, and the setting `hub_leads` of the workgroup of the pull request's responsible task decides in its place.
  A pull request without a responsible task counts as not led.
- `ready` marks a draft ready when the assessment allows it under ADR-1298.
- `merge_request` hands a Ready pull request whose assessment allows the merge to the executor, which revalidates everything at execution.
- Every intent has a key of the pull request, the head, the kind and the attempt, so a repeated plan records nothing twice.
- GitHub writes beyond the pass's budget are deferred, cancellations and holds first; a rate-limited pass never half-applies a transition.
- The merge queue stays: the executor enqueues where a ruleset requires the queue, `platform-pr-check` keeps running on `merge_group`, and no intent waives an actual test.
  Since the owner's order of 2026-12-21 ([ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), correction) no merge queue of `develop` is applied, so no such run starts there.

### 6. Rollout behind safe defaults

1. Pure code, unreachable (this pull request so far): nothing calls `agent_hub.prflow`.
2. Shadow: a hub job records the intents of every pull request of the core repositories in an append-only table, behind the switch `hub_pr_orchestration` (`src/agent_hub/features.json`); it writes nothing on GitHub.
3. Parity: part 1's shadow comparison lists every difference between the recorded intents and what the guard, the CI gate and the coordinator did; zero unexplained differences per repository before step 4.
   How the comparison works is the addendum "The parity comparison"; its evidence is still missing.
4. Live per repository: the executor of part 2 carries out the intents of a migrated repository; part 5 moves people to Triage; part 6 retires the guard.
5. Rollback at every step: switching the repository or the switch off stops the intents; the guard and the gate stay installed until part 6 removes them.

The job of step 2 runs outside every request, each pull request in a statement of its own, and every statement it adds is measured at the hub under [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md); an overrun is a priority 1 defect, never a raised limit.

### 7. The employee write path

`writepath.check` decides one write of an employee, deny by default.

- The employee holds Triage on GitHub and no write token; the Agent checks the request and hands an allowed one to the hub, which writes it with its own operation scope of the agent's one existing GitHub App installation (`dfx-agent`, the owner's decision of 2026-12-19); no person, device or session holds the credential.
- The grant is part 2's record and is revalidated at every request: missing, revoked or ended grants, another actor, organization or workgroup, another repository or action are refused.
- A request ID is used once, and a request older than five minutes is refused.
- Only a plain feature branch is written: a branch of the chain or a case variant of one, a branch the repository protects, a merge queue branch and a release branch are refused, and no grant lifts that.
- A draft opens only into the chain's integration branch and only on a new branch.
- An update names the head the employee saw and is a fast-forward to exactly the checked commit; a moved branch is refused (`stale_head`).
- Every commit must be verified by GitHub.
- The employee's Agent session creates the commit as objects through the installation with GitHub's Git data API, which moves no ref, signed with the employee's own key.
- The request names only the wanted change; the branch's head, the fast-forward, the source repository, the commits with their verification and the changed paths the hub reads itself from GitHub right before the check, never from the request.
- A read GitHub cut (its compare lists at most 250 commits and 300 files without an error) is refused (`compare_incomplete`), so no commit or path escapes the checks.
- A change of `.github/`, a workflow, an action, the owners file or the trusted pipeline files is refused: it needs a person's reviewed path.
- A fork's head is never pushed into a branch of the repository, where its workflow files would run with the repository's secrets; the planner gives a fork's head no CI either.
- A path that is no plain repository path (absolute, with a `.` or `..` segment, a backslash or a control character) fails closed like a protected one.
- Since the employee cannot change `.github/`, the branch keeps the workflow files of its base.
- The light checks still run the scripts of the employee's branch after Review 1, as they run a session's today; a light workflow therefore holds no deploy or production secret, which part 5 checks per repository before the migration.

### 8. Addendum of 2026-12-18: the findings of Review 2

The second review of this ADR's first pull request found seven defects, and the second review of its follow-up five more; the follow-ups change the behaviour as follows.

- Triggers: the inventory also names the comment event (`event:issue_comment`) that starts `ci-after-review-1.yml` (until 2026-12-26 also the release gate), the workflows `pull_request` and `schedule` start, and the guard's reporting records `PR-GUARD:APPROVAL:v1`, `PR-GUARD:CI-CANCEL:v1`, `PR-GUARD:CI-MANUAL:v1` and `PR-GUARD:CI-RESULT:v1`, none of which acts today.
- The trigger test reads the `on` of every workflow as YAML in every form and compares the inventory both ways with the events of the workflows and with the record markers of the workflows and of `src/agent_cli`.
- Draft holds: a recorded hold is repeated no more only until a view of the head showed its draft (`Done.transition_shown`); a person's next Ready click on the same held head is returned to draft again.
- CI recovery: a light check that the assessment still reports `missing` `CI_WAIT_SECONDS` after the dispatch is recovered once, also when a run of the head was seen and is gone.
- `Done.recovered` means the recovery was carried out, and `ci_lost` is asked only `CI_WAIT_SECONDS` after that.
  Amended on 2026-12-28 (#3643): it also comes without a recovery that was carried out, at once when every attempt of the dispatch or of the recovery was lost (section 5).
  In DFXswiss/agent it comes `CI_WAIT_SECONDS` after the dispatch while the records do not decide, since no recovery follows there then.
  Amended on 2026-12-31 (#4696): while the records decide, the one recovery of a start without a run follows there too, and the question comes after it as elsewhere (section 5).
- A pull request reopened on the same head starts a new open cycle (`View.cycle`); `ci_cancel`, `ci_dispatch`, `ci_recover` and the `ci_lost` question carry it in their keys, so the reopened pull request gets new CI.
- Events: a snapshot of exactly the view's second decides only when its read began (`View.read_at`) after the view's newest pull request event arrived at the hub (`View.arrived_at`, from `Event.received_at`).
- An earlier or unknown read never changes the state and never clears `tied`: one that agrees with the view is `in_sync` and takes only its conflict flag, and one that differs is `tied` and marks the view `tied`.
- A pull request event of a later second than the view takes its own receipt as `View.arrived_at`, so a newer event heals an unknown arrival; an event of the view's second keeps the later of both receipts.
- Cancels: the cancel of a closed or merged pull request names its reason in its attempt, apart from the cancel of the same head for a moved head.
- A head the branch returns to and leaves again or closes on gets a new cancel: the view counts the heads it left (`View.left`), and the attempt adds `return<n>` for a head left `n` times before; the cancel of a head left once keeps its key.
- The shadow job's store (`agent_hub.prflow.store`, step 2) fills these fields from the hub's own facts: `View.cycle` and `Done.transition_shown` since pull request #1674, `View.left` since pull request #1749 (the addendum of step 2 below).
- Labels are compared as a set.
- Write path: a branch name follows the rules of `agent_runner.operations.rules.branch_valid` (repeated in the hub, which does not ship `agent_runner`, and compared by the tests), and the repository's protected branches are matched as patterns as `agent_runner.operations.rules.protected` matches them, without case.

## Addendum: step 2 as built (pull request #1666)

- The steps the addenda number from 3 on are build stages of the code, not the rollout steps of section 6: the rollout holds as it is, so no merge request enters the queue and nothing is written on GitHub before the parity of its step 3.
- The job `prflow.shadow` (`agent_hub.prflow.jobs`) runs every minute while the switch `hub_pr_orchestration` is on; the switch is set in `src/agent_hub/features.json`.
- A pass plans at most 200 open pull requests of the listed, coordinated core repositories, going on after the last one of the pass before, and at the start of a cycle those closed or merged within the last hour, so their runs are cancelled once.
- Each pull request is decided in a transaction of its own; a failure is logged with its repository row and number, rolled back, and the pass goes on.
- The view is the reader's reconciled row of `hub.core_pull` (ADR-1137), so the job never acts on a single delivery.
- `conflict` is GitHub's conflict for exactly the current head; `fork` comes from the hub's own facts of exactly that head, and without them it counts as a fork, so nothing is dispatched or cancelled on a guess.
- The release chain comes from `core_repos.json` by name or alias; a repository it does not name is skipped, never planned on a guessed chain.
- The assessor is asked for exactly the view's head; an assessment of another head is dropped, and an assessor that fails counts as none, so the plan only shrinks.
- In step 2 the assessor was `Unassessed`: the job recorded only the cancellation of a head a pull request left or of a closed one, and the explaining status (`assessment_pending`, or the route's explanation for a pull request off its chain; none for a closed one).
- Step 3 (pull request #1674) replaced it with `FactsAssessor`, the shipped assessor; `Unassessed` remains for the tests.
- The planned intents are recorded once per organization and key in `hub.core_pull_intent` (mode `shadow`); a recorded intent counts as carried out when it was recorded, since nothing carries it out.
- A recorded transition is not repeated while the reader has not shown its result: `Done.transition_shown` holds once the reader's row is a draft after a hold or Ready after a Ready, or the reader recorded that `draft` change after the intent in `hub.core_pull_change`, so a person's next Ready click on a held head is held back again (pull request #1674).
- The open cycle of a pull request (`View.cycle`) is the number of its `reopened` changes in `hub.core_pull_change`, and a dispatch or recovery counts only in the cycle its detail names (pull request #1674).
- Both reads use the partial index `core_pull_change_cycle` (migration `20261218203050_core_pull_change_cycle`) and are measured within 100 ms on every call (`tests/platform/hub/prflow/test_shadow_timing.py`).
- The heads a pull request left (`View.left`) are the old values of its `head` changes in `hub.core_pull_change`, in the order the reader recorded them, the newest `LEFT_LIMIT`, and `previous_head` is the last of them, so a head the branch returns to and leaves again or closes on gets a new cancel (pull request #1749).
- `previous_head` names that last departure only when it came after the job's first record of the pull request or the job recorded an intent of the head left, so a head left before the job saw it and never recorded by it gets no cancel, as `events.reconcile` starts a new view without one; a recorded head always counts, since the reader's and the job's times come from two clocks.
- The cancel of a moved head names the departure alone (`return<n>`), not the open cycle, since `View.left` holds every departure of every cycle; so a reopen never cancels the same departure again, while the cancel of a closed pull request still carries its cycle.
- Only a pull request whose head changes the reader never recorded takes `previous_head` from the newest intent of another head, as before.
- The read uses the partial index `core_pull_change_head` (migration `20261219081756_core_pull_change_head`) and is measured within 100 ms on every call with the view's other reads.
- The job writes nothing on GitHub, tells no device and starts no session; the writer may only read and insert the table.
- Each statement is measured within 100 ms on every call at a volume above the real one (`tests/platform/hub/prflow/test_shadow_timing.py`).

### The next stages, each a pull request of its own

- Step 3 was planned as an adapter of `agent_hub.mergepolicy.assess`; as built in pull request #1674 it is the assessor of the hub's own facts (`facts.FactsAssessor`, the addendum below), and the decision engine keeps its own shadow comparison until it shows parity.
- Step 4, now that #1660 is on `develop`: a recorded `merge_request` enters the executor's queue with `agent_hub.merging.requests.enqueue_automatic` (origin `coordinator`, the intent's key as the idempotency key), only after the parity of section 6 step 3, and still in the shadow while the executor's switch `merge_executor` is off.
- The queue takes a workgroup, which a core pull request has only through its linked task: an unlinked pull request is never enqueued automatically and stays with a person's request.
  Since 2026-12-27 a pull request counts as unlinked as well while it has no link auto-merge would still take: one owned by an open task, without an outcome and not ended.
  A task that only read the pull request or commented on it owns no link, so its workgroup orders no merge.
- The queue refuses a release base, so a merge request with `needs_person` never enters it automatically; it stays a person's request through the Agent.
- The executor revalidates every request with its own assessor, which stays `Unassessed` (every request refused `assessment_unavailable`) until the decision engine of ADR-1658 is wired into it.
- As built in pull request #1674: the switch `hub_pr_merge_handoff` (set in `src/agent_hub/features.json`, read only while `hub_pr_orchestration` is on) makes the job hand each merge request it has just recorded to the queue (`agent_hub.prflow.handoff`), in a savepoint of the pull request's transaction.
- Each outcome is counted per pass: `enqueued`, `needs_person`, `unlinked` or `refused:<reason>` of the queue; a refused handoff is not tried again for the same head, and a person can always ask through the Agent.
- Live writes of the other intents wait for the call of the agent's one GitHub App installation (`dfx-agent`, the owner's decision of 2026-12-19, step 5 below) and for the parity of section 6.

## Addendum: steps 3 and 5 as built (pull request #1674)

### Step 3: the assessor of the hub's own facts

- The job's assessor is `agent_hub.prflow.facts.FactsAssessor`: the facts the hub's reader built for exactly the current head (`hub.core_pull_facts`, ADR-1316 P5), decided by the functions auto-merge decides with (`conditions.first_missing`, `conditions.ready_wanted`).
- The facts count only while auto-merge itself may decide on them (`hubfacts.fresh`); otherwise there is no assessment and the job plans only what needs none.
- The merge is allowed when `first_missing` names nothing under the link's default conditions, with the switch and the merge account taken as given; a head in no class stays a person's request through the Agent.
- A person's merge order, the link's own conditions, the workgroup's switch and the merge account are not read by the assessor: the executor of ADR-1660 revalidates every request against them before it merges.
  Since 2026-12-27 it does so for the link's own conditions and the merge account as well, and for a pull request without a link auto-merge would still take (`link_conditions`, `no_merge_account`, `task_closed`; ADR-1660 section 4); a pull request whose link has conditions of its own stays with auto-merge.
- `light` follows the facts the CI gate of ADR-902 decides by (`red_checks`, `light_missing`, `checks`), and only a person's hold (`draft_hold` `held`) is a hold; an unread timeline never sends a pull request back to draft.
- The hub's own status `agent/hub` is no check of the head (`hubfacts.HUB_STATUS`), so the explanation never counts against the head it explains.
- Its delivery back to the hub moves no `hub.core_pull.changed_at`, so the facts stay fresh after the hub's own write and the explanation is not followed by `assessment_pending` and back again.
- Its `hub.core_check` row moves nothing (migration `20261218195431_core_pull_changed_own_status`), and a change of only the pull request's CI rollup (`ci`, `ci_counts`) and of the class and merge readiness derived from it moves nothing either (migration `20261218204032_core_pull_changed_ci`); every other check still moves `changed_at` through its own row.
- The status itself stays in `hub.core_check`, but not in the CI rollup of the pull request (amended on 2026-12-28, before: it counted there as well); the reader accounts for it when it compares that rollup with GitHub's `statusCheckRollup`.
- The decision engine of ADR-1658 keeps its own shadow comparison with these decisions; it replaces this assessor only after that comparison shows parity.

### Step 5: the hub carries out its recorded writes

- The job `prflow.live` (`agent_hub.prflow.live`) runs while the switches `hub_pr_orchestration` and `hub_pr_live` are on (set in `src/agent_hub/features.json`) and the hub's writer is available.
  The addendum of the full writer below (#2801) names the writer the hub's start registers.
- The shadow job records its intents in the mode `live` only while `hub_pr_live` is on and the organization has a registered writer (amended by #2801, before: while the writer was available); a `shadow` intent is never carried out, so a head planned before is written from its next change.
- It takes the recorded `live` writes of the last hour without any row in `hub.core_pull_intent_run` (`status`, `ci_dispatch`, `ci_recover`, `ci_rerun`, `ci_cancel`, and `ci_approve` since the addendum of the fork run approval below), oldest first.
  Since #2801 the planner's own `ready` is a record only; `prflow.ready` writes every Ready of the hub.
  Since 2026-12-28 the planner's `draft_hold` is a record only as well.
- For each, a first transaction takes the hub's advisory lock of its key and skips it when another process claimed or recorded it meanwhile.
- It revalidates each against the reader's newest row in a repository still listed and coordinated: a write for another head or for a pull request no longer open is `stale`; a cancellation is `stale` the other way round, once the pull request is open at its head again.
- A `ci_dispatch`, `ci_recover` or `ci_rerun` is decided on the assessment of the head, so the job asks the assessor again right before the write.
- A dispatch or recovery needs a clean Review 1 and missing light checks, and a re-run failed light checks; an assessment of exactly the head that refuses makes the write `stale`.
- Without an assessment of exactly the head (facts not fresh, an assessor that failed) nothing is recorded and the next pass tries the write again, until its hour is over (`deferred`).
- A pass reads the pending writes in pages of 100 after the last one it read, the next page while a page was full and fewer than 100 writes got an outcome, at most ten pages, so deferred writes never starve newer ones.
- A `live` Ready or draft hold holds as the head's last transition once it was claimed, whatever GitHub answered, so a refused or failed write is not retried on every pass; it also holds while it can still run.
- Only one that never reached GitHub - recorded `stale`, or never run before its hour was over - releases the transition, so the planner records the next attempt under a new key.
  Since #3056 one that failed for a reason that passes by itself releases it as well, a few times in a row ([below](#addendum-an-unknown-state-and-a-failure-that-passes-step-5-pull-request-3056)).
- A stale write is recorded at once; any other is claimed (`claimed`) and that transaction commits before the GitHub call.
- The GitHub call runs outside every database transaction, and a second transaction records its outcome (`done`, `refused:<code>`, `failed`).
- A write with a claim is never run again, also when the hub stopped after the call or the second transaction failed: a write happens at most once.
- The table holds at most one claim and one outcome per key; the writer may only read and insert it.
- A `live` dispatch or re-run counts for the planner from its claim, whatever the outcome, or from its record once it can no longer run; a `shadow` one from its record; so the recovery, the fix and the question to a person follow a write GitHub refused as they follow one that did not help.
- A cancellation, re-run or dispatch of several runs or workflows goes on after a refusal, takes GitHub's `409` (the run already ended) as done and reports the first other refusal after the last one; the runs of a head come from the mirror (#2801).
- The status `agent/hub` is no check for the merge gate either: the device's `merge._decide` and the hub's `rules.gate` leave it out like the hub's facts, so an explanation never holds a merge auto-merge would make.
- Nor is it a check for the approval gate (`approval_gate.read_facts`) or the state of a head's checks that `github.get_checks`, a brief `github.get_pull_request` and `github.merge` read (`merge.checks_state`, with the hub's copy `rules.checks.checks_state`), as defence in depth.
- Until part 6 retires the A38 guard the hub posts `agent/hub` only with the state `success`, the explanation in its description (`live.STATUS_STATE`; `live.state_of` is the state each explanation is to carry afterwards).
- So no reader is held by it: the guard's lifecycle and the merge and approval gates of every runner, older ones included; no runner depends on the exclusions above, and the runner version stays as it is.
- The CI rollup of the pull request overview leaves the status out and so differs from GitHub's own (amended on 2026-12-28, before: it counted there, so a head without any check showed green and could show as ready to merge).
- A re-run starts only the red runs of the repository's light workflows again; a heavy suite, the guard or a release workflow starts only by hand (ADR-902).
- All GitHub functions of the agent run under one existing GitHub App, the DFX Agent App `dfx-agent` (the owner's decision of 2026-12-19, which supersedes a separate merge App), each with its own least-privilege operation scope; no new App or installation and no copied key.
- `GitHubWriter` carries a write out over one authenticated call (`live.Call`) that the hub's start hands it from that App's existing installation, scoped to this step's writes (commit statuses, Ready and draft, the dispatch, re-run and cancel of the light workflows); it never holds a token, and the light workflows a dispatch starts are named with it per repository.
- This step adds no configuration key, environment variable or secret of its own and never a second credential.
- The hub's start registers such a writer per organization, over that organization's own installation and authorized repositories (`live.OrgWriters`, amended on 2026-12-19); a write goes only to the writer of its own organization, and until the start registers one the job reads and writes nothing.
- A merge is never written by this job: a merge request goes to the single merge executor of ADR-1660 (step 4).
- Every statement of the live job, of the assessor's facts and of the handoff's workgroup is measured within 100 ms on every call over 100,000 older intents and their runs (`tests/platform/hub/prflow/test_live_timing.py`).

## Addendum: the Agent shows the shadow (pull request #1754)

- The Agent shows the shadow read-only through the Agent API: `GET /v1/orgs/{org}/pr-intents` (`org:member`, behind `hub_pr_orchestration`, `agent_hub.prflow.view`) answers an organization's newest 200 recorded intents with their runs' outcomes, counts per kind and mode, and `cut`, as codes only ([KONZEPT E-67](../KONZEPT.md#e-67)).
- It reads with one statement along the index `core_pull_intent_org_recorded` (hub migration `20261219082502_core_pull_intent_org_recorded`), measured within 100 ms on every call (`tests/platform/hub/merging/test_pr_intents_timing.py`, hub-call inventory M57).

## Addendum: the fork run approval (step 5, pull request #1766)

- GitHub holds the `pull_request` runs of a fork's head (`action_required`) until someone approves them; the guard's `workflow_approval` (`agent_cli.workflow_approval`) approves the initial ones after the local report gate and the review rule of Ready, where the trusted `.github/pr-guard.json` enables it.
- The orchestration now plans and carries out that approval itself: the intent `ci_approve`, once per head and open cycle, for an open fork pull request on the ordinary route whose assessment of exactly the head allows it (`Assessment.fork_approval_allowed`) and holds nothing; never for a head of the repository itself.
- Amended by #5132: never for a repository whose light checks the platform runs itself (`coordinator.light.PLATFORM`), whose GitHub runs no runner takes (`prflow.plan`).
- The assessor decides it from the hub's own facts only (`agent_hub.prflow.facts`), fail closed: the head is an open fork's into a base the guard enforces as the trusted file's A38 scope decides it (`evaluate_a38_scope`, enforce without the file), and the trusted file enables `workflow_approval`.
- The report gate holds as the guard decides it for a public repository with `public_ci_on_github`, and the head changes no workflow, no action and not `.github/pr-guard.json`, whose change the guard refuses without a maintainer's approval (`check_pr_guard_config_migration`); a rename to or from these paths counts as a change.
- Review 1 and Review 2 of exactly the head are clean, for every fork (amended by #2801, before: Review 1 alone was enough for an opener of `one_review_authors`).
- The build of a fork's head adds those flags to its facts (`fork_approval`, `hubfacts.FORK_APPROVAL`), so the assessor reads nothing from GitHub; an accepted local report of a private repository, the author's write access and the owner's Review 2 waiver are not facts of the hub and allow no approval.
- `prflow.live` asks the assessor again right before the write.
- The writer reads nothing from GitHub (amended by #2801); the kept pull request must be open at exactly the write's head, branch and base, and the only open pull request of its fork's branch (`head_moved`, `base_moved`, `head_shared` otherwise).
  The base is the one of the reader's row the assessment was made for, and the assessor takes no facts built for another base, so a pull request retargeted without a push approves nothing until its facts are rebuilt.
- It approves every initial run (attempt the integer 1) that GitHub holds for exactly that fork, head and branch and that belongs to this pull request, its base and its open cycle, whatever its workflow; it goes on after a refusal and takes `409` as done, like the other writes of several runs.
- A run belongs to the pull request as the guard's `_foreign_or_ambiguous_pull_link` and `_belongs_to_pull` decide it: made no earlier than the pull request, and linked to exactly its number, head and base; a run with another link or more than one is left alone.
- A run without links (GitHub's answer for a private fork) counts only together with the proof that the fork branch's only open pull request is this one, and only while no reopening, no change of the base and no forced push to the base followed the run.
  Since #2801 the kept pull events and `hub.core_branch.linear_since` prove that; what they cannot prove is not approved.
- The approval is a write of production only: under the owner's rule of 2026-12-19 DEV and STG have no real access to the DFX repositories, so it has no DEV or STG rollout or parity; it has not run in any environment yet.
- GitHub answers `403` to the approval of a run that no longer waits; since #2801 the writer records it as `refused:github_403` and reads nothing after it (E-93).
- The held-run drain and the environment approval stay with the guard: no core repository enables them (verified 2026-12-19: `held_run_drain` and `environment_approval` disabled or absent in agent, app, wallet-api, front-api, packages and docs).
- In a repository the approval policy's `a38.guard_removed` names, the approval gate's `release_held_runs` may release held runs on its own reading of the same report gate and review rule (corrected by #2801, before: it releases them today).
  The gate runs only where the environment's switch in `src/agent_runner/github/approval-policy.json` and the device's `AGENT_RUNNER_APPROVAL_GATE` are on; without them it releases nothing.
  No workflow on the default branches of agent, app, wallet-api, front-api, packages and docs runs the A38 guard or approves runs (read on 2026-12-26), so without the gate and `ci_approve` only a person releases such a run.
  While both run, whichever approves first releases the run; the hub then finds it no longer held in the mirror, or GitHub answers its second approval with `403`, which is recorded as a refusal and changes nothing.
- The hub migration `20261219092435_core_pull_intent_approve` widens the CHECK of `hub.core_pull_intent.kind` to `ci_approve`; no new statement, credential, configuration key, environment variable or App.

## Addendum: the full writer (step 5, pull request #2801)

- While the switches `hub_pr_orchestration` and `hub_pr_live` are on, the hub's start registers one full writer (`agent_hub.prflow.full_writer`) for the organization of the one GitHub App, when `core_repos_org` and `dfx_app` are configured; its stop removes exactly that one.
  Without that configuration nothing is registered and nothing is written; with `hub_pr_live` off the start registers the Ready-only writer as before.
- Each kind of write uses one operation of the provider's role `coordinator`: `status` uses `status.hub`; `ready` and `draft_hold` use `pull.lifecycle`, both for `prflow.ready` alone; `ci_dispatch` and `ci_recover` use `actions.dispatch`; `ci_cancel`, `ci_rerun` and `ci_approve` use `actions.runs`.
  A call sends only the requests its write names, and a repository the installation does not reach is refused before any call.
- No write reads GitHub ([KONZEPT E-93](../KONZEPT.md#e-93)): the node ID is `hub.core_pull.node_id`, and the runs are those of `hub.gh_workflow_run` (`agent_hub.ghmirror.runs`).
  The hub migration `20261226095416_github_mirror_run_origin` keeps each run's event, branch, head repository and linked commits.
  While the mirror is off, behind or without the row, the write is deferred until its hour is over.
- A cancellation and a re-run touch only runs of the repository's light workflows that belong to the pull request (`agent_hub.prflow.runs`).
  The light workflows are those of the trusted `lifecycle.light_workflows` the hub keeps, else those of `coordinator.light.LIGHT`; without either the write is held without a record, counted as `held:no_light_workflows`.
  - A cancellation takes only runs of the pull request's own branch and head repository; a heavy suite, a visual update or another run a person started keeps going.
    While another open pull request has that branch or is at the same commit, nothing is cancelled (`refused:head_shared`), since the runs are its checks as well.
    The mirror does not keep who started a run, and GitHub names no run when it accepts a dispatch, so nothing kept proves who started a run of the event `workflow_dispatch`.
    Since #3056 every such run is therefore left running (`refused:run_starter`), also one the hub started itself, as is one whose event the mirror does not know (`refused:run_unread`).
    Before, the hub cancelled the only run made within seconds of its own start, which a person's run in the same window could be.
  - A re-run takes only runs whose newest attempt in the mirror is the first and red, read in the claim right before the call, so one red attempt is started again at most once; since #3056 the hub and the coordinator never both order it (addendum below).
    Since #4916 the triage of the head has to name the run at its first attempt as well (`facts.assessment_of`), so a run is not re-run again while the mirror is behind the facts; an entry without a valid attempt allows no re-run at all.
- An approval fails closed: a held run is approved only when the kept data proves every condition of the addendum above.
  Otherwise the outcome names the reason: `no_head_repo`, `head_shared`, `run_unread`, `run_event`, `run_branch`, `run_fork`, `run_attempt`, `run_before_pull`, `run_link`, `run_other_pull`, `run_before_cycle` or `base_history`; a head or base that differs between the mirror and the reader defers the write.
  `hub.core_branch.linear_since` (hub migration `20261226095417_core_branch_linear`) is since when every delivered push to the base followed the one before it without force; it is empty until the first push delivered after the migration, so an older unlinked run is refused `base_history`.
  `run_other_pull` refuses an unlinked run while the mirror names a pull request of the same branch and head that ended after this one was made, since the run may be that one's.
  - The approval waits while nothing is held and no own run of the open cycle exists, and for 60 seconds after the newest own run, since GitHub makes the runs of a head one by one.
    A held run that a newer going run of its workflow replaced is not approved.
- Exactly one path writes Ready: `prflow.ready` in the mode `hub`, on the decision of auto-merge or of a session's request, with their setting `off`, the workgroup's switch, the hold and the compensation of a moved head ([ADR-1939](1939-the-hub-decides-and-writes-ready.md)).
  The planner reads none of these, so its `ready` stays a record in the mode `shadow`.
- A draft hold of the planner never means a pull request a person made ready (`Assessment.send_back`, planned only while it is true).
  Since 2026-12-28 it is planned and never written ([below](#addendum-a-draft-hold-is-not-written-and-the-hubs-own-statuses-are-no-checks)); this is what the record says.
  A person's hold must stand as the Ready rule reads it, which only a person's Ready ends, and the newest draft or ready event of the timeline must be the Ready that passed over the hold.
  Two cases are left in which one is planned:
  - Another bot or app took the pull request out of draft after the hold.
  - The hub did, for auto-merge or a session, and its request had not judged the hold because the timeline did not name it yet.
    The hub's own records say that (`facts.HUB_READY`): a hold the request had judged and let pass, a session's own draft, sends nothing back.
- GitHub's timeline can lag the webhook.
  A pull request that is out of draft although the newest event the timeline names is a draft misses the Ready after it, and that may be a person's: no hold is planned, whoever the newest known Ready is from.
  None is planned either while neither the facts nor the hub's records say who made the pull request ready.
- An approval needs a clean Review 1 and a clean Review 2 of exactly the head for every fork.
  Neither an opener of `one_review_authors`, nor a Review 2 that follows the merge, nor a review the visual baseline carry kept from an earlier head stands for one, whether the reviews are records or comments (`hubfacts.REVIEWS_ON_HEAD`).
  - Why no list of script paths is added: the approved run executes the fork's code in its own tests in any case, so a list of paths would not keep that code from running.
    Both reviews cover the exact head, and GitHub gives a `pull_request` run of a fork a read-only token and no secrets.
  - Limits: the reviews are the only judgement of that code, which runs on a runner with network access and spends its minutes.
    The token and secrets of such a run are settings of the repository and the organization at GitHub, which the hub does not read; a repository that sends write tokens or secrets to fork runs breaks this reasoning.
    An approval covers the initial run alone: a new head is held again and needs its own reviews.
- No other pair of paths writes twice:
  - `prflow.dispatch` alone carries out a start marked `records`; `prflow.live` leaves it out.
  - An unmarked start waits 120 seconds (`live.GATE_SECONDS`) for the CI gate of ADR-902 and is written only while the light checks are still missing.
  - A re-run names only first attempts, so it never follows the re-run of a session, a person or the CI, and only one of the hub and the coordinator orders it (addendum of #3056).
  - GitHub releases a held run once, so the guard, the approval gate and the hub cannot approve the same run twice.
  - `records.outside_write` and `records.outside_light` take only pull requests outside the core list, and `prflow.live` only listed ones.
- A writer that is registered but not ready loses no write: the shadow job leaves its new writes unrecorded, but a cancellation, and plans them again in every pass; the live job leaves a recorded one unclaimed.
- The status `agent/hub` is bounded: while the writes are live, `assessment_pending` never replaces an explanation the head already has, and a head gets at most 100 statuses (`plan.STATUS_LIMIT`) of the 1000 GitHub allows per commit and context.
  One that never left the hub does not count, also one that was outdated or expired: before, a head whose text changed often used up its 100 without them and kept an old explanation for good.
- That status does not count in `core_pull.ci` (amended on 2026-12-28, [below](#addendum-a-draft-hold-is-not-written-and-the-hubs-own-statuses-are-no-checks)).
- The writes are paced (`live.Pace`), since GitHub documents secondary limits of about 80 content-creating requests a minute and 500 an hour and does not say whether commit statuses count.
  - Four jobs share one budget (`live.PACE`): `prflow.live`, `prflow.ci_status`, `prflow.dispatch` and `prflow.ready`.
    It gives 20 requests at once (`PACE_BURST`) and one more every 10 seconds (`PACE_SECONDS`).
    The upper bound is 20 + 3600 / 10 = 380 requests in any hour and 20 + 60 / 10 = 26 in any minute, plus what the last write sends beyond its first request, which the next writes wait for.
    Before, `prflow.ci_status` had a bound of its own of 60 a minute, so the two could send 86 together, and a limit GitHub then answers pauses the whole installation, the start of the light checks included.
  - The start of the light checks (`prflow.dispatch`) and Ready (`prflow.ready`) never wait for the budget.
    They are booked in it, below zero if need be, and every other write waits until that is made up for.
    So only they can pass the upper bound, by as many as come at once, and they alone would reach GitHub's limits only with hundreds in an hour or more than about 50 in a minute.
  - Then come the other writes of `prflow.live`, those that start checks first; then the entry of the light checks, which leaves 8 requests of room to them (`ENTRY_KEEP`); last the explanation, which leaves 12 (`STATUS_KEEP`).
    A write that finds no room keeps no record and waits.
    Amended on 2026-12-28 (#3766): an entry of the light checks that finds none is noted at its head, so it still comes after the pull request ended ([ADR-2915](2915-the-state-of-the-light-checks-on-the-pull-page.md)).
  - The budget is kept in memory: exactly one hub process runs per database ([hub operation](../runbooks/hub-operation.md)), and only production has the App.
    A restart starts with the 20 again.
  - The remaining 120 of 500 an hour are left to the writes the budget does not count: `coordinator.writes`, and the starts and Readies outside the core list (`records.outside_light`, `records.outside_write`).
  - A status is posted only while it is the newest planned one of its head; an older one is `stale` and costs no request.
    The newest one then takes its turn, so a head waits from the first change after its last turn on, however often the text changes (`live._SUCCESSOR`).
    Before, a head whose text changed faster than the queue moved never came to the front.
  - On 2026-12-27 the planner recorded about 13,000 to 21,000 statuses, 540 to 875 an hour, more than the budget sends; but a head needs only its newest text.
    Every head gets its turn within the hour a record lives while the heads that wait and the other requests of that hour are fewer than about 350 together.
    Beyond that explanations lag, and some may lag for as long as the load lasts; once it falls each open head gets its newest text.
  - While the provider waits out a rate limit, the writes of the organization stay unclaimed and wait for a later pass.
    A rate limit, or a failure before anything was sent, ends the pass, and the job sends nothing for 60 seconds.
    Of two holds of the shared budget the later end counts, whichever job set it last (#3766).
    The one write GitHub itself answered with the limit is never sent again under its key; since #3056 the planner records it anew, at most three times in a row.
- A write that provably never left the hub is not lost: the rate guard held it, its token could not be had, or no connection was made.
  Its outcome is `refused:unsent_<code>`; the rows of `hub.core_pull_intent_run` are append-only (E-66), so its claim stays and the planner records the next attempt under a new key.
  A timeout of the write itself, or a write of which one request was sent, is no such write (amended by #3056, before: it was spent).
  - Such an attempt uses up none of the attempts below, so an outage loses no write however long it lasts.
    The next one of the same kind and head waits instead (`plan.unsent_wait`): 1, 2, 4, 8 and 16 minutes, then 30 each time, about 48 rows a day of one kind of a head.
  - The planner reads the newest 500 intents of a head (`store.KEYS_LIMIT`), so the attempts of one kind end after about ten days without any connection, sooner with several kinds.
  - A start of the light checks marked `records` is no write of this job but of `prflow.dispatch`.
    Since 2026-12-27 it follows the same rule: one that surely never left the hub is planned again under a new key, also while `hub_pr_live` is off (section "A lost start of the light checks").
- The planner also records a next attempt of a live write that expired without a run or was `stale`, while it still wants it: at most 24 such attempts (`plan.TRIES`); a status has its own bound.
  A lost re-run gets at most 3 (`plan.RERUN_TRIES`), then the red head is fixed; a re-run GitHub took is never planned again.
  The live job claims nothing in the last minute of an intent's hour, so an attempt and its successor never both run.
- The switch turned on: a `shadow` record never stands for a live write, since the live writes have keys of their own (`plan.standing_key`); the planner's shadow `ready` and `draft_hold` count as before.
  - In the first hour every open pull request gets its status once, and a cancellation or an approval that is due now is planned anew.
    The shared budget bounds them as at any time: at most 8 explanations at once and 360 in the hour after, fewer by every other write of the four jobs, so with many open pull requests the last explanations come later.
    An explanation that finds no room for an hour expires and is planned again.
  - No start and no re-run is repeated: a start marked `records` gets another key only when it never left the hub, an unmarked one needs light checks that are missing, and a re-run takes only runs whose newest attempt in the mirror is the first.
    A cancellation names only runs that still go, so for a head left long ago it sends nothing.
- When `hub_pr_live` goes off, `prflow.live` stops at once, and new intents are recorded `shadow`.
  A `live` intent that did not run expires after an hour and is never written when the switch stays off for that hour.
  When it goes on again earlier, the intent is judged like any other: a status is written only when no newer one was planned for its head, in whatever mode, and every other write only while the assessment still allows it.
  The writer is chosen at the hub's start, so a start with the switch off registers the Ready-only writer again, which refuses every other kind.

## Addendum: an unknown state and a failure that passes (step 5, pull request #3056)

- **No draft hold is planned when the hub's own records know more than the timeline.**
  GitHub's timeline can miss both a newer draft and the person's Ready after it; the newest event it names is then an older Ready of a bot, an app or the hub, for which a hold would send the pull request back.
  The hub therefore compares that Ready with its own kept changes (`hub.core_pull_change`, `facts.DRAFT_CHANGES`).
  They may hold one change since then, that Ready itself, recorded within 10 minutes (`facts.SHOWN_WITHIN`).
  With a change to draft, a second change or a later one the answer is unknown (`Assessment.send_back` None): no hold is planned.
  - Limit: when the hub's reader missed the draft and the Ready as well, because both lie between two of its reads and no delivery came, nothing kept names them.
- **A write that may have reached GitHub is repeated a few times.**
  It failed for a reason that passes by itself (`live.WriteRefused.passes`): a server error, no answer in time, GitHub's own rate limit, or a write of several requests sent in part.
  Its outcome is `refused:again_<code>`, and the planner records at most 3 further attempts in a row (`plan.AGAIN_TRIES`), each under a new key and after the waits of a write that never left the hub.
  The one after them is spent; a missing permission, a request out of form and a hub that stopped between the claim and the outcome are spent at once, as before.
- Each kind is repeated only where that can do no harm, and every attempt passes the whole revalidation again:
  - `status`: the same text on the same commit, and only the newest planned one of the head.
    While the newest one is repeated, the head may show it or the one before (`plan.Done.status_unknown`), so an earlier text that is wanted again is written again, after the same waits and within the same 3 attempts.
  - `ci_cancel`, `ci_rerun` and `ci_approve` pick their runs anew from the mirror, no earlier than 120 seconds after the attempt before (`runs.closed`), so a write sent in part goes on with the runs it did not reach.
    A re-run still names only first attempts, a cancellation only runs that go, and an approval proves every condition again.
  - `ci_dispatch` and `ci_recover` wait as long and leave out every workflow of which the mirror shows a dispatched run of the head since the first of those attempts (`runs.begun`).
    A recovery counts the attempts of the dispatch as its own, within the same head and open cycle (`live.START_KINDS`).
    With none left the write sends nothing and is `done`; while the mirror is off, behind or without the row, nothing is started.
    One planned in an earlier open cycle is `stale` before its claim, also when marked `records`, since the reopened pull request gets a dispatch of its own (`live.CYCLE_KINDS`).
- A start marked `records` of which a request was sent keeps its key and its own recovery (`prflow.dispatch`), as before; the one exception is GitHub's rate limit ("A lost start of the light checks").
- **A Ready that never left the hub uses up none of its three attempts**; [ADR-1939](1939-the-hub-decides-and-writes-ready.md) says how it waits.
- **A re-run and an approval are judged again right before the write** (`live.RECHECK`), on the hub's newest facts of the head, by what the planner asked of them.
  - A re-run needs failed light checks that may be re-run, a clean Review 1 and no hold; an approval needs `fork_approval_allowed`, no hold and the open cycle it was planned in.
    What no longer holds makes the write `stale`, and nothing is sent; without facts of exactly the head it waits.
  - A start or recovery of the light checks asks for a clean Review 1 and missing light checks as before, not for the hold: a hold set within the seconds between plan and start does not stop it.
  - The pull request with the results of a measuring run needs no Review 1 for its start, recovery or re-run here either ([ADR-2852](2852-the-hub-measures-develop-every-night.md) point 17); every other condition stays.
- **A held run of an earlier open cycle is never approved**, also when it names the pull request, its head and its base (`refused:run_before_cycle`).
  A link says nothing of the cycle: a pull request reopened at the same commit keeps all three, so the time of the run decides, as it did for a run without a link.
- **Exactly one path re-runs a red head.**
  While both switches are on and the organization has a registered writer (`live.reruns`), it is the hub's writer: the coordinator orders no job `rerun` for a pull request of the repository itself after a clean Review 1.
  - The coordinator waits for that re-run as long as for its job, `RERUN_WAIT` (15 minutes) after the red runs were first seen or the hub claimed the re-run, and then orders `fix_checks`; a re-run that failed again gives `fix_checks` at once.
    So a re-run the hub could not send costs a bounded wait and never the fix.
  - With `hub_pr_live` off, for a fork's pull request and without a writer the job `rerun` stays as it was.
    When the switch goes off before the hub claimed the re-run, the coordinator orders the job; after the claim it does not, since the head had its re-run (`live.reran_at`).
  - When a session already got the job for the head, the hub's recorded re-run is `stale` (`coordinator.machine.ordered_rerun`).
  - A decision of the coordinator locks the driver state of its task, and the claim of a re-run holds the same rows, so of the two one is always first and the other one reads it; a claim that finds a row locked waits for the next pass.

## A lost start of the light checks (2026-12-27)

The clean Review 1 record of DFXswiss/agent#3218 came at 09:57:34Z while the hub waited out GitHub's rate limit until 10:00:56Z.
The start of the light checks was refused before any request, counted as carried out and had one key for good; that repository gets no recovery (`light.manual_retry`), so the head stood until a person started the checks at 12:43Z.

- `prflow.dispatch` holds a start as `held:throttled` while the provider waits out a rate limit, without a record, and tries it again every pass.
- A start refused before its first request for a reason that passes by itself (`ready_writer.TRANSIENT`: a rate limit, no token, no connection) is recorded as `refused:unsent_<code>`.
  A lasting refusal, such as `not_found` or `cross_tenant`, is recorded as `refused:<code>` and uses the start up although nothing was sent: another attempt would be refused as well.
  An unsent start, a `stale` one and one held until `store.LIVE_WINDOW` ended are not carried out (`store.read_done`).
- The planner then records the next start under a new key while the head still wants it (`plan.standing_key`), after the waits of `plan.unsent_wait` and with the limit `plan.TRIES` of every other write.
  Amended on 2026-12-28 (#3643): once that limit is used up, the question `ci_lost` follows; before, nothing did.
  Amended on 2026-12-28 (#3801): a `stale` start of the light checks after Review 1 uses up none of those attempts, since the hub dropped it itself.
  The first one is followed at once and each further one after the waits of `plan.unsent_wait`, for as long as the head wants its start.
- Amended on 2026-12-28 (#3801): right before its claim a start leaves out each light workflow that already has a run on the head, queued, running or ended (`live.LIFECYCLE`), so it never starts one twice.
  Since #3852 it does so whether the lifecycle requires the workflow or not, and only for a run the kept facts name that was not skipped.
  Since #3872 a required workflow whose runs were all skipped counts as missing (`checks.not_run`), so the head gets its start.
  The second start after a time limit repeats runs that ended, so it leaves out only the workflows that passed (#4916, section 5) and, since #5155, those that still run.
- `prflow.dispatch` claims nothing in the last minute of a start's hour and judges each start at its own time, as the live job does, so a start and its successor never both run.
  Both jobs read the time once more right before the claim is written, since the checks before it can take long.
  The claim is recorded at that time, so the planner's wait for a run begins with it.
- This is no retry of CI: no run of the head was ever asked for.
  A start of which one request was sent, or that GitHub answered, is never sent again this way, so no head gets two starts.
  Amended on 2026-12-28 (#3639) for exactly one answer, GitHub's own rate limit:
  - Reason: with that answer GitHub says that it carried out nothing, so no run began and the next start is the first one.
    Of 52 refused starts looked up on 2026-12-27, 41 never brought checks at that head; that the used-up hourly quota was the cause is inferred from their times, since the kept code did not tell it from a missing permission.
  - It counts only where the provider recognizes the limit (`403` or `429` with `retry-after`, `x-ratelimit-remaining: 0`, the status `429` or the text of the secondary limit) and no workflow of the start was accepted, refused otherwise or left without an answer.
  - The outcome is `refused:limited_<code>` (`store.LIMITED`), in every repository, also where the retries of a run are a person's (`light.manual_retry`).
  - The provider holds the next start until the reset GitHub names; without a known reset the waits of `plan.unsent_wait` hold it.
  - Limit: at most 6 further starts per head, open cycle and reason, a dispatch and its recovery counted together (`plan.LIMITED_TRIES`); the one after them is used up as before.
    That limit is a budget of its own: such a start uses up none of `plan.TRIES` (#3643).
    Together in one budget, a refusal after 23 starts that expired took the last attempt, and neither a start, a recovery nor a question followed it.
    The wait after each one follows its number in this budget, whether it was a dispatch or the recovery and whatever starts lie between them (#3643).
    So the waits sum up to at least 61 minutes, longer than the hourly quota lasts.
  - Every other answer stays as it was: a `403` for a missing permission, an answer that leaves open whether a run began, and a lost one use the start up.
- Amended on 2026-12-31 (#4696): a start that is used up and brought no run gets the one recovery of section 5 in every repository, also where the retries of a run are a person's.
  A `401` uses no start up: the provider sends the request once more with a new token ([ADR-1759](1759-one-github-app-for-dfx-agent.md) section 6).
- "No CI before Review 1" stays as it is: every start is judged anew against the record of exactly its head.

## Addendum: a draft hold is not written, and the hub's own statuses are no checks

Two findings of the second review of #3240 (2026-12-28).
Both faults were in `prflow.live` and showed only while `hub_pr_live` was on.

- **The planner's `draft_hold` is a record alone** (`plan.RECORDED`, mode `shadow`), like its `ready`; `prflow.live` never writes one, also none an earlier version recorded `live`.
  - The fault: the hub claimed a hold, a person then returned the pull request to draft and marked it Ready, and the waiting write overrode that newer decision and was recorded as `done`.
  - Why no condition: the hold is judged on one Ready, and `convertPullRequestToDraft` takes no expected state.
    No write reads GitHub (E-93), and a check of the kept events right before the write narrows the gap without closing it, since a delivery can come later than the write.
  - Why no repair afterwards: to give the person's Ready back the hub would have to know that no newer draft came since, which is the same race once more, now for a Ready.
  - What it means: when another bot or app, or the hub itself, marks a held pull request Ready, it stays out of draft.
    The hold still keeps it from every merge of the hub (`conditions.first_missing`) and from a Ready of the hub (`readying.refusal_of`), and its status says so.
    The parity comparison explains such a record without a return to draft (`hold_recorded`): the record alone is what the hub means.
    A return to draft that followed agrees with it, `head_left` and `state_ended` come first, and a hold the hub wrote itself (mode `hub`, or one a write reported as done) stays a difference when nothing followed.
  - `prflow.ready` still returns a pull request to draft for the hub's own Ready that raced with a new head (ADR-1939); that is its only draft write.
- **The hub's own statuses are no checks in `core_pull.ci`** (`derive.HUB_STATUSES`: `agent/hub` and `agent/light-checks`), nor in the CI of a branch.
  - The fault: `agent/hub` is always `success`, so a head without any CI turned from `none` to `success` and could show as `merge_ready`.
    No merge followed from it, since every decision of a merge reads the kept facts, which leave the status out.
  - GitHub's `statusCheckRollup` counts both, so the reconciliation compares it with the stored CI and the stored states of these statuses together (`derive.with_own`): a head that has nothing else is not read again.
  - A pull request whose stored CI counts nothing but these statuses, as written before, equals GitHub's rollup.
    The reconciliation therefore reads it for that alone (`store.Stored.miscounted`), once: the read writes `none`, or the checks that do count.
  - Limit: where a head has other checks as well, an old `ci_counts` keeps the one status too many until the next check or read; its `ci` is right.

## Addendum: the parity comparison (section 6 step 3, pull requests #3287, #3354, #3400, #3542, #3633, #3690, #3766 and #3841)

This addendum gives the means of step 3, not its evidence: no parity is shown until the released comparison has run in production and its result was read.
DEV and STG cannot give it, since they have no access to the core repositories (ADR-1759 section 0).
Since #3400 every kind is compared by the rules the planner itself follows; the docstring of `agent_hub.prflow.parity` lists them per kind.
Since #3542 it also lists since when, until when and after which wait the planner orders each step, and the tests hold every begin against one step before it, at it and after it.

- The job `prflow.parity` (`agent_hub.prflow.parity_store`) compares, per listed and coordinated repository, one ended UTC day after another, each at least six hours after its end.
  It judges every pull request that was open on the day, and one that ended before it where a review, an intent, a row of its task's coordinator or, within a day, the end of a run came later: a Review 2 may follow the merge past midnight (ADR-1153).
  So every case counts on exactly one day.
  It runs outside every request while `hub_pr_orchestration` is on, reads the hub's own tables alone and changes no decision.
- `agent_hub.prflow.parity` compares in both directions: a recorded intent without what it asks for, and something that happened without an intent.
  - A review is compared with the reviews of the head and the coordinator's jobs, a fix or a conflict with those jobs and the auto-fix orders issued for the pull request.
  - A review the hub carried over from an earlier head (ADR-2930) is no review of the head: it explains an intent (`review_carried`) and is no case without one.
  - A start, re-run or cancel is compared with the mirrored runs of the light workflows.
    A start has to dispatch every light workflow within the time of its intent and all of them within one hour of the first one, also where a repeated start completed an earlier one, a re-run has to repeat every run that was red at its first attempt, and a cancel has to end the runs that went when the pull request left the head, each by the ID of the run and each departure on its own.
    A start marked `records` has to dispatch only the workflows it does not leave out (#3801, #4916).
    A cancel names no dispatched run and none that was started after it, so the end of one is no agreement (`run_starter`, `nothing_to_cancel`); what did only a part is `partly_followed`, never an agreement.
  - Ready and a draft hold are compared with the draft changes the reader kept, a merge request with the merge of exactly its head.
  - A fact stands for one intent at most, and only when it came after the intent, while the pull request was open at the head, and before the step was undone or planned again.
    That holds for every kind, by one notion of a stay (#3542): a fact belongs to the stay at the head that contains it, one between two stays to the earlier one, and of a time GitHub gives to the nearer one within a minute.
    So a job right before a short close and reopening answers the intent before it, and never one after the return; a review the hub carried over explains one intent of its own stay.
    The time of a write of the hub begins with its claim, as the write itself takes it (`live.TRIED`), so a run somebody started between the record and the claim is not the hub's.
    Such a write belongs to the stay it was claimed in, since the hub looks at the pull request anew right before it.
    Since #3633 that time has one definition (`parity.Intent.sent`: the claim, else the record), and everything an intent did or could name is judged by it; only the hour it can run counts from the record (`Intent.expires`).
    A test holds that nothing else reads the time of the record.
  - A run counts for a re-run or a cancel only where the writer's own rule lets the hub name it (`runs.own`, `runs.cancellable`).
    One that belongs to another pull request as well is left alone and asked for nowhere (`run_shared`).
    The mirror keeps of another pull request when it was made and when it last ended, not whether it was open in between; where that decides, or the mirror lacks the run's branch, the case is not judged (`owner_not_kept`).
    For a cancel those count that were there while the run went, for a re-run those from its intent on, however long after the run that was.
  - Each red run of a re-run is judged by its own ID: one that surely has no further attempt is missing (`partly_followed`), however late the attempt of another one ended.
    Where none is missing and only some are proven, the case is not judged, whether or not the pull request left the head within the hour.
    It agrees only where the rows prove that at least one run that followed is the pull request's own (#3633).
    The runs it asks for are those it could select when it was sent: the hub takes those that had ended red by its claim, any other path those that had begun by the record (`parity._selected`).
    Since #4916 a `ci_rerun` keeps the IDs of the runs the triage named when it was planned (detail `runs`, `plan.RERUNS`), and only those are asked for.
    A re-run of more than 40 runs (`plan.RERUNS_LIMIT`) keeps no ID at all, never a part of them.
    The comparison then asks for every red run that re-run could select, as for one recorded without IDs.
    Another red run, such as the failure of an older head, counts only where an attempt of it followed, since the hub also takes one the triage named only at the claim.
    Before, the comparison asked for every red run, although the hub re-runs only the named ones since #4882; a re-run recorded without IDs is still judged so.
    Where the triage named only later attempts the list is empty, and the re-run asks for no run.
  - An attempt that followed one of the same run still going when a cancel was sent began later, so its end answers no such cancel (#3633).
  - The hub's own Ready or hold and the planner's record are one case only in the same stay and with nothing undone between them.
    A write that ended without being carried out stands only for a record from before its claim (#3633) that could still run then (#3690): what the planner recorded after it is a step of its own, and one whose hour had passed is a step nobody carried out.
    Only a job of the coordinator may come first, in the same time at the head and after the state it answers began, and only a Review 2 may follow the merge (ADR-1153).
    The state of Review 2 begins with the last of the clean Review 1, the green light checks and the rows of the heavy runs (ADR-3478), that of a fix of red checks with the last of the clean Review 1, the red check and the recorded retry.
  - A Ready, a draft hold or a merge answers no earlier intent once the planner's status refused the step for a pass.
    That holds for `review2_defects` where Review 2 follows the merge as well: the executor reads the same conditions right before it merges and refuses it (`automerge.conditions.review2_holds`).
    An intent whose status turned that way within the hour it could run is explained (`state_ended`), unless a later status allowed the step again for more than an hour.
    How long a step was allowed or refused is the time of the whole period (`parity._periods`): another status that says the same and one that decides nothing, such as `assessment_pending`, do not end it.
  - The planner records a review, a fix, a conflict, a re-run and a merge request once per head (a fix once for each run of the review, and one of red checks apart from one for missing rows; an invalid review is a missing one to it and brings no second record), also when the pull request is closed and reopened, returns to the head or goes back to draft.
    So no record of another time at the head stands for such a later step, and the step without a record of its own is no difference either: it is not judged (`recorded_once`).
    A start and a cancel are recorded anew in every open cycle and for every departure.
- What happened without an intent is a difference only where the kept rows show that the planner had to record one.
  The planner records its status (`status`) in the same pass as its intents, so the statuses say what it saw of a head and since when.
  - The table `parity.PLANNED` says of every kind and every status whether the planner plans the kind then, does so only for the state the kept rows have to show, forbids it, or decides nothing with it; the tests take the same from the planner itself, so a new status fails them.
  - An order, a start or a cancel without an intent is a difference where a status in which the planner plans it stood for at least one pass; beside any other status it is `planner_waited`, and `state_not_kept` where the kept rows do not show the state the status leaves open.
    So a conflict that goes on at a new head, of which the reader keeps no change, is judged by the planner's status.
  - A Ready, a return to draft and a merge are a difference as well where the planner's status refused them, such as a merge of a head it saw as held: another path then did what the planner decided against.
    For the return to draft, `held` is the very status it answers.
    `waits_for`, `earlier_open` and `not_admin` refuse a Ready and a merge, `summary_missing` a Ready: the assessor allows neither there.
    Such a step is `between_passes` only within a pass after something that can end that very status (`parity.LIFTS`), so a light run that ends at a held head excuses nothing.
    The two holds are kept apart (#3633): the end of a wait for a person ends `waits_for` alone, and `earlier_open` ends with the last of the named pull requests, never while one of them is open.
  - A fix of red checks waits for `RERUN_WAIT_SECONDS` after every recorded retry, also when the retry is red again already, since no assessor reports `light_red_after_rerun`.
    Since #5739 the wait after the first second start of a head counts `CI_WAIT_SECONDS` longer, 25 minutes in all, since the planner may wait that long for the proof of a further one (section 5) and no row keeps whether it did.
    So a fix without an intent is no difference when the pull request left the head before that wait and one pass were over.
    A fix for missing rows of the heavy runs (`heavy_test_rows`) is a second step of the same kind, without a retry and a wait: neither one answers an intent of the other.
  - A re-run is recorded as soon as one job is red, while other light runs may still go (`runs.going`); one of those that ends red belongs to it where an attempt of it followed (changed by #4916: before, it was always asked for).
  - A state the planner sees right after statuses `assessment_pending` may have begun since the first of them, so a job given meanwhile can be the one it orders then.
    So may the state of a red check whose run GitHub ended only after the planner's status had named it: the status says since when it was red.
  - A status `assessment_pending` decides nothing but the cancel, which needs no assessment; no status of the head by then is `planner_silent`.
  - A Review 1 is `planner_waited` as well while the light checks of a pull request no task leads are missing or red and the planner starts them without one (ADR-1921, amendment of 2026-12-27).
    Once they run or are green, the planner orders it.
  - Its own route decides which steps it plans at all (section 4), never the name of a branch alone: a pull request on no route (`off_route`), a release step (`release_step`), a fork's head (`fork_head`) and the results of a measuring run (`measured_pull`, ADR-2852) are explained for the steps it does not plan there.
  - It orders Review 2 only after green light checks, so an earlier one is explained where a run and the planner's status both show that they were not green (`light_not_green`), and not judged otherwise.
- Every case is one of four results:
  - `agree`, with the cause `own_write` where the hub carried the intent out itself, which shows the write and not that another path decided the same;
    an intent whose own write ended `stale`, refused or failed never agrees with a fact and is judged by that end;
  - `explained`, only by an entry of the closed catalogue `parity.EXPLAINED`, which names the rule that intends the difference and which the kept rows must prove;
  - `unexplained`, every other difference;
  - `not_judged`, where the hub keeps no fact that decides, never counted as agreement.
    While the mirror is not current, that holds for every run, for a fix of red checks without an intent, and for who set Ready, returned a pull request to draft or merged it.
- Never judged are `status` (nobody else writes it), `ask` (the coordinator's row keeps no reason) and `ci_approve` (the mirror keeps no approval).
- A step whose state lasted less than one pass of the planner is not judged either (`between_passes`): the hub often merges within seconds of Ready, and the planner looks once a minute.
  The same holds for a fix ordered on a red job before GitHub ended its run, when the pull request closed within that pass: no row keeps when the job turned red.
  The same holds for an order given before the planner had a pass to record it, when the pull request was then closed or left the head and the planner recorded the step only once it was back.
  It holds as well where the planner had no assessment of the head from the order until the close, and for a fix right before the close where no light run of the head is kept.
  It is no explained difference, so a day with many of them shows few compared cases instead of parity.
  A Review 2 that follows a merge (ADR-1153) is judged by the same rule: the planner orders it once the light checks are green, so it is a difference only when they were green for a pass before the merge.
- The result is recorded as audit rows `pr.parity` in the default workgroup of the repository's organization, whose members read the same intents already; so a session of that workgroup reads it with `list_audit`.
  - Per day and repository: the count of every kind, result and cause, at most 300 unexplained cases with number, head, kind, cause and time, and last the totals (`compared`).
    The rows of a day are one statement under the lock of the audit's chain, so they have a bound; every kind and cause has a fair share of it, and `unlisted` counts what has no row of its own (#3633).
  - `no_data` marks a day without a compared case, and `unread` counts the pull requests that were not judged since they have more rows than a statement reads; neither is parity.
  - Any other error records no result of the day: it stays due, and a later pass compares it whole, up to seven days back.
    Since #3690 the row `failed` says so in the audit, with the class of the error and the audit result `failed`: once until the repository has another row, however often the day fails.
    The first day of a repository is recorded before it is compared (`begun`), so it stays due like every other one.
  - Since #3690 a day is compared again once the rules changed.
    `parity_store.RULES` is their number, and every row `compared` names the one it was compared by (`rules`).
    When no new day is due, a pass takes the newest of the last seven days whose newest result has an older number, or none, and appends another result.
    The audit keeps the earlier one; whoever reads a day takes its newest `compared` row and the rows right before it.
    A later comparison sees what came after the first one, and of a run, a pull request and its facts the mirror keeps the newest state alone.
    So a case that is a difference by what the hub had kept at the first comparison, and none any more by what came later, is not judged (`seen_later`): a later value never takes a difference away.
    Since #3841 each run whose state is newer than the first comparison counts then as absent or as still going, each on its own (`parity._differed`).
    Where those of one head make more than 100 choices nobody judges them all, and no agreement or explanation of a case from before the first comparison stays there.
    Since #3766 the difference of a merge is found again by when the hub saw the merge (`parity.Case.event`), also where a later run makes it green and its case is the one of its intent again, on an earlier day or not.
    The light workflows of a repository are taken as they are now.
- Since #3633 the causes the first compared day (2026-12-26) showed are read from the kept rows as well:
  - `coordinator_waited` (`explained`): the coordinator had a reason that by its own code forbids that very order for that pull request and head, without a gap, in every period it drove the pull request while the state of the order stood.
    A period counts from one pass of the coordinator on, however late it began, and needs its reason from at most one pass after its begin to its end: who drives the pull request again after a pause decides anew.
    The table `parity_waits.FORBIDS` says of every reason which orders it forbids, and a test asks the coordinator's machine itself for each, so a new reason or another meaning fails it.
    Since #3841 a reason that says that the coordinator has not read the checks (`read_throttled`, `read_failed`, `not_tied`, `not_core`, `not_read_yet`) holds the re-run and the fix of a red check like the Review 2, since they count as pending to it until it reads them.
    A gap, a wait that began later than a pass, and a reason that forbids nothing leave the case `unexplained`, whatever another period shows.
    One task alone drives a pull request at a time, and the one that no longer does writes no row of that; so of several the one with the newest row counts (`parity_waits.together`).
    Since #3690 the coordinator is judged by what was so at that time, as the next lines say.
    From the link of another task with the mode on no row keeps which of them was the one, so nobody takes today's responsible task for that time: a row without a number that can be of either pull request counts for neither (`jobs_cut`), and the time before that link stays with the task that had it.
    Since #3766 whose a row without a number is has one answer for all pull requests of its task (`parity_waits._Whose`): of those that had its head (`parity_store.HOLDERS`) it belongs to the one the coordinator drives without a number, its newest one.
    Where two can be that one, or one was handed back beside another or (since #3841) both were, it counts for neither (`jobs_cut`).
    Since #3903 the head changes of the task's pull requests are read page by page, at most 20,000 (`parity_store.MOVES`): with more the pull request is `unread`.
    Since #3903 the comparison keeps every state of the hand-backs the rows before allow, at most 64, and a row counts for a pull request only where each of them says so.
    The first state beyond ends that for good, and so does a row that takes more than 8,192 looks at a pull request in a state (`parity_waits.STATES`, `parity_waits.WORK`): from then on only a number or a head that one of them alone had says whose a row is.
    `test_parity_whose.py` holds that against a reference of its own over every state two or three pull requests can come to.
    A row of the pass in which the task was linked to a further pull request may be of that one already, so without a number or a head it counts for neither.
    The same holds since #3903 where the link of another task came in that pass.
    The row of a close without a number is since #3903 of the one that was closed by then, by the time the hub keeps of its last close and its last reopening (`parity_store.NEWEST_HEADS`): it can be one the task had handed back.
    Where two were, it counts for neither, and one closed for good has no later row.
    Since #4166 one whose close a row told already takes a second one only when it was reopened after that row.
    Since #3841 the pull requests of the task in every repository are asked, since no row names one: where two of them have one number and the same commit, not even a row with that number says which is meant.
    Only one that had the head within a pass of the row counts, by the kept changes of its head; where they give it to none then, each that ever had it does.
    A job that counts for none is asked for only within its own stay at the head, like every other one.
    Before, two pull requests at one commit both took the one job for their own and both agreed.
    `checks_pending` explains no Review 2 once the kept light runs of the head were green for longer than an hour.
    A reason explains or accuses only for the time the hub is proven to have led the workgroup of the task whose coordinator named it; a day led in part is judged for that part.
    While it does not lead, an ended reason writes no row and an open turn names none, so only a job says something, and every other order nothing followed is `reason_not_kept`: such a day is no evidence of parity for the orders of the coordinator.
    Whether the hub leads is a setting of each workgroup (`hub.wg_hub_leads`, [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "Whether the hub leads is a setting of the workgroup"), off without a row, which an admin changes at any moment; so the comparison never asks what holds now and reads who led from kept rows, per workgroup and time (`parity_led`).
    Each change has an audit row `workgroup.hub_leads`: the workgroup is led from a row that switches it on until its next one, while a process of the hub ran (`hub.hub_start`).
    Before the first such row of a workgroup it was the switch `hub_leads_pulls`, which no row keeps, but which came with the image and was the same for all of a process and every workgroup.
    There the reasons of a wait only a hub that leads writes prove it (`parity_led.PROOFS`, held against the coordinator's machine by a test): a process with an orderly stop led from its start to its stop where such a reason lies between them.
    A process that crashed led only between its first and its last such reason, by the switch and by the setting.
    Whatever no such row proves counts as not led, and `led_seconds` of a row `compared` says how much of the day is proven for the workgroup the row stands in.
    Where the same reason stands in two cases of which one lets the order pass, the case is not judged (`reason_not_kept`).
  - The merge ends no Review 2 (ADR-1153): one the planner ordered before it and nobody gave stays `unexplained`, neither `head_left` nor `coordinator_waited` by a wait that stood until the merge.
    Only a status that refused it within the hour, or a hand-back before the merge, explains it.
    Since #3841 `ordered_before` does as well: the coordinator had given its Review 2 of the head in the same stay, and a session had that job from before the planner recorded the step until the merge.
    It holds only where the kept rows prove all of it: when the job was given, its delivery, that the hub led then, and no Review 2 of the head since.
  - `no_coordinator` is judged per pull request, for all of the time the state of the order stood: no coordinator drove it for a pass then.
    Before the coordinator's first row, after a hand-back, a close of the pull request or the task, or the end of the mode, nobody orders anything until a later row drives it again.
    A hand-back ends without a row of its own once the coordinator can drive the pull request (ADR-3398) or once that is closed or merged, so it lasts until the first row that can only come from that; while another open pull request of the task has the rows without a number, that can be later than the end itself.
  - A job counts for an intent up to 60 seconds before the state it answers was recorded (`parity.BEGAN`), since every row of a pass of the coordinator has the time the pass began, and a pass takes at most about its interval.
    Where the rows do not show every part of that state, the planner's status estimates the rest; a job from before a part they do show answers nothing and is excused by nothing.
  - Without an intent a stay at a head has one case for each attempt of an order (`parity._attempt`): the fix of a red check, the one for missing rows and the fix of each review are looked at on their own.
  - `start_repeated` (`explained`): a start whose write ended refused or failed, after which the hub itself carried out a later one of the same head, open cycle and reason within the hour the first one could run.
    After an attempt of which nothing was carried out and that the hub therefore plans again (`refused:unsent_<code>`, and `refused:limited_<code>` of GitHub's rate limit) that later start explains it however long after it.
    Without such a start each of these attempts stays `unexplained` (`write_failed`), and a start of another reason explains none of them.
    Since #3841 the row `difference` of a lost write names the code it ended with (`outcome`), never a text.
    What somebody else starts explains none either: a permission the hub lacks would stay invisible as long as people start the light checks by hand.
    Such a start is of the case of the refused one and no second difference.
  - `event_not_kept` (`not_judged`): the mirror does not keep the event of runs from before #2801, so nobody knows whether such a run was dispatched; it proves no agreement, no difference and no cancel.
    A dispatched run is no case of a cancel, whoever ended it.
  - `send_back_not_kept` (`not_judged`): a return to draft at a held head without an intent; no row keeps whether the pull request was to go back for the hold.
  - A re-run the hub only records (mode `shadow`) is an order of the coordinator as well, whose session does it: one nothing followed is judged by the coordinator's rows like the others (`coordinator_waited`, `no_coordinator`, `reason_not_kept`).
    The coordinator's own job `rerun` excuses nothing, since it decided the same and only a further attempt shows that it was done; nor does a wait excuse a re-run the hub sends itself.
  - A running fix holds more than its own kind (`parity_waits.BESIDE_FIX`), as the machine decides it: the fix of a Review 2 holds the re-run and the fix of a red check, which come before the fix of a Review 1; the fix of a red check holds the re-run, and a Review 1 while the check is red.
    Since #3841 the coordinator's own job `rerun` holds a Review 1 in the same way, since a red check ends the wait for the reviews.
    The coordinator and the planner count every red check of the head there but the rows of the heavy runs, and the comparison keeps only the runs of the light workflows.
    Since #4199 a Review 1 beside such a job is therefore not judged (`reason_not_kept`) where no light run of the head was red by then: the job was for another check, and no row keeps its end.
    While the checks are pending again beside that fix, a Review 2 waits for them.
    Which fix it was is read from the kept reviews and light runs of the head.
  - A review that runs already (`review_running`) holds the first job of a Review 2 only when it was created after the result of Review 1, since an older one is that Review 1 itself.
    No row names which of the two reviews ran, so outside the step of Review 2 its missing order is not judged (`reason_not_kept`).
  - The writes the hub ended as done after another one of the same Ready are the first one's case (`parity._again`): several sessions ask for one Ready within seconds.
  - Who merged is asked before every agreement: a merge a person did or ordered is `person_merge`, with an intent of the hand-over or without, and proves nothing of it; one whose origin no row names is not judged (`actor_not_kept`).
  - `merged_not_green` (`unexplained`): an ordinary pull request was merged while the kept light runs of its head were red, still going or missing, whoever merged it.
    It comes before `person_merge` and every agreement, so such a merge never passes unnoticed.
    Since #3690 it is always a case of its own on the day of the merge, and the intent it ended says nothing more (`merge_counted`, `not_judged`): one merged a day after its intent would else be in the result of neither day.
    Since #3690 the checks are those of the time GitHub says it was merged (`parity.Merge`), not of the time the hub saw it; it counts on the day the hub saw it.
    A merge is not judged where the mirror does not prove the light runs of its head (`mirror_not_current`, `owner_not_kept`, `state_not_kept`), whoever merged it.
    It is not seen where the platform runs the light checks itself (DFXswiss/backend), for a release step or a pull request on no route, and for a head of which a light run names other pull requests alone.
    The comparison takes the light workflows the hub knows now, so one that did not exist at the time of the merge reads as missing.
  - The rows of the coordinator are read by task and time, page by page back to the time in question (the index `audit_org_target_action_newest`), instead of the newest 1,000 of a task; `jobs_cut` remains only where the row that stood then is more than five pages older.
- Since #3690 every input a verdict rests on has one place in the code that all rules ask, and one that is not proven gives `not_judged`, never `explained` nor `agree` (the docstring of `agent_hub.prflow.parity`):
  - The light checks of a head: of each run the latest attempt, then the run made last, then the higher ID, as the merge gate decides (`automerge.hubfacts.workflow_runs`).
    Since #3766 the end of a run never stands for the time it was made: where the mirror does not know that time, a run may be the last one or not, and a verdict that depends on it is not judged.
    Since #3903 what started a run is known by any of its attempts, as the time it was made is.
    Since #3841 the begin of a run is a type without a plain time (`parity.Made`), so every rule has to say what an unknown one means: it lies before the first kept end.
    So the light checks can have shown one of several things at a time, also where an attempt between or before the kept ones is missing, which may have ended either way (`parity._may_show`), and a state then stands since a time between two bounds (`parity.Since`).
    A wait or a departure explains no fix, re-run or start that such a run may have ended or followed.
    A re-run is judged in every possible world of what it could select and what followed it, and only a result all of them share counts; beyond 100 worlds it is not judged (`parity.WORLDS`).
    Nor does a cancel agree, or have an explanation, while an attempt nobody kept may have gone when it was sent.
    A dispatched run without a kept begin that no other case speaks of is one start that is not judged (`starter_not_kept`), whatever open cycles it can be of.
    A start marked `records` leaves out a workflow that ran before (#3801), so one with a run that may be from before is not judged where it decides (`parity._ran`).
    Since #4916 the second start after a time limit counts as whole without the workflows that had passed by then, and is not judged where the kept rows do not say whether one had and that decides (`parity._kept_going`).
    Since #5155 the same holds for the workflows that still ran by then; the days of the last week are compared again (`parity_store.RULES`).
    Since #5739 it holds for the further start of a head also for the workflows that had run more than once by then, counted as `check_details.RETRIED` counts them (`parity._ran_again`); those days are compared again as well.
    While a reason is open that a delivery about a run of the head was not applied, the kept state of its runs may be an old one, so no case of them is judged (`parity_store.UNSETTLED`, the condition of `ghmirror.ci.UNHELD`).
  - Whose a run was: from when the intent was sent until it expired, one hour after its record, however late in that hour it was sent.
  - The runs of one start: all within one hour, those whose event or begin nobody kept included.
    Since #3766 a run without a kept begin began at the latest when it ended, so a start is `partly_followed` where no hour can hold all of its runs.
  - A job of the coordinator belongs to one head and one time, through its delivery and every later reason of its step: it holds nothing of another head.
    With its first pass at a new head the coordinator lets go of a job with a row; a reason without a job may go on without one, so one from before the head came is not proven there (`reason_not_kept`).
  - A row that tells of a job again (`undelivered`, `session_ended`) is no new job and answers no new intent.
  - A re-run the coordinator ordered for that red run and nobody did is a difference, whatever it waited for afterwards (`parity_waits.gave`).
- The planner orders no Review 1 for a head that adds nothing to its base (#3633), as the coordinator gives none, and its status says `no_change_yet`.
  The intent has its name from the head alone, so it is recorded in the first pass that sees a change.
- Limits: the mirror does not keep who started, re-ran or cancelled a run.
  A start without an intent is therefore a difference only as the first one of an open cycle, where the planner saw the light checks as missing for a pass, and every recorded start before it was stale; after one that GitHub refused or that failed it is of that one's case (`start_repeated`, `write_failed`).
  Every other start, one before the hub's own intent included, whatever became of that intent, and every re-run without an intent is not judged (`starter_not_kept`).
  A re-run the planner failed to plan is one of them, so the evidence of `ci_rerun` rests on its recorded intents alone.
  The mirror keeps the end of a further attempt, never its beginning, so one that ended after the pull request had left the head decides nothing (`came_late`); the same holds for a review.
  Where the platform runs the light checks itself (DFXswiss/backend), no run of them is kept.
  A fix of red checks and a Review 2 are judged there by the planner's status alone, and every kind of run stays `no_light_workflows`.
  While the hub writes its statuses itself, a head keeps the last one while its facts are read again, so a status may then be older than what the planner knows.
  The hub keeps no change of the base, so where the present route and the planner's status do not agree, the step is not judged (`route_not_kept`).
  A planner that stood still shows as `planner_silent` or `planner_waited` and in the few compared cases, not as a difference.
  A session's act under a person's account reads as the person's.
  Another pull request that was at the same commit and has moved on since is known by the links GitHub gives a run alone.
  A row of the coordinator of an ended pull request is looked for with the task responsible for it.
  The hub keeps no end of `not_admin` and `summary_missing`, so a Ready or a merge within a pass after one reads as a difference.
  Nor does it keep when the rows of the heavy runs came, which happens by itself at the same head: a Ready or a merge right after `heavy_test_rows` is not judged.
  The same holds after a status of the light checks where no light run is kept, since they may have turned green right before it.
  The fix of red checks counts as due from the claim of the hub's own re-run and the wait after it; only where no row says that the hub claimed it, after the hour it can be sent in and the wait.
  A pass that takes longer than its minute can leave a state unseen that lasted just over it.
- The statuses are read for the heads the compared day can name or be judged by (`parity_store.touched`), so the heads a long-lived pull request left earlier do not make it `unread`.
  A bound by time alone would lose the status that stood at the begin of the day, since one stands until the next of its head.
  A cancelled run without an intent is judged by the head that followed its own, so that head is read as well for every run that ended since then.
- `tests/platform/hub/prflow/test_parity_simulation.py` runs the real assessor and the real planner once a minute over invented pull requests of a repository with its own re-run and of one without.
  Where another path follows every intent, no case is `unexplained`; without one of the intents, nothing agrees in its place.
  Since the second review of #3400 it also plays the hub's own starts, re-runs, cancels and Readies with stale, refused and partly sent ones, closes of seconds, and runs of two pull requests; every intent is one case, a removed intent or fact never leaves an agreement, and the days a history is cut into have together the cases of the whole.
  It also interrupts the planner's statuses, and plays worlds in which nobody carries out one kind of step: there an intent is explained only by a departure or a status that really ended its time.
  Since #3633 it also plays the coordinator's own rows for its orders: waits, hand-backs, the end of its mode and its return, orders nobody gives, refused starts after which the hub itself, somebody else or nobody starts the light checks, and runs without a kept event.
  Its hub claims a write up to ten minutes after the record, its heads are left and returned to, and it waits for a person and for an earlier pull request at once.
  `test_parity_reference.py` holds the comparison against a judge that knows the truth: in small invented worlds that may go wrong it keeps who did what and why, and says of each intent and of each step without one which results are right.
  Since #3690 it also plays starts torn over more than an hour, other pull requests of the branch that come and go, re-runs that were ordered and never done, jobs of a head that was left, jobs told again, and merges the hub saw late or whose runs it could not apply.
  Since #3766 it also plays runs nobody knows the begin of.
  Since #3841 it hides from every kind of world the begin of runs and attempts before the last one, and delivers runs only after a first comparison: no verdict may then be wrong, and each has to hold in every way the hidden part can have been.
  `test_parity_waits.py` and `test_parity_rules.py` hold the rows of a head two pull requests of a task had.
  The simulation plays no draft hold by the hub and no recovery of a start; it shows that the comparison follows the planner, not that production does.

### Evidence of 2026-12-26 and 2026-12-27

This is a finding and no parity: neither day reaches zero unexplained cases.
The numbers are those of the comparison with the repairs of #3841 (`rules` 3), summed over all compared repositories.

| Day | Compared | Agree | Explained | Unexplained | Not judged |
|---|---|---|---|---|---|
| 2026-12-26 | 4,014 | 722 | 3,232 | 60 | 10,428 |
| 2026-12-27 | 10,544 | 3,154 | 7,272 | 118 | 25,220 |

The 178 unexplained cases of both days:

- 87 are merges without green light checks at which the planner had recorded no merge intent.
  The comparison keeps them `unexplained` on purpose (`merged_not_green`); who merged is not proven.
- 82 are lost starts of the light checks between 2026-12-26 19:42Z and 2026-12-27 09:59Z, repaired by #3056, #3240, #3639 and #3643.
  Each of their rows names the refusal `refused:throttled`.
- 3 are returns to draft near a successful update of the pull request by a session of the same task.
  That the update caused them is not proven, so they stay `unexplained`.
- 5 are orders of the planner, a fix or a re-run of a red light check, at four heads where the coordinator gave a Review 2 instead (agent 3319, agent 3341, app 2447 and two of app 2452).
  There the planner was right; repaired by #3478 (ADR-3478): a Review 2 waits until the light checks are green.
- 1 is a false difference of the comparison (app 2423): a Review 1 the planner ordered at a head whose only red check was a render of the visual baselines, for which the coordinator had given a re-run.
  Both count such a check, and the comparison knows only the light workflows.
  Repaired by #4199 (`rules` 6): such a Review 1 is not judged.

Before #3841 the comparison had 4 more: 3 other false differences, and a Review 2 the coordinator had given before the planner recorded it (agent 2787, now `ordered_before`).

What these days do not show:

- `merge_request` has one agreement a day, and `draft_hold` and `ci_cancel` have none.
  So they are no evidence for `hub_pr_merge_handoff`.

## Consequences

- No GitHub command, label or bot comment starts or permits anything in a migrated repository; the hub alone decides from validated facts.
- Duplicate, out-of-order and lost events change the timing at most, never the outcome.
- The employee write path adds no token and no bypass: the one credential, of the agent's one existing GitHub App `dfx-agent`, stays with the hub, and each of its writes has its own operation scope.
- Until step 4 nothing changes for any repository, person or session.

## Open points and handoffs

- Step 3: the evidence of parity from production, read from the audit rows `pr.parity` (addendum "The parity comparison").
- Part 1: the fields of `plan.Assessment` (review state per run, light state with `not_required`, holds, Ready and merge allowance) for exactly one head.
- Part 2: the record behind `writepath.Grant`, the installation that carries out an allowed write, and the intake of `merge_request` with `needs_person`.
- Part 4: the explanation of `agent/hub` and the deferred intents shown through the Agent API.
- Part 5: the switch that marks a repository migrated, read by `triggers.authority`.
- Part 6: the guard keeps its comments, statuses, Ready marking, fork approvals and held-run drain until the parity of step 3; then this part's intents replace them.
  The orchestration now plans and carries out the fork run approval as well (`ci_approve`, the addendum of the fork run approval); the held-run drain and the environment approval stay with the guard, since no core repository enables them.

## Alternatives considered

- **React to each webhook at once**: refused; a lost or late event would leave a wrong state, and a replayed one would act twice.
- **Keep the comment commands for people with write access**: refused by the mandate; with Triage no person has write access, and a command is no scoped, audited authority.
- **Give employees a short-lived write token**: refused; a token leaves the hub, can be copied and has no ref scope narrower than GitHub's rulesets.
