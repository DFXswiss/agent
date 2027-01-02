# ADR-497: A moved target branch is never a reason to wait

Status: Accepted (2026-12-02); amends [ADR-352](352-base-into-task-branches-in-seconds.md) sections 3 and 5; amended by
[ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) (2026-12-04): a conflict notice also reaches a
session in a turn, a session on another device and a failed task, once per conflict state; amended by
[ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md) (2026-12-05, [E-72](../KONZEPT.md#e-72)): the GitHub read of the
moved-target check uses the task owner's identities while the owner writes in the workgroup, and the person of the
last turn is the answer's attribution in the audit only.
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): the keeper's GitHub reads with the person's identity, its merge commit and the moved-target check run in the central executor, never on a runner device of the platform (§2, §4, P4); devices of an organization keep this decision until D-538-1 (§6).
Amended 2026-12-15 by rule E-88 ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md) P9; ADR-538 §4b point 7, pull request #1320): the keeper's reads and the moved-target check leave the central executor for the hub; who writes the keeper's merge commit is ADR-1316 D-4, where the moved-target check runs is its D-5.
Superseded in part by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (work package P9a, #1965, decision D-4): the branch keeper is gone - no platform commit merges a base into a task branch and the keeper's notices are no more;
the conflict watch of ADR-608 tells every session of a conflict (`watch.NOTICE`), the migration note is the refusal text of `github.merge` (`github.migration_note`), and the transfer kinds `keeper_export` and `keeper_import` are refused (`header_invalid`); the moved-target check stays as decided here (P9b, D-5).
Amended 2026-12-19 by the owner's correction (pull request #1785, [amendment below](#amendment-2026-12-19-the-merge-restriction-is-deleted)): the restriction that a session merges its base into its own branch only on a conflict, a migration number or the owner's order is deleted; the rest of this decision stands.
Amended 2026-12-21 by [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) (addendum "fewer GitHub reads and no turn that only holds a job back"): tests or reviews named as undone count only next to a moved target branch, as decided here (the check had taken "the checks have not run yet" alone for the excuse).
The same addendum leaves the answer to the hub's next job where the turn rules the hub sends with a mode say so (`answer_turn_end` false, the working mode `coordinator`); such a case is still counted and reported - since ADR-1316 P9b the hub decides it `final` `unanswered` ([amendment below](#amendment-2026-12-21-the-check-runs-on-the-hub-its-text-rule-in-the-guest-adr-1316-p9b)).
Amended by the ADR-1417 addenda "The hand-back" and "An early stop no job continues": a task in that mode for which the hub drives no open pull request with a change gets no turn rules, so its case is answered again (the hub's decision reads `coordinator.store.normal_turns`).

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-25](../KONZEPT.md#e-25)
- Deviates from DESIGN.md: no
- Summary: A moved target branch is never a reason for a session to wait, pause, defer tests or reviews or leave work unfinished.
  The session rules say so to every session, the branch keeper no longer merges a clean base into task branches or tells sessions about it (only a conflict or a migration number the base took gives a notice, and the notice says exactly what to do), and the platform checks every turn end of a session with a pull request:
  a turn that ends with a moved target branch as its reason while GitHub reports no conflict is counted (metric and audit) and answered with the rule.

The owner, 2026-12-02: "Make sure that in the whole agent project it is guaranteed that an agent never uses the fact
that the target branch has changed as an excuse.
Never."
(Numbered after its pull request, `adr/README.md`.)

## Context

With more than thirty open pull requests against `develop`, `develop` moved every few minutes on 2026-12-02, and
sessions stopped for that reason:

- a task whose change was finished did not run its full suite and went idle: the suite runs only once, on the final
  state, "when develop stops moving";
- tasks merged `develop` again at every move, reported "develop has moved again, merged, not tested" and went idle -
  a loop that never reached tests, reviews or Ready;
- others wrote that tests "wait for the final state" while their branch held no open change of their own.

What gave them the reason:

1. **The branch keeper** (ADR-352 section 3, `github.keeper`): every 120 s it merged each clean move of the base into
   the branch of every idle task and woke the session with a notice ("merged the new commits of develop ... nothing is
   needed from you").
   Each merge is a new head: the local CI report, a review whose later changes are not all
   Markdown, and the CI run of the old head no longer count, so a finished session had to start over - and the next
   move of `develop` made the next merge.
   Its `behind` notice told a session to merge a base that had no conflict.
2. **ADR-352 section 5**: "the full `make platform-ci` runs once, before the merge into the base" - read together with
   "the exact clean signed final head" (CONTRIBUTING.md, `docs/pull-request-lifecycle.md`) and a personal rule "the
   whole suite only once, on the final state", "final" became "when the base stops moving".
3. **The sender line** of the keeper's notice (`speaker.PLATFORM_BRANCH`): "the base branch of a pull request of this
   task moved" - a movement as such presented as news for the session.

No text said that a moved base is no reason to wait, and nothing noticed a session that stopped for it.

## Decision

### 1. The rule, where every session reads it

The session rules (`images/harness/RULES.md`, section "A moved target branch is never a reason to wait"), which every
session of every organization gets before it works, and `CONTRIBUTING.md` of this repository: a moved target branch
is never a reason to wait, to pause, to go idle, to defer tests or reviews or to leave work unfinished; "final state"
always means the state of the session's own change.
(Until 2026-12-19 this rule also said that the target is merged in only on a conflict, a migration number or the
owner's order; that restriction is deleted, [amendment below](#amendment-2026-12-19-the-merge-restriction-is-deleted).)
A test fails when the section
is removed (`tests/platform/images/test_harness_rules.py`), and no sentence of the rules may say "stops moving",
"until develop" or "when develop".

### 2. The branch keeper sends nothing for a moved base alone

- **Clean and nothing to fix** (no conflict, no finding of the branch's migration numbers, ADR-386): no merge, no row,
  no notice, and the workspace is not exported; the base tip and the branch head are remembered, so the next round
  costs two ref reads until one of them moves - a later commit of the branch may conflict with that base tip, and that
  conflict is told (log `runner.github keeper quiet`).
  A working, idle or suspended session hears nothing and its
  branch keeps its head - tests, reports and reviews it finished stay valid.
- **Conflict**: the notice as before, saying exactly what to do (`github.merge_base`, resolve, commit, push), then to
  run the checks the repository's rules require for the new head and go on - never to wait for the base to stop.
- **The base took migration numbers of the branch** (ADR-386 sections 1 and 3): the branch must change anyway, so the
  keeper still merges and renumbers when the workspace is the branch head (`merged`, `stale`), or names the numbers to
  take (`behind`).
- **A finding of the branch's migrations the keeper renames nothing for** (a changed base migration, a name that is
  not `NNNN_<name>.sql`, a rename held back): no merge; the notice `findings` (runner migration `0061_keeper_findings`
  adds the outcome) tells the session to make the change in a commit of its own, and the same finding on a later base
  tip is not told again (its note is stored with the row once the notice reached the session, column `findings`, so
  also not after a restart of the daemon; a round whose note differs from it - no findings, other ones, or findings the branch fixed before a late notice -
  forgets it, so a finding that comes back is told).
  Catching up with the base fixes no finding: a `findings` notice that could not be handed over is told late unless
  the branch fixed its findings meanwhile.
  Each notice says that the new head needs the checks the repository's rules require for a new head,
  to run them now, and never to wait for the target branch (until 2026-12-19 it also said not to merge the target
  again without a conflict; deleted by the amendment of that day).
  Amended by ADR-504 §7: on a branch that repairs a duplicate of the base the notice never asks to undo the rename;
  until `released.txt` can be trusted it says "repair of a duplicate: the review decides which files are unreleased".
- **A pull request from the identity's fork** (step 7, `keeper.watch`): the keeper never merges into a fork, so before
  this nothing told such a task of a conflict.
  Every round reads GitHub's `mergeable` of the pull request; when GitHub
  reports that it no longer merges, the row `conflict` is written for the base tip and the notice is handed over, once
  per base tip, retried while it could not be handed over, waking a suspended session.
  Amended by c92f3ca0
  (2026-12-08): GitHub's `mergeable` false only starts the check - the conflict counts once the merge of the current
  base tip into the head confirms it, read in the repository, which holds the fork's head commit (GitHub keeps the
  answer of an older tip until it recomputed, and such answers told conflicts that did not exist); the row names the
  conflicting files; and the notice no longer names
  `github.rebase` - the owner's rule allows only a signed merge commit, no rebase and no forced push - but moving the
  pull request into the repository with a new branch name and merging its base there, since `github.merge_base` does
  not take a fork.
  Once the task moved it so (a branch of the task in the repository at its head commit,
  `keeper.moved`), its conflict is told no more, on no base tip.
  Amended on 2026-12-09: `github.merge_base` takes
  the task's own fork branch, so the notice names a signed merge commit there (`github.merge_base`, `github.commit`
  with `merge: true`, `github.push`), never a move; `keeper.moved` only stops telling a pull request that was moved
  before.
  A task is told of a conflict this way whether
  it is idle, waiting for a person or suspended; a turn in progress gets it in the first round after the turn.
- The sender line `PLATFORM_BRANCH` names a conflict or a migration renumbering, not a movement.
- ADR-352 section 5 is amended: after a merge the tests the repository requires for the new head run at once; the
  full suite runs on the finished change, never "once the base stands still".

### 3. Enforcement: the platform answers a session that stops for it (`github.moved_target`)

Where this check runs changed with the amendment of 2026-12-21 below: since ADR-1316 P9b the hub runs it (`agent_hub.movedtarget`, notice kind `moved_target`), and the runner neither checks a turn end nor reads or writes `runner.moved_target`; this section keeps the decision as it was taken.

In the branch keeper's tick, after its round, the runner checks every main session of a task with a pull request it
opened on this device (the keeper's candidates and also pull requests from a fork) once per turn end; an outcome that
is not final (GitHub cannot say yet, the answer could not be handed over, a failure) is checked again in the next tick.
A case is:

1. the session is `idle` or `suspended` and its last turn ended normally (`Stop`);
2. its final text has a clause that gives the target branch's moving as the reason to wait, stop or leave work for
   later ("develop moved, so I wait", "since develop is a moving target I test at the end"), names it next to tests
   or reviews left undone ("develop moved again, merged, not tested"), waits for it to stand still, or waits for a
   "final state" (narrow patterns, English and German, tested with the observed sentences and with legitimate ones);
   the moving in one part and, in the part right after it (the next piece of the clause after a comma, a dash or an
   "and" before a new subject, a lead-in or a bare wait, the next clause, or the first piece of the next sentence), tests or reviews left for later or a bare wait,
   pause or stop ("develop moved again; I pause here", "develop moved again, I'll wait", "develop moved again.
   I'll
   wait.") count the same, as does the reason given after the waiting ("I
   wait because develop moved", "the suite is paused because develop moved"), so neither a `;` nor a missing "so"
   decides (the part right after the moving takes the same holding as the ", so" form, also going idle or leaving
   work unfinished); waiting for something else ("I wait until the test run finishes") and a bare stop after a report of finished
   tests or reviews ("suite green, both reviews posted, develop moved meanwhile, and I stop here") are no excuse; a phrase whose negation is bound to the waiting, pausing, stopping or
   deferring ("never a reason to wait, to pause, to defer", "I did not wait for it", "I do not pause or defer
   anything", "no test was deferred", "ich warte nicht") states the rule and is taken out before the clause is read;
3. the session finished nothing and nothing of it runs (a question or a request to a person counts for nothing since
   ADR-2911 as amended by #3282, because every one is refused): no `task.complete` or passing `review.verdict` of
   the task that succeeded in the last turn (also by a subagent), no `test.run` of the task still running and no
   subagent at work; refused, denied, duplicate, failed or expired operations count for nothing, and a passed test run
   is no finished work (the reviews may still be deferred);
4. GitHub reports no conflict for the session's open pull requests and at least one is still a draft (`mergeable`
   false or `mergeable_state` `dirty` is a conflict being resolved; every open one out of draft is finished work;
   a pull request that is closed, merged, outside the workgroup's repositories or refused for good (not found, gone,
   forbidden other than for single sign-on) is nothing to work on, and the others decide - final; unknown, no
   identity, a passing refusal (single sign-on, an expired token, a server error) or the account's quota below its
   reserve leave the session for the next tick).

Each case is counted once per turn end (metric `agent_runner_device_target_moved_idle_total`) and reported as audit
`runner.alert` `{alert: target_moved_idle, value: <answers in a row>}` with the task and the session, which the people
of the workgroup read in its audit.
The session gets the platform's answer with the rule and the instruction to
continue (sender line `speaker.PLATFORM_RULE`, attributed to the person of its last turn while the device's verified log
still gives that person `wg:write` on the session's workgroup, else to nobody - `credentials.acting.continue_turn`,
the audit only; the GitHub read of item 4 uses the task owner's identities while the owner writes there,
`credentials.acting.writing_owner`, ADR-636; cause `branch`; a suspended
session is resumed for it), only while no prompt of a person waits and no credit or model pause holds it.
At most two
answers in a row per session; after that the case is still counted and reported, so a session that ignores the rule is
shown to people instead of being woken forever.

Structured signals decide everything but item 2.
A reliable check without reading the text would need the session to
declare why it ends a turn (an operation or a structured end state) - a larger change of the guest and the harness
that this decision does not make; the text check is kept narrow and is only one of four conditions.

## Consequences

- A moved `develop` changes nothing for a session whose pull request does not conflict: no notice, no new head, no
  repeated tests or reviews.
- A conflict or a renumbering is told at once, with exactly what to do and what the new head needs.
- Pull requests are no longer kept current with their base by the platform: GitHub's own "Update branch" or a merge by
  the owner remains; the human who merges sees the state GitHub reports.
- Not covered: a session that stops for this reason without saying it in a sentence the patterns know, or with a
  part in between ("develop moved again: I merged it; tests later"); subagent sessions (their parent is checked); pull requests opened by a
  person or on another device.
  The checked turn ends and the answers in a row are stored (runner migration
  `0059_moved_target`, with the turn start the check read since `0062_moved_target_turn_start`; a turn end is settled,
  its drafts no longer read, only once a second check confirmed it under the same turn start), so a restart of
  the daemon neither counts nor answers a turn end again; the metric itself
  counts since the daemon started, like every device counter.

## Open points for the owner

- **"Require branches to be up to date before merging"** (ADR-386 section 1, a repository setting): with it, the
  merge of a pull request whose base moved needs an update of the branch first - a new head that, under this
  repository's review rules (CONTRIBUTING.md, Ready for review items 2, 4 and 7), voids both review runs and the local
  CI report unless the update changes only Markdown.
  This decision does not weaken those rules; whether the update is
  made at merge time by the person who merges, or the review rule learns that a merge commit bringing only the base
  cleanly keeps a review, is the owner's decision.
- **The legacy coordinator** (`agent_cli`, `docs/issue-coordinator.md`, A38 mode) binds its local-test and readiness
  evidence to the base it measured (`coordinator_common.reopen_base_bound_checklist`) and measures again after a base
  move.
  It reruns rather than waits, and its evidence binding is part of the A38 protection; it is left unchanged
  here and named for the owner.

## Amendment (2026-12-04, ADR-608)

Decision, bullet "A pull request from the identity's fork": "handed over, once per base tip" and "a turn in progress
gets it in the first round after the turn" are replaced.
The central watch
([ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md), `github.watch`) reads every linked pull
request of an open task, a fork's included, and tells its conflict to the task's session in any state: idle or
suspended through the keeper's round as before, in a turn at once - the guest holds the notice for the agent's next
step (#498) -, and for a session that failed or stopped through the hub, which starts the next session for it.
Since
c92f3ca0 (2026-12-08) a fork's conflict has its file list like any other: the merge of the current base tip into the
fork's head is computed in the repository, which holds that head (the keeper still never merges into a fork), so a new
head with the same files is the same conflict (ADR-608 section 2).
Before, it had none and was told again on every new
head.
The keeper's own round of a
fork's pull request keeps its rule of once per base tip; the watch writes into the same row, so a conflict is told once
by whichever reaches the session first.
Once the task moved the fork's pull request into the repository (`keeper.moved`,
c92f3ca0), neither tells its conflict again.

Since 2027-01-02 a conflict is the pull request on one head until a clean read, for a fork's pull request as well: a new
head is told again, and a new tip of the base is not ([ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) section 7).

## Amendment (2026-12-19): the merge restriction is deleted

The owner corrected this decision on 2026-12-19 (pull request #1785): a routine update of a pull request's own working
branch from its declared base needs no permission and no reason.
The restriction of section 1 - merge the target into the branch only when GitHub reports a conflict, when the platform
names a migration number the branch must change, or when the owner orders it - is deleted, together with every
equivalent of it: the description of `github.merge_base` in the session rules ("never only because the base moved"),
the keeper's notice of a new head ("never merge it again without a conflict", section 2) and the platform's answer of
section 3.
Nothing replaces it: no other permission rule, no standing order, no list of allowed reasons and no approval prompt.

Unchanged by this amendment:

- a moved target branch is still never a reason to wait, to pause, to defer tests or reviews or to leave work
  unfinished, and "final state" still means the state of the session's own change; the check of section 3 still
  answers a session that stops for it;
- every merge is a new head: its tests and reviews follow the repository's rules for a new head, and its commits are
  signed;
- the branch keeper does exactly what section 2 says (no merge or notice for a clean base alone), and nothing merges
  the base automatically at every move;
- an explicit stop or read-only scope a person gives a task, the ordinary access controls, and the rules for landing a
  pull request in its target and for releases.

The consequence "Pull requests are no longer kept current with their base by the platform" stays true of the platform;
the task's own session may now keep its branch current as well.

## Amendment (2026-12-21): the check runs on the hub, its text rule in the guest (ADR-1316 P9b)

The check of section 3 left the runner with ADR-1316 work package P9, decision D-5 (contracts/changes/ADR-1316-P9b.md).
The hub writes the text rule of item 2 (`agent_hub.movedtarget.rule`, the same patterns), and the guest of a main session applies it to the final text of each turn (`agent_guest.moved_target`).
The guest names only the rule's version, never the text; the runner carries it as the outbox audit `session.target_moved`.
The hub's rule holds only the patterns, and a change of them raises its version.
How the patterns combine (`agent_guest.moved_target.reason`) is guest code under the guest change `MOVED-TARGET-RULE`, shipped with the golden: a change of that algorithm is a new guest change, never a new version of the rule.
The hub decides items 1, 3 and 4 from its own state (`agent_hub.movedtarget.store`): the session, the task's operations and subagents, and the task's own pull requests in its pull request state (ADR-1137) instead of a GitHub read.
Every passing `review.verdict` of item 3 is now every succeeded one, since the hub keeps no verdict's outcome in the clear; a pull request outside the core repositories is not checked.
The answer goes to the session through the hub's notices (kind `moved_target`) with the same sender line, without the quote of the session's sentence; at most two answers in a row stay the bound.
That sender line is now the hub's own sentence (`agent_hub.movedtarget.texts.LINE`); the runner's `speaker.PLATFORM_RULE` is gone, and the runner's table `runner.moved_target` is no longer read or written.
The answer's prompt carries no acting person: the device stores it for nobody, as every notice of the hub (`agent_runner.modes.drivers.deliver` without an actor), where the runner's former answer continued the person of the session's last turn (`acting.continue_turn`); it is the platform's own answer, not an instruction of that person, so the audit names no person for it.
The device hands the answer only while the session still rests at its turn's end - its record `idle` or `suspended` and no instruction of a person waiting - and reports it `held` otherwise (`agent_runner.notices.delivery.TURN_BOUND`), so it never follows a person's prompt.
The case is bound to the turn's end the hub holds - the session's `idle` or `suspended` transition, by its `seq` - and every comparison of turns is in that order, never by a guest's or device's clock; the operations that make a turn end legitimate are bounded by the hub's time it received the transitions.
An answer counts toward the row only when it was delivered and the next case's turn is the first turn after it, started by the platform's prompt; any other turn between the two cases - a person's prompt, typed text or a turn that ended without a case - starts the row anew, as before.
A case past the bound carries the count on, without a delivery: the next case of a platform prompt's turn right after it stays past the bound with the next count, until another turn comes between.
Each case and its outcome are in the session's audit (`session.target_moved`, `session.moved_target`) instead of `runner.alert` `target_moved_idle` and the metric `agent_runner_device_target_moved_idle_total`, which are gone.
Where a mode on for the task says through the hub's turn rules that no turn end is answered (`answer_turn_end` false, the coordinator mode, ADR-1417 addendum of 2026-12-21), the hub decides a case to answer `final` `unanswered`: it is counted and audited, and the mode's next job continues the session.
Rule version 2 carries the runner's fix of 2026-12-21 (#1948): the deferred-work part of a cause is one group, so a sentence that only says checks have not run yet is no case.
A runner before version 20 (`agent_hub.notices.moved_target.MOVED_TARGET_RUNNER`, the raise file `PR-1970.json`) keeps its own check and is listed no such answer, so no session is answered twice.
