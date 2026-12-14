-- 20261214110512_checkpoint_conversation: Keep the conversation ID of a cached checkpoint for its commit (ADR-111 addendum 2026-12-14).
-- requires: 20261212201800_checkpoint_references
--
-- `context_object.conversation_id`: the `claude_session_id` of the checkpoint's `context.json` (the conversation it
-- carries), stored when the checkpoint is sealed (`agent_runner.contexts.checkpoint`) and sent with its commit to a hub
-- of `contexts.api` 3: the hub archives no chunks of a checkpoint that a newer complete one of the same session and
-- conversation supersedes. NULL: a log, a fetched object, or a checkpoint sealed before this release - sent without
-- the ID, so the hub archives its chunks.

ALTER TABLE runner.context_object ADD COLUMN conversation_id text
    CHECK (conversation_id IS NULL OR conversation_id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$');
