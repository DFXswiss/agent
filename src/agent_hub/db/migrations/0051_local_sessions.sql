-- 0051_local_sessions: local sessions on their starter's own Mac (E-46, ADR-308; 02-data-model.md section 2.4).
--
-- `session.local_session` marks a main session that runs Claude Code in a tmux session on its starter's own Mac instead of a
-- VM: the device state lists it in `local_sessions` (never in `sessions`), its starter may type into it
-- (`session.input`), and it takes no VM, capacity or failover. The default keeps every existing session and lets the
-- previous hub code insert sessions on this schema.

ALTER TABLE hub.session ADD COLUMN local_session boolean NOT NULL DEFAULT false;
