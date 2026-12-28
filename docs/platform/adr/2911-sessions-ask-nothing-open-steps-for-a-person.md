# ADR-2911: Sessions ask nothing and hand nothing to a person

Status: Proposed (2026-12-26).
Amended on 2026-12-27 by pull request #3282: the open step a session recorded for a person is gone, so decisions 3 to 9 are written anew; section "Amendment of 2026-12-27 (#3282)" says what changed and why.
It succeeds [ADR-2194](2194-sessions-work-their-task-through-to-the-end.md) in its decision 3 and its section "Question gate": no reason lets a session ask any more.
The principle, the goals and the section "Early stop" of ADR-2194 stay, and so does its switch `work_through`.
It amends [ADR-076](076-situation-view-and-attention-categories.md) section 3 (no operation of a session asks a question) and [ADR-351](351-agreements-with-people-on-the-platform.md) sections 1 and 5 (no session requests anything of a person; people assign tasks to each other as before).
Amended on 2026-12-27 by [ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md): the job `ask` of decision 9 comes again until the pull request has a new head, and the same cause a second time asks for another way.
Amended on 2026-12-28 by [ADR-3861](3861-start-page-overview-only.md) (decision 7): the start page counts the open steps in a tile and lists none; the tile leads to the full list.

- [KONZEPT](../KONZEPT.md): [E-98](../KONZEPT.md#e-98), [E-76](../KONZEPT.md#e-76), [E-61](../KONZEPT.md#e-61)
- Deviates from DESIGN.md: no
- Summary: A session never interrupts its work with a question.
  It carries out its own recommendation and records the decision with its reason.
  It hands nothing to a person and waits for none: the platform refuses each way technically and sends a session that tries it in its last answer back to work.
  What a protection makes technically impossible for it, the session reports in one plain sentence after everything else is done; nothing waits for that sentence.
  Each person sees the tasks assigned to them, of all organizations, in one list.
  There is no feature switch.

(Numbered after its pull request, `adr/README.md`.)

## Context

- ADR-2194 let a session ask for four reasons and checked only that one was named.
  Sessions kept asking about choices they could decide: which of three repairs to take although one was recommended, whether to switch a mode off, whether a comparison may be left out.
- A question was bound to its session: the next input of a person ended it, and it stood in the task of one organization.
  Several stood unseen for an hour.
- `person.request` already captures a task for a person, notifies them at once and keeps the answer on the platform, but it refused the task's own user, the person most steps are for.

## Decision

1. **Asking is forbidden for every session.**
   `human.question` and `human.approval` are refused, whatever reason they name and whatever the state of `work_through`.
   The hub refuses a main session's `rejected` with `question_needs_reason` and a subagent's `denied` with `rights_denied` as before.
   The runner's pre-check refuses them with the same code, registers them `rejected` and says what to do instead.
   The guest denies the tool `AskUserQuestion` of every main session.
   The deny reason `question_needs_reason` and the error code keep their names, so an older runner, guest and client read them.
2. **A session decides.**
   It carries out its recommendation by the principle of ADR-2194 decision 1 and records the decision and its reason.
3. **No session hands anything to a person.**
   `person.request` of a session is refused exactly like a question, whatever reason it names; a person still assigns tasks to people as before (`POST /v1/tasks`, `task capture --assignee`).
   A session writes no line `Open for a person: ...`, offers no choice and parks no work on a person in its last answer.
   An unclear method, two orders that contradict each other and a missing preference are no exception: the session decides by decision 2 and the newest order.
4. **The protections stay, and no session goes around one.**
   - the merge grants and the release route into `main` (ADR-1905);
   - the refusal `workspace_dirty` of `github.merge_base` ([ADR-084](084-fix-conflicts-by-merge-commit.md)): `discard: true` only after the session compared the whole directory with the branch and pushed to a branch of its own whatever it did not write or still needs;
   - the owner's own confirmation of `mail.send`, `telegram.send` and `host.*`;
   - the passkey of a production deploy ([ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md)).
5. **What a protection makes impossible is reported, not handed over.**
   The session finishes everything else and says in its last answer, in one plain sentence, what it did not do and why: `I did not <what>, because <why>.`
   That sentence is a report: it asks nothing, names no step for anybody, and nothing waits for it.
   The task ends as every other finished task does.
6. **The platform refuses each way.**
   - `human.question`, `human.approval` and `person.request`: the hub's check H4a (`rejected`, `question_needs_reason`) for every runner, the runner's pre-check before it; the message says to do the work.
   - `AskUserQuestion`: the guest denies it with the same words.
   - The last answer: the hub's early-stop rule (since version 5) reads the line `Open for a person: ...`, an offered choice and work parked on a person as open work, and the hub continues the session.
     The rule no longer takes such a line out unread; it takes out only `Other work worth doing: ...`, and that one only while it parks nothing on a person.
   - Waiting: a question or an open step, also one recorded before, is no legitimate reason for a standstill (`agent_hub.earlystop`, `agent_hub.movedtarget`) and holds no booking of a finished task (`agent_hub.tasks.completion`).
7. **The list stays, and nothing new of a session enters it.**
   `GET /v1/me/open-steps` lists the tasks that wait for the caller by name in every organization and workgroup they read, by urgency and within it the longest waiting first; the start page calls it "Tasks assigned to you", and `agent-platform status --steps` prints it.
   It holds what people assign to each other and the steps sessions recorded before this amendment.
   Those old steps are kept, stay in the list until a person closes them and hold nothing back; closing one still wakes its session.
   One exception: a question asked before this decision and still open holds back a second order to fix the same head of a pull request ([ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md), decision 4), until the head changes or the question is answered.
   No stored data is removed.
   While an agent works on a task of the list and waits for credit, a computer or a choice about model quota, the record names it beside the person (`need`), and the task owner, the operators and the admins are told as for every other task, once per occasion.
   The age of a task of the list is the time it was captured, also after its record was derived again and after it was closed and opened again.
8. **A security finding is work or a report.**
   A session repairs a finding within its task and names any other in its last answer first, with its severity; it opens no step for it.
9. **The coordinator.**
   Every decision above holds for the coordinator and for the session it gives its jobs.
   Its job `ask` asks nobody: the session repairs the cause itself.
   When the same cause comes a second time, it takes another way (ADR-3364); when a protection makes the repair impossible, it finishes everything else and reports the cause in one plain sentence.
   A run that still works is no missing head: the coordinator does not stop with `no_push` while an operation or a subagent the hub counts to the pull request or a check run of the head goes on; while the hub leads, a writing subagent counts from its first push.
   After the end of an operation or a check run the session has `DELIVERY_BOUND` to push the result; the whole wait ends `CHECKS_WAIT` after the fix job.
   Amended by [ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md): while the hub leads, a conflict, fix or `ask` job without a new head is ordered again instead, without an end.
10. **A conversation stays a conversation.**
    A session a person started only to talk answers in the chat, also with a question back, because it interrupts no work.
    The same holds for the chat of an orchestrator with its user, which starts and steers other sessions and has no operation that asks.

## Amendment of 2026-12-27 (#3282)

The first version let a session record what only a person can do as an open step, with `person.request` or as a line `Open for a person: ...` of its last answer.
Both became the new question: a session ended its work with "choose A, B or C" in such a line, and nothing read it, because the early-stop rule took the line out before it read the text.
The step's reason `order_conflict` allowed a standstill beside a recommendation, and a recorded step counted as a legitimate wait for the session and for the booking of its task.

What can be checked and what not:

- The refusals of the operations and of the tool are complete: they read the type alone.
- The last answer is read by phrases, in English and German, in its last four sentences (`closing_sentences`), without a model; another wording, or a choice offered earlier in a long answer, is not seen.
- The hub continues a session at most twice per instruction of a person and not after a continuation that started no operation, as before.
- Whether a report sentence is true cannot be checked; a session that says a protection stopped it although none did is seen only by who reads it.

The hub reads the operation type before any statement of its own, and the text rule runs in the guest at the end of a turn, so no request gains a statement.

## Compatibility

- The operation types stay in the contract, so an older runner registers them and reads the refusal, and the reasons stay in the hub's rule for older runners and guests.
- Questions and steps from before stay stored and visible, and can be answered or closed.
- A guest of before this decision whose start held no question rule tells its session that `AskUserQuestion` was passed on; the operation is then refused, and the session's next prompt goes on without an answer.
- A session with an older harness still reads the old rules until its next start; the hub refuses its operations all the same, and its runner takes the new early-stop rule for the sessions it starts from then on.
- The minimum runner version does not rise.

## The limit of 100 ms

The list is one statement, so the rights and the rows of a page come from the same state of the database.
It takes the records that wait for the caller from the partial index `task_attention_step`, sorts them by the urgency of their tasks and reads only the page of at most 100 in full; its cursor names the last row.
The work of a page grows with the open steps of one person, not with the records of the platform; `test_steps.py` measures every page of 2,000 steps beside 200,000 other records.
Its row stands in `docs/platform/measurements/response-times.csv`.
No other route gains a statement.
The coordinator's sweep, which is no request, reads the check runs of a head by the unique key of `hub.core_check` (`store.checking`, measured in `test_coordinator_timing.py`).

## Alternatives

- **A new operation type and table for steps.**
  They would repeat a task's person, text, urgency, whiteboard, notification and end, and an older client would show none of them.
- **Keep `human.question` for the listed reasons.**
  The list was checked by name only, and a question ends with the next input of a person, so a step could be lost.
- **Keep the open step and refuse only one that offers a choice** (the first draft of #3282).
  Every step still parks work, its text is sealed so the hub cannot read it, and a session would word the choice as one act.

## Consequences

- A main session never waits for a person: it ends its turn with its work done, and its task is booked as done although something was impossible for it.
- Who wants the impossible part done reads it in the answer and gives a new order or does it.
- The refusals of the hub hold for every session at once; the rules and the early-stop rule reach a session with its next start.
