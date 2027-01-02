-- 20270102123400_subagent_kept_result: the result text of an instruction and the guest stop a device still owes
-- requires: 0075_subagent_result_message
--
-- `runner.subagent_instruction.final_text` (ADR-088 amendment PR-5819, 05-runner.md section 13): the result text of
-- an instruction, kept when the end of its turn was handled (`subagents.turns.Turns._turn_ended`; for a child on
-- another device `subagents.remote.Remote.tick`). Until now `get_subagent_result` read the text from the drafts of the
-- outbox, which the retention prunes an hour after the hub acknowledged them, and from the kept events of a child on
-- another device, which are dropped an hour after its end; from then on the answer was empty. The text is sealed with
-- the key of the child's task (`taskseal.wrap_text`, ADR-776 section 2a), cut to the 64 KiB of the answer before it is
-- sealed: the wipe of a closed task deletes the row and destroys the key, so no copy of the store opens it afterwards.
-- NULL: an instruction whose turn has not ended, one that ended without a message, or one from before this migration;
-- the answer is then read as before.
--
-- `runner.session.guest_stop_owed`: the session ended here while its workgroup VM did not run (`sessions.stop`), so
-- its guest was never told and still holds it with its user, its directories and its transcript. The reconcile of the
-- subagents stops it in the guest once that VM runs again and clears the mark (`subagents.controller`). Only a child
-- session is marked.
ALTER TABLE runner.subagent_instruction ADD COLUMN final_text text;
ALTER TABLE runner.session ADD COLUMN guest_stop_owed boolean NOT NULL DEFAULT false;
