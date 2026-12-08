# Runner logic inventory: additions of the sample check

A second reading of 55 modules the inventory marked `none`: 45 drawn at random (seed 20261208) and 10 chosen because
they looked most likely to hide a decision. Each was read completely. The items below are decisions no existing item
covers; decisions the inventory names in its notes as kept on purpose (for example `sync/resync.py`,
`metrics/loopwatch.py`, `store/tasks.py`, the wait limits of `mcp_tools/_forward`) are not repeated here.

## Modules

- `src/agent_runner/subagents/results.py` | AS-01
- `src/agent_runner/sessions/stop.py` | AS-02
- `src/agent_runner/session_api/journal.py` | AS-03

## Items

### AS-01  Which message of a subagent counts as the result of an instruction
- where: `src/agent_runner/subagents/results.py` `final` (102), `_outputs` (76), `_same_message` (55), `drafts` (44)
- names: `agent_runner.subagents.results:final`, `agent_runner.subagents.results:final_text`, `agent_runner.subagents.results:_outputs`, `agent_runner.subagents.results:_same_message`, `agent_runner.subagents.results:newest`, `agent_runner.subagents.results:MARGIN`, `agent_runner.subagents.rules:cut_text`
- kind: choose, fallback, threshold
- decides: that the result of an instruction is the newest message of a transcript turn at or above its `turn_floor` and below its `turn_ceiling`, else the child's newest message when the next prompt was accepted, else the newest message at all, joined from the records of that message and cut to 64 KiB; drafts older than the child's creation minus one minute are not read.
- inputs: the child's event drafts in the device's own outbox (kind, `message_id`, `turn`, text), the instruction's kept `turn_floor`, `turn_ceiling`, `ceiling_message` and `message`, the child's creation time.
- hub knows today: nothing (the text is read from sealed drafts and handed to the parent as the answer of `get_subagent_result` and of the subagent operations; the hub stores the sealed events but applies no such rule).
- two devices differ: a device of another release hands the parent another message as the result of the same instruction (the rule changed on 2026-12-04 for text a person types into the child's pane), or an empty text where another device finds one.
- verdict: moves
- why: which message is "the result" is a rule on content, not a property of the device; it belongs to the one party that answers the session reads with plaintext, so every device gives the same result. Unsure about the place: only a party that can open the events can apply it. The note in the sessions group names only that the text comes from the local outbox, not the selection rule.
- adr538: P7
- risk: medium

### AS-02  A session is reported `stopped` without the guest's confirmation when its VM does not run or the guest does not know it
- where: `src/agent_runner/sessions/stop.py` `_control_stop` (23), `stop_session` (65), `_stopped` (53)
- names: `agent_runner.sessions.stop:_control_stop`, `agent_runner.sessions.stop:stop_session`, `agent_runner.sessions.stop:stop_guest`, `agent_runner.sessions.stop:_stopped`
- kind: fallback, local-state
- decides: that a session whose VM row is not `running`, or whose guest answers `not_found`, becomes `stopped` at once; that a guest which refuses or cannot be reached leaves it `stopping` until a later round tries again, with no limit of rounds.
- inputs: the device's own `runner.vm` row of the session's VM, the guest's answer to the control action `stop`, the moves' memory for the end fields.
- hub knows today: the outcome (the transitions `stopping` and `stopped`); not whether the guest confirmed the stop or the device concluded it from its VM row, and not why a session stays `stopping`.
- two devices differ: no different end state; a device with a stale VM row reports `stopped` for a session whose agent may still run, and a session on a device whose guest never answers stays `stopping` without a time limit.
- verdict: stays
- why: the stop itself is the hub's order and only the device sees its VM; the conclusion "no running VM, so stopped" is the same kind of inference as SE-16 and should travel as a fact (`confirmed by guest` or `VM absent`) in the transition, and the unbounded `stopping` should get the hub's time limit. Unsure whether that part should be an own item of SE-16's work package.
- adr538: none
- risk: low

### AS-03  Which refused tool calls of a session become an audit row
- where: `src/agent_runner/session_api/journal.py` `parse_refused` (79), `platform_refused` (120), `_audit` (97)
- names: `agent_runner.session_api.journal:platform_refused`, `agent_runner.session_api.journal:parse_refused`, `agent_runner.session_api.journal:PROTOCOL_CODES`, `agent_runner.session_api.journal:OWN_SESSION`, `agent_runner.session_api.journal:TOOLS`, `agent_runner.session_api.journal:GUEST_READS`
- kind: policy-check
- decides: that a refused call of a read tool is audited as `read.session.<tool>` with result `rejected` and count 0, while every other refusal (a refused `request_operation`, a protocol error, an unknown tool or method, a body over the limit) gets only a line in the device log and no audit row and no event.
- inputs: the guest's `platform.refused` record (`code`, `tool`, `method`), the closed lists in this module.
- hub knows today: the outcome for read tools (the audit rows); nothing about the refusals the device only logs.
- two devices differ: no different result for the session; an audit of the same refusals differs when the lists differ between releases, and the refusals without a row are visible on one device's log only.
- verdict: moves
- why: what is recorded in the audit is the organization's rule; the device should pass every refusal on as a fact and the hub should decide which of them is an audit row. The guest's own rule that only the first refused read of a rate-limited stretch is journaled is a separate, existing item of the guest group.
- adr538: P7
- risk: low
