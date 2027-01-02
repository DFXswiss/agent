# ADR-3487: A finished pull request is decided at once

Status: Accepted (2026-12-27), on the owner's order of that day that the hub's own Ready must not make its facts stale and that the green status of the last check triggers the decision directly.
It amends [ADR-2939](2939-the-facts-of-a-merge-are-built-by-the-event.md) and [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) section 2.

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: a Ready keeps the facts of its head, a merge state GitHub has not computed yet decides nothing and is read again, and every build is followed at once by the decision and the coordinator's step.

(Numbered after its pull request, `adr/README.md`.)

## Context

DFXswiss/agent#3449 was finished on 2026-12-27 and still waited 4 minutes and 4 seconds for its merge.

- **Green status to Ready, 93 seconds.**
  The coordinator decided only in its sweep, once a minute, which no check woke.
  The Ready was then a step of the session.
  Why the hub's own Ready did not act is not proven: a Ready the hub dropped left no trace, neither in the log nor in the audit.
- **Ready to rebuilt facts, 72 seconds.**
  A Ready moves `hub.core_pull.changed_at` like every other change, so the facts of the same head counted as old and were built anew.
- **Rebuilt facts to the merge, 79 seconds.**
  GitHub computes on demand whether it can merge and answers `mergeable` null meanwhile.
  The build turned null into "not mergeable", and the hub then left the pull request alone on that build for a minute.
  That GitHub answered null for #3449 is inferred, not proven.
  The reader also decided the pull requests of a pass only after the last build of that pass.

## Decision

1. **A Ready alone keeps the facts of its head** (`agent_hub.automerge.readied`).
   The delivery notes the times of the row before and after it when it changed nothing but the draft.
   The next build then asks GitHub for the pull request once and for the checks of its merge commit, takes the new draft and the merge state into the kept facts, and builds nothing else.
2. **Any doubt ends in the whole build.**
   The facts are kept only while all of this holds:
   - they knew the state right before the Ready, and no delivery that changes a fact was handed to the pull reader between the build and the Ready or since the Ready.
     Every such delivery moves `hub.core_pull.changed_at` in the transaction that hands it over;
   - GitHub's own answer says the same as at the build of the draft, beside the draft and the merge state;
   - the inputs from the hub's own tables, the setting for ignored test runs among them, the proven tips of the base and of the default branch, and the standing answers about the repository and the rules of the base are the same;
   - both tips were first seen at least 10 seconds before the build's answers about their files were asked, because GitHub may answer files from an older copy until then.
     The builds of one pass share answers for 30 seconds, so the oldest answer the build used counts, and a missing file is as old as the listing that says so;
   - the answers about the repository and its rules that the build used are the ones that stand, compared by their content, both when the build is remembered and right before the facts are kept: one may expire or be replaced without a delivery that says so;
   - the build asked for nobody's right to write, because it may come or go and no delivery says so: nobody approves the head, and while the comments decide no visual review of a comment counts;
   - the build is at most `REBUILD_S` old, no read of it failed, and it judged no ignored row, because the task such a row names may close;
   - nobody holds the draft, the rows of its heavy runs are judged, and the head is neither a fork's nor a release's;
   - neither the old nor the new merge commit of GitHub, also when they are the same, has a check or a run of its own;
   - the delivery ledger knows no lost delivery of a check that the head's rows may lack, and no rebuild of the mirror runs (`mirrored.doubtful`), asked before GitHub is and again right before the facts are kept.

   Amended on 2026-12-28 after Review 2 of #3487: the default branch, the standing answers, the ignored and unjudged rows and the checks of an unchanged merge commit were missing in this list.
   A Ready could keep a green result that a whole build would have turned red.
   Amended again on that day after the reviews of #3649: the age of the shared answers, a renamed default branch and an approval that does not count yet.
   A build also reads the setting for ignored test runs only once, so the one it judged by is the one compared.
   Amended a third time on that day after Review 2 of #3676: the answers a build used are compared by their content, no longer by the count of the changes said meanwhile.
   Amended a fourth time on that day after Review 2 of #3700: the second look takes the time right before the facts are kept, and an answer about the repository or its rules asked before a delivered change is asked again by every build.
   Amended a fifth time on that day after Review 2 of #3748: a build that runs while such a change is delivered keeps no facts (`outdated`) and is repeated, so nothing is decided on the old rules.
   Amended on 2026-12-30 (#4477) after the reviews of #4451: the carry asks the ledger itself for a lost delivery of a check.
   Before, only a mirror that could be loaded named the loss, so a Ready kept the green facts of the draft over a lost failure while a gap was open or the ledger was behind.
   Refusing every carry without a loaded mirror was rejected: a comment another repository misses or a ledger that is behind says nothing of the head, and an ordinary Ready would then pay a whole build.
   The question is two short reads of the database (`mirrored.OLDEST`, `losses.LOST`), asked twice, and no request.

   The facts keep the time of their build, so they age as before.
   A pull request that goes back to draft is always built.

   A delivered GitHub review moved `changed_at` only through the reader's queued read, so a Ready before that read would have kept facts without it.
   Now the delivery itself moves it (`pulls.handoff.OUTDATED`), always beyond the row's newest time.
   This holds for every action and state of a review, because even a mere remark replaces its author's approval of the head.
   While the review comments decide (switch `records_decide` off), an edited or deleted comment moves it as well; a new one shows in GitHub's count of comments.
3. **`mergeable` null decides nothing.**
   Both jobs, `pulls.ready` and `pulls.read`, read the pull request again after 1, 1 and 1 second.
   When GitHub still has no answer, the kept facts say so (`mergeable_unread`), and no merge is ordered, refused or assessed on them.
   The pull request is built again at once and after 4, 15 and 60 seconds, as one with missing facts (ADR-2939 point 7).
4. **Each build is followed at once.**
   The reader decides a pull request right after its own build, as `pulls.ready` does.
   A decision that a build asked for ignores that the same facts were decided before.
   A decision that fails is logged and ends no other build; the job raises the first such failure at its end.
5. **The coordinator takes its step right after that decision**, for exactly the tasks that drive the changed pull request.
   It also takes it when a build that failed or left facts missing succeeds on its repeat.
   It decides no pull request within a minute after the hub recorded its own Ready of its head, so the session is not asked for the same Ready.
   The sweep stays as the net.
   Amended on 2026-12-31: **the step runs in a job of its own**, `coordinator.step` (`coordinator.jobs.step_noted`).
   The build only notes the pull request in memory (`coordinator.noted`) and wakes that job, so no build waits for a step.
   The end of a session's turn notes its task in the same way (the signal `session.rested`), and so do the end of the task's last operation, its closing (the signal `task.state`) and the switch-off of its mode.
   For a noted task that is closed or out of the mode, the job decides the other tasks in the mode that share an open pull request with it, and tells the session of one nobody drives any more ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "The way back").
   The flow notes a pull request in the same way once it recorded that the start of its light checks is lost (`ci_lost`, #4824), because no build follows that record.
   So does the end of a merge request, of any origin and also without a link or by a person's cancel (`merging.requests.note_ended`), and a decision that took the outcome of an attempt or stopped a link (`automerge.hubdecide.note_end`).
   Among those ends are the ones of a person's own release merge (`personacts.settle`) and of the request that gives way to a person's release approval (`release.routes`).
   So is the end of the hub's queued request that gives way to the merge a person asks for (`merging.requests._end_hub_wait`), on the page (`merging.routes`) as well as through a session's `github.merge` (`operations.routes`).
   Each notes the pull request after its commit, so what now holds the merge becomes a job or a wait without a sweep.
   A transaction that is rolled back ends no request and notes nothing.
   Each pass decides every noted task once, whatever number of its pull requests changed: the first note waits 0.3 seconds for others of the same event.
   A task the job decided less than 0.6 seconds ago waits for the rest of that time, because a push to the base changes the facts of its pull requests one after another.
   A task whose row another transaction holds is tried again after 0.2 seconds, and not before, whatever else wakes the job.
   Each of these waits together with the first one stays below one second.
   That bound holds for these waits alone: a pass decides its tasks one after another, so with many tasks noted at once the later ones wait for the decisions before them too.
   So ten pull requests of a task whose facts change within 0.3 seconds are one decision, ten that change 0.08 seconds after each other are two, and ten that change a second after each other are ten.
   When the job cannot read the tasks, it puts every note back and tries again after 0.2 seconds, then after twice as long each time, at most a minute; a new note does not wait for that.
   A pass such a note wakes and that cannot read the tasks either sets no retry of its own while an earlier one is still to come.
   A note lost with a restart costs the time until the sweep reaches its task: a pass decides at most 500 tasks, the first pass of a new process the first 500, and each further pass goes on after them.
6. **A dropped Ready names its reason in the log**: `ready not recorded … reason=…` and `automerge.hub_decide ready dropped … reason=…`.
   The log is the place, because the decision is rolled back together with its audit rows.
   A hub process writes `ready not recorded` again for a pull request only when its head or the reason changed.
7. **The hub's own Ready and the merge are one step** (added on 2027-01-02, `agent_hub.automerge.ownready`).
   The cause was DFXswiss/backend#7637: 2 minutes and 46 seconds from the Ready to the readable facts, and 8 minutes and 25 seconds to the merge order.
   - GitHub's answer to the Ready names the head, that it is no draft any more, and the merge state.
     So the job that wrote the Ready knows everything that point 1 asks GitHub for, and asks nothing.
   - Right after it recorded the Ready, and in one transaction, it takes the row out of draft and keeps the facts for the new time.
     Then it decides the pull request at once, which hands the merge to the executor and wakes it.
   - The facts are kept only while the row still has the head of the answer and the time the facts knew, or the one the delivery of this Ready alone moved it to.
     Nobody may hold the draft, every fact was read, no approval counts, and the head is neither a fork's nor a release's.
     The facts are at most `REBUILD_S` old, the ledger knows no lost delivery of a check, and the merge commit they were built with has no check of its own.
   - The merge state must be `clean`, or `unstable` where the build of the draft found nothing but the hub's own statuses open (`own_open`).
   - Any doubt leaves the Ready to point 1, as before; the log names it (`automerge.own_ready … facts not kept reason=…`).
   - The memory of the draft's build is not asked, so a restart between the build and the Ready costs nothing.
     What it proves beside the draft, the rules and the tip of the base, holds for these facts as for those of a pull request that never was a draft, until their next build.
   - No condition of the merge changes: the decision is the one of every build, and the executor asks its last checks right before its write.
8. **A write that says nothing of the facts does not make them old** (added on 2027-01-02, `agent_hub.pulls.still`).
   Two writes after a Ready move `changed_at` and change no fact: the delivery of a Ready the row already shows, and a read that finds the merge state not computed yet, with the read after it that has it again.
   In the transaction of such a write, facts that knew the row right before it know it right after it.
   This holds only for a mergeable head out of draft whose last merge state stays current.
   The second case was the cause at #7637 as far as the code shows it: the read after the Ready aged the facts that point 1 had kept or was about to keep.

## Consequences

- No condition of a merge changes.
- A green check needs no new trigger: its delivery already begins `pulls.ready`, and the decision and the step now follow that build.
- `agent/light-checks` stays outside of this: it is the hub's own display (a check run since ADR-3794), made from the checks whose deliveries begin the build.
- The hub's own Ready costs no read at all (point 7).
- Any other Ready costs usually four reads in place of a build: the pull request, and the check runs, statuses and workflow runs of its merge commit.
  The hub's own rows prove those three only about 65 seconds after the Ready.
  Another merge commit adds the same three, a merge state `unstable` the checks of the head, and a merge state GitHub still computes up to three reads.
- A draft someone approved, or one built right after a push to its base or the default branch, is built whole after its Ready.
  So is one of whose checks the ledger knows a lost delivery, also while GitHub may still send it again, and one whose Ready falls into a rebuild of the mirror.
- The reader's builds may wait up to 3 seconds for the merge state of one pull request.
- The memory of the drafts lives in the process: after a restart the next Ready is followed by a whole build, as before.
- A review or a check whose delivery has not arrived is seen when it arrives, as for any fresh facts.
- A delivered GitHub review makes the kept facts old at once, so the pull request is built right then.
  When the reader's read then changes the row as well, it is built a second time; before, only that second build ran.
- The decisions run one after the other on the loop of the builds, as every statement of a build does.
  They ask GitHub nothing, and two at once would only take the audit lock from each other.
  The coordinator's step after them runs in its own job, so its wait for the global audit lock holds no build.
- The passes of `coordinator.sweep` and `coordinator.step` record their time, their tasks and their pull requests (`coordinator.passes`), so a trial of the mode can read whether a pass stays below a minute.
- Repaired on 2027-01-02 (point 8): when the reader's queued read after a Ready found the merge state not computed yet, it set `mergeable_pending_since`, which moved `changed_at`, so the kept facts were old again and cost one whole build.
- Known case: the facts of a draft still grow old by such a read before its Ready, which costs one build there.
- The database does not change, and no request of the API runs any of this.

## Alternatives

- Drop the note of the Ready and the remembered draft when a review arrives: rejected, because this memory changes only after the delivery's commit, so a Ready could still keep the facts in between.
- Leave `draft` out of the trigger that moves `changed_at`: rejected, because the coordinator and other readers of the row need that time, and the merge state must be read after a Ready anyway.
- Renew the facts as an unchanged build (ADR-2939, "Requests of a build", point 7): rejected, because the mirror proves itself complete only about 65 seconds after a change.
- Wake the coordinator's whole sweep for each check: rejected, because it decides up to 500 tasks for one changed pull request.
- Take the step inside the build (the first form of point 5): replaced, because one push to the base decided every pull request of a task once per pull request, inside the few workers that build the facts.
- Leave `mergeable_pending_since` out of the trigger that moves `changed_at`: rejected, because a merge state that stays unknown must still age the facts of a head that is not known to be mergeable, and the trigger cannot tell the two apart by the column alone.
- Take null for "mergeable": rejected, because a merge would then be ordered on a fact nobody read.
