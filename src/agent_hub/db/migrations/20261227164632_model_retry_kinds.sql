-- 20261227164632_model_retry_kinds: The kinds of model credential an open mark's writes stored and when, so a login of one agent program never continues a task of the other (ADR-2431)
-- requires: 20261224160512_model_retry_due
--
-- A write of a model credential continues the owner's tasks that failed because they had no access of the written kind
-- (`agent_hub.sessions.model_retry`, ADR-079 section 4) and marks what it leaves (`hub.model_retry_due`). The mark named
-- the time of the newest write only, which is enough while every kind serves every task. The credentials of the first
-- and the second agent program serve different tasks (`agent_hub.sessions.model_kinds`), so the mark names them.
--
-- - `hub.model_retry_due.kinds` (jsonb, an object): each credential kind written since the mark opened, with the time of
--   its newest write; a task is continued only by a kind that serves it, written after its newest main session was
--   created. A write while the mark is open adds its kind; closing the mark empties the object.
--   The newest write's kind carries the mark's `written_at`. A hub from before this column moves `written_at` alone and
--   marks the first program's kinds only, so a `written_at` that is the time of no kind stands for those kinds then.
--
-- Additive: a constant default changes no stored row and rewrites no table, and the previous hub code neither reads nor
-- names the column.

ALTER TABLE hub.model_retry_due ADD COLUMN kinds jsonb NOT NULL DEFAULT '{}'
  CONSTRAINT model_retry_due_kinds_check CHECK (jsonb_typeof(kinds) = 'object');
