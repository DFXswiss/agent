-- A person's terminal on every session, subagents included (KONZEPT E-56, change of 2026-12-04; ADR-544 section
-- "Change of 2026-12-04" items 2 and 3; 05-runner.md sections 11.3b and 13).
--
-- `runner.subagent_instruction.result_message`: a person may now type into a subagent's pane. The result of an
-- instruction was the child's newest assistant message at the time the parent read it, so the answer to a turn typed
-- after the instruction's turn ended became that instruction's result. When the journal reports the end of the turn
-- (`idle`, `subagents.session_state`), the `message_id` of the message it ended with is kept here, and the result is
-- read from that message (`subagents.results.final`). Only the ID is kept, never text: the text stays in the sealed
-- outbox drafts. NULL: a turn that has not ended, or a row from before this column - its result is the child's newest
-- message, as before.
--
-- `runner.session.resume_reason`: why the session's last resume began (`prompts.resume.Resumer.resume`, the reason of
-- its `resuming` transition), NULL for a resume for a prompt or an instruction. `terminal_wake`: woken for a person's
-- terminal without a prompt; once its guest reports the resumed agent ready (`prompt_delivering`, which is no
-- transition from `resuming`) the journal makes it `idle` (`sessions.journal`), also when that person's window has
-- closed meanwhile. Before, such a session stayed `resuming` until the hub's watchdog ended it.
ALTER TABLE runner.subagent_instruction ADD COLUMN result_message text;
ALTER TABLE runner.session ADD COLUMN resume_reason text;
