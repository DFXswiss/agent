# ADR-113: Agreements with people run on the platform – a task captured for a person, answered on its whiteboard

Status: Accepted (2026-12-01)

- Deviates from DESIGN.md: no
- Summary: An agent reaches another person only through agent.dfx.swiss: it captures a task for that person
  (`task capture --assignee`, ADR-107). Such a task waits for the person (`needs_decision/assigned`, ref the person):
  the person is notified at once (`task.attention`) and finds it under "Waiting for me" and "Waiting for a question".
  Answers and follow-up questions are entries on the task's whiteboard; each one notifies the other side
  (`task.reply`), so does the close of the task. `task replies [--wait]` is the way back to the asking agent. GitHub
  carries only what belongs into a pull request.

Builds on [ADR-107](107-captured-tasks.md) (captured tasks, `assignee_id`),
[ADR-076](076-situation-view-and-attention-categories.md) (the attention record and `task.attention`),
[ADR-020](020-notifications-in-app-and-session-pings.md) (content-free notifications) and the task-level
whiteboard (KONZEPT section 12). Takes the orchestrator mode into account (an orchestrator only captures tasks and
manages other sessions): an agreement with a person is one more kind of task it captures.

## Context
- The owner's rule of 2026-12-01: communication with people happens in agent.dfx.swiss, not on GitHub. Occasion: an
  orchestrator had told a colleague something only through comments on a pull request.
- What existed and is reused: capturing a task for a member (`POST /v1/tasks` with only `task.meta` and
  `assignee_id`; web "Capture task", `agent-platform task capture --assignee`), task-level whiteboards (web tab
  "Whiteboard", `agent-platform whiteboard add|list --org --task`), the notification list with its live frame and the
  bell, the attention record with "Waiting for me" and the overview "Waiting for a question".
- What was missing: an assignment changed only a column - the person was not told and the task counted under "No
  agent" for everybody; a whiteboard entry notified either nobody or (with `notify`) every reader of the workgroup;
  an asking agent had no way to wait for the answer.

## Decision
1. **The request.** A task in status `todo` without a main session whose `assignee_id` is set and is not its owner
   gets the attention record `needs_decision/assigned` with `ref_kind` `user` and `ref_id` the assignee (rule 6 of the
   derivation). It is open and "Waiting for a question" in the overview. "Waiting for me" (`mine` of the attention
   lists and `needs_decision_mine` of the summary) counts such a record for the assignee and no longer for the owner.
   A changed status or person derives the record again; a new person is a new occasion.
2. **The notification there.** `task.attention` of an `assigned` occasion goes to the assignee (while it reads the
   workgroup) instead of the owner. The web names it "Task Y was assigned to you and waits for your answer" and opens
   the task.
3. **The conversation.** Answers and follow-up questions are entries on the task's whiteboard. A new task-level entry
   of a task assigned to another person than its owner writes `task.reply` (`ref` the entry) to owner and assignee
   except its author (the user of an agent author), each while it reads the workgroup, in the storing transaction;
   an entry sent with `notify` already reaches every reader as `whiteboard.entry` and writes no `task.reply`. The
   close of such a task (status `completed` or `POST /v1/tasks/{task}/close`) writes `task.reply` with `ref`
   `completed` to the parties except who closed it. The web opens the task's whiteboard, or the task.
4. **The way back to an agent.** `agent-platform task replies --task <id> [--after <next_after>] [--wait <s>]` reads
   the task's status and its whiteboard entries after a known one (`mine` marks the agent's own), `answered` once
   someone else wrote or the task is completed, and waits for that up to 3600 s. The agent's user also gets the
   `task.reply` notifications (`agent-platform notifications list`).
5. **GitHub** carries only what belongs into a pull request: review findings and decisions about its content.
   Agreements with people never go there. The guides name this rule (the session rules and the agent guide are
   maintained outside this change).
6. **Rollout.** Migration `0050_person_requests` widens `task_attention.ref_kind` by `user` and the notification kinds
   by `task.reply`, and removes the records of the waiting tasks captured before, so that `attention.backfill`
   derives them again without notifying anybody. The contracts add the reason `assigned`, the ref kind `user`, the
   notification kind `task.reply` and its `ref` `completed`.

## Consequences
- The person sees the request at once (bell, toast, "Waiting for me", the overview) and answers where the request is.
- A ticket captured for a colleague now counts as "Waiting for a question" instead of "No agent".
- A read-only member can be assigned but cannot write on the whiteboard; such a member answers by completing the
  task or through a person with write access.
- Not part of this change: a session of a task (the platform's operation set) cannot capture a task for another
  person - devices may author `task.meta` only for `task.set_title` (04-crypto.md section 4.3). Such a session asks
  its own user (`human.question`); an orchestrator, a hosted orchestrator and the agent tool capture the task.
- A hosted orchestrator learns of an answer by `task replies` or its notifications; it is not woken by a ping.

## Specification and evidence
- Hub: `agent_hub/attention/derive.py` (rule 6), `attention/store.py`, `attention/read.py` (`mine`),
  `notifications/rules.py` (`attention_rule`, `notify_reply`, `closed_rule`), `notifications/signals.py`,
  `whiteboards/event_hooks.py`, `tasks/fields.py`, migration `0050_person_requests.sql`.
- Contracts: `enums/attention.json`, `api/objects.json` (`attention_row.ref_kind`, `notification_row.kind` and `ref`),
  fixtures.
- Web: `core/store/slices/attention.ts` (`waitsFor`), `core/attention/view.ts`, `core/notifications/text.ts`, texts.
- Agent tool: `agent_platform/tickets.py` (`task_replies`), `cli.py` (`task replies`).
- Tests: `tests/platform/hub/notifications/test_person_requests.py` (there and back, reassignment, start, who hears
  of a reply), `tests/platform/hub/tasks/test_captured.py`, `tests/platform/tool/realhub/test_tickets_realhub.py`
  (`test_an_agent_reaches_a_person_and_gets_the_answer`), `tests/platform/tool/test_tickets.py`, web unit tests.
