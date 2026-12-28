# OPEN-STEPS – a session asks no question; what only a person can do is an open step

ADR-027 section 3.
Additive, except that two operation types and one deny reason are no longer carried out.
Decision: [ADR-2911](../../docs/platform/adr/2911-sessions-ask-nothing-open-steps-for-a-person.md), the successor of ADR-2194; it has no feature switch.
Changed by `contracts/changes/NO-HANDOVER.md` (#3282): `person.request` of a session is refused as well; the list and its route stay.

## Operations
- `human.question` and `human.approval` stay in the contract and are refused: the hub answers a main session's `rejected` with `question_needs_reason` (check H4a), a subagent's `denied` with `rights_denied` as before (check H4).
  The runner's pre-check refuses them with the same code, registered `rejected`, and a message that says what to do instead (`agent_guest.questions.REFUSED`).
- `person.request` is the open step of a person: `person` may now also be the task's own user.
  No field is new.
- The reason `security` joins the hub's list (`question_rule`), beside `sign_in`, `missing_access`, `reserved_approval` and `order_conflict`; the names are the hub's list, so this is no contract change.
- The captured task waits for its person (`needs_decision/assigned`) until it is closed, also when its status changes or an agent worked on it.

## Hub: `GET /v1/me/open-steps`
- `api/me-open-steps.request.json` (`before`, `limit` up to 100), `api/me-open-steps.response.json` (`{items: [{task, attention}], next_before, total}`): the tasks that wait for the caller across all their organizations, in the workgroups they read, by urgency and within it the longest waiting first; `total` is their number whatever the page.
- An agent that works on a step and waits for credit, a computer or a choice about model quota is told by the notices `task.attention`, `operator.request` and `device.needed` as on every other task; the `attention_row` stays `needs_decision/assigned` and gains no field.
- Audit `read.me.open_steps`; index `task_attention_step` (migration `20261226140000_open_steps`).

## Guest: change `OPEN-STEPS`
- `mcp/hook-deny-reasons.json` and `mcp/objects.json#/$defs/deny_reason`: `AskUserQuestion` of every main session is denied by rule 2 with the rewritten sentence `question_needs_reason`, whatever the session's start held.
  The reason `question_passed` (rule 1a) is gone, and the guest requests no `human.question` any more.

## Compatibility
- A new hub with an older runner: its sessions still name `human.question` in some texts, and the hub refuses the operation with a code the runner knows.
- A new hub with an older guest whose start held no question rule: the guest tells the session that its question was passed on, and the operation is refused; the session's next prompt goes on without it.
- A new runner with an older hub: the runner refuses the questions itself; an older hub refuses a `person.request` for the task's own user with `params_invalid`, which the session names in its last answer.
- An older web client or agent tool shows the captured tasks where it shows every task assigned to a person, and the questions asked before this change stay visible and can be answered.
- The runner change rides on `runner_raises/ADR-2911.json` (kind `rule`); `MINIMUM` does not rise.
