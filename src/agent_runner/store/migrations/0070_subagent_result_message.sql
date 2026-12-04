-- A person's terminal on every session, subagents included (KONZEPT E-56, change of 2026-12-04; ADR-544 section
-- "Change of 2026-12-04" items 2 and 3; 05-runner.md sections 11.3b and 13).
--
-- `runner.subagent_instruction.turn_floor`, `turn_ceiling` and `result_message`: a person may now type into a
-- subagent's pane. The result of an instruction was the child's newest assistant message at the time the parent read
-- it, so the answer to a turn typed after the instruction's turn ended became that instruction's result. Every
-- `session.output` names the transcript turn it belongs to (`turn`, `agent_guest.transcript`: the number of user
-- entries with text so far - every accepted prompt, and also an entry such as the summary of a compaction inside a
-- turn), and every accepted prompt - an instruction, a typed one, a continuation - starts a later turn.
-- `runner.session.prompt_turn` (a subagent's): the turn of its last accepted prompt, one above the higher of the turn
-- of its newest message and the `prompt_turn` before (`subagents.session_state`): the guest may write a turn's last
-- message only after the next prompt was accepted, so the messages alone could count one turn short. `turn_floor`:
-- that turn, kept on the instruction it belongs to; `turn_ceiling`: the turn counted for the next prompt the child
-- accepted after it, NULL while none followed. The instruction's messages are those of a turn at or above its floor
-- and below its ceiling, its result the newest of them, whatever order the guest writes them in and however often the
-- turn number rose inside its turn (`subagents.results.final`). `result_message`: the `message_id` of the result,
-- kept once its end was handled (`subagents.turns.Turns._turn_ended`). Only numbers and IDs are kept, never text: the
-- text stays in the sealed outbox drafts. NULL: an instruction or session from before these columns, or
-- (`result_message`) one whose end was not handled yet; without a floor, or without a message at or above it and no
-- ceiling, the result is the child's newest message, as before.
--
-- `runner.session.resume_reason`: why the session's last resume began (`prompts.resume.Resumer.resume`, the reason of
-- its `resuming` transition), NULL for a resume for a prompt or an instruction. `terminal_wake`: woken for a person's
-- terminal without a prompt; once its guest reports the resumed agent ready (`prompt_delivering`, which is no
-- transition from `resuming`) the journal makes it `idle` (`sessions.journal`), also when that person's window has
-- closed meanwhile. Before, such a session stayed `resuming` until the hub's watchdog ended it.
ALTER TABLE runner.subagent_instruction ADD COLUMN turn_floor integer, ADD COLUMN turn_ceiling integer,
    ADD COLUMN result_message text;
ALTER TABLE runner.session ADD COLUMN resume_reason text, ADD COLUMN prompt_turn integer;
