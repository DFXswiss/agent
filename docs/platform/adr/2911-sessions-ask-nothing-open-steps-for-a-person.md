# ADR-2911: Sessions ask nothing; what only a person can do is an open step

Status: Proposed (2026-12-26).
It succeeds [ADR-2194](2194-sessions-work-their-task-through-to-the-end.md) in its decision 3 and its section "Question gate": no reason lets a session ask any more.
The principle, the goals and the section "Early stop" of ADR-2194 stay, and so does its switch `work_through`.
It amends [ADR-076](076-situation-view-and-attention-categories.md) section 3 (no operation of a session asks a question) and [ADR-351](351-agreements-with-people-on-the-platform.md) sections 1 and 5 (a request may name the task's own user and waits until its task is closed).
Amended on 2026-12-27 by [ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md): the job `ask` of decision 9 comes again until the pull request has a new head, and an open step is only for a right a person alone has.

- [KONZEPT](../KONZEPT.md): [E-98](../KONZEPT.md#e-98), [E-76](../KONZEPT.md#e-76), [E-61](../KONZEPT.md#e-61)
- Deviates from DESIGN.md: no
- Summary: A session never interrupts its work with a question.
  It carries out its own recommendation and records the decision with its reason.
  What only a person can do is an open step: a task captured for that person with `person.request`, with what to do, why only a person can do it, and the link or command.
  A person sees all open steps of all organizations in one list, the most urgent and longest waiting first, until each is closed.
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
3. **What only a person can do is an open step.**
   It is a `person.request` to the person who can do it, who may be the task's own user.
   Its text names what to do, why only a person can do it, and the exact link or command.
   The session finishes everything that does not depend on the step first, and hands over its steps together.
   The reason is one of a closed list: `sign_in`, `missing_access`, `reserved_approval` (also spending money and an irreversible or destructive act), `order_conflict` and `security`.
   A named reason can be untrue, and no check reads that: before a step with `reserved_approval` the session reads the rule and names in the text the sentence that reserves the step for a person.
   Without such a sentence the step is not reserved, and the session does it itself.
4. **No session does the step itself or treats it as allowed.**
   A closed step is no approval, because every member who may write the workgroup can close it.
   An action the session carries out itself after an approval needs the written approval of exactly this action by the step's person on its whiteboard; a refusal stands there as well.
   The author must be the person: an entry an agent wrote, also the person's own agent, approves nothing.
   Only an entry that was never edited approves (`updated_at` equals `created_at`): every writer of the workgroup may edit an entry, and an edited one still names its first author.
   The technical protections stay as they are and do not depend on an answer in a chat:
   - the merge grants and the release route into `main` (ADR-1905);
   - the refusal `workspace_dirty` of `github.merge_base` ([ADR-084](084-fix-conflicts-by-merge-commit.md));
   - the owner's own confirmation of `mail.send`, `telegram.send` and `host.*`;
   - the passkey of a production deploy ([ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md)).
5. **A step waits until it is closed.**
   The captured task keeps the attention record `needs_decision/assigned` until it is closed, also when its status changes or its asking session works on.
   The same holds while an agent works on the step's own task, waits or fails there, and that agent's end is still notified (`task.idle`, `task.failed`).
   When that agent waits for credit, a computer or a choice about model quota, the record names it beside the person (`need`), and the task owner, the operators and the admins are told as for every other task, once per occasion.
   The notice of a step and the one of its waiting agent stand apart: an unread one never holds back the other.
   The age of a step is the time it was captured, also after its record was derived again and after the step was closed and opened again.
   So nothing is lost when a session goes on, ends or moves.
6. **One list.**
   `GET /v1/me/open-steps` lists the tasks that wait for the caller by name in every organization and workgroup they read, by urgency and within it the longest waiting first.
   It reads the attention records that exist; there is no second store and no second notification.
   - The start page shows the first eight above the other cards; every step stands on the existing sub-page of the situations (`/o/:org/situation?show=steps`).
   - The agent tool prints them with `agent-platform status --steps`.
   - A step also counts in "Waiting for you" of its organization, as every task that waits for a person does; that card is a part of the reader's tasks, this list is what only they can do.
7. **A security message is seen at once.**
   A session reports a finding of high or critical severity as a step with the reason `security` and the urgency `high` or `urgent`.
   It stands at the top of the list, and `task.attention` reaches the person at once, also as a push notification.
8. **Closing a step continues the session.**
   A session that rests is woken when its step is closed; an entry on the whiteboard alone wakes nobody and is listed with the session's next turn.
9. **The coordinator.**
   Decision 1 holds for the coordinator and for the session it gives its jobs.
   Its job `ask` no longer asks: the session repairs the cause itself.
   A run that still works is no missing head: the coordinator does not stop with `no_push` while an operation or a subagent the hub counts to the pull request or a check run of the head goes on; while the hub leads, a writing subagent counts from its first push.
   After the end of an operation or a check run the session has `DELIVERY_BOUND` to push the result; the whole wait ends `CHECKS_WAIT` after the fix job.
   When the same cause comes a second time, or only a person can remove it, the session records it as an open step.
10. **A conversation stays a conversation.**
    A session a person started only to talk answers in the chat, also with a question back, because it interrupts no work.
    The same holds for the chat of an orchestrator with its user, which starts and steers other sessions and has no operation that asks.

## Compatibility

- The two operation types stay in the contract, so an older runner registers them and reads the refusal.
- Questions asked before this change stay open, visible and answerable.
- A guest of before this change whose start held no question rule tells its session that `AskUserQuestion` was passed on; the operation is then refused, and the session's next prompt goes on without an answer.
- An older hub refuses a step for the task's own user with `params_invalid`; the session then names it in its last answer.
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
- **Name the steps only in the last answer.**
  Nobody reads the last answers of all tasks in one place, and the next turn covers them.

## Consequences

- A main session no longer waits for an answer: it ends its turn with its work done and its steps recorded.
- An open step keeps the asking task from being booked as done until it is closed, as every `person.request` did.
- The rule reaches a session with its harness version; the refusals of the hub hold for every session at once.
- The check sees that a session records a step, never whether only a person could do it; the reason stands in the step, and the person closes a wrong one.
