-- 20261214102521_superseded_chunks_kept_out: the chunks of a superseded checkpoint of the same conversation stay out of the archive
-- requires: 20261210092541_removed_archives
--
-- Owner's decision (a) under E-66/E-67 (task 01a2699c). The runner uploads the whole session archive at every turn
-- end, the commit of a checkpoint prunes the task's previous one, and since `20261210092541_removed_archives` every
-- chunk of the pruned one moved to `hub.context_chunk_removed` (about 14 GB a day; one session: six full copies of
-- about 1.6 MB in eight minutes for 22 KB of new content).
--
-- What is a copy. A newer checkpoint of the same platform session does NOT always hold the older one: after `/clear`
-- or a resume under a new ID the guest exports another conversation file (`agent_guest.transcript`), and a checkpoint
-- sealed before 2026-12-12 also held the workspace, Claude Code's file history and pictures. What is the same is the
-- conversation: Claude Code appends to the conversation file of one conversation ID, so a checkpoint whose successor
-- carries the same conversation ID holds that conversation's earlier part. `context_object.conversation_id` (new,
-- unsealed) is that ID (the `claude_session_id` of the archive's `context.json`); the runner sends it with the commit
-- to a hub of `contexts.api` 3 (`agent_runner.contexts.checkpoint`), the commit route stores it
-- (`agent_hub.contexts.store.commit`). NULL - an older runner, a log, a workspace copy - is unknown: the chunks are
-- archived. What a skipped checkpoint held besides the conversation and the successor does not hold is lost with its
-- chunks: its `context.json` and `git.json` (counts, the unsaved paths, the repositories' branch and commit at that
-- time) and its `todos/<id>*` files (overwritten by Claude Code; every version is also a `TodoWrite` call of the
-- conversation). This is the owner's decision (a); ADR-111 addendum 2026-12-14 names it.
--
-- The rule: the chunks of a removed object stay out of the archive (its archive row says `chunks_kept` false) when
-- 1. it was a complete checkpoint (`kind` context, `state` complete), created at the hub on or
--    after 2026-12-12 (no workspace, file history or pictures: the runner of this release strips them), of a task that
--    exists and is not closed; and
-- 2. its successor is still live once the removing statement has removed all its rows: a complete checkpoint of the
--    same task, session and conversation ID (both present: NULL equals nothing) with a greater ID (UUIDv7: newer),
--    completed in THIS transaction (its row
--    version was written by it, `xmin`) - the commit route completes the successor and prunes in one transaction.
-- Everything else keeps archiving its chunks: logs, workspace copies, expired uploads, the retention of closed tasks,
-- the cascade of a task's delete, a statement that removes a checkpoint with its successor, a checkpoint whose
-- successor is of another session or conversation or carries no conversation ID, and every delete whose successor was
-- not written in the same transaction.
--
-- Where it is decided (tested on PostgreSQL 16, `tests/platform/hub/contexts/test_superseded_chunks.py`): the
-- `ON DELETE CASCADE` of `hub.context_chunk` deletes the chunks without firing their triggers at once (the referential
-- action runs with fire_triggers off); their AFTER DELETE triggers are queued behind the object's own AFTER DELETE
-- triggers. The trigger `context_object_removed` stays (AFTER DELETE); its function `hub.context_object_removed()` is
-- replaced: it runs first, when every row of the statement is gone, and writes the decision into the archive row. The
-- function `hub.context_chunk_removed()` is replaced too: it reads the NEWEST archive row of its object written in
-- this transaction (`removed_at = now()`, highest `removed_seq`) and leaves the chunk out only when that row says
-- false and the object is gone; without such a row (another trigger order, a disabled object trigger) it archives.
--
-- What the writer can do. It cannot write a decision: the archive takes rows only from these owner's triggers, no
-- setting is read, and a chunk it deletes directly (its object still there) is archived. Its remaining power is the
-- commit route's own: within ONE transaction it can update or insert a complete checkpoint of the same task, session
-- and conversation ID with a greater ID and delete the older one; that older one's chunks are then not archived. A
-- successor it wrote in an earlier transaction suppresses nothing.
--
-- The archive rows written before this migration have `chunks_kept` NULL (all their chunks were archived) and no
-- conversation ID. The previous hub code runs on this schema unchanged: it stores no conversation ID, so every chunk
-- it removes is archived as before.

ALTER TABLE hub.context_object ADD COLUMN conversation_id uuid NULL;
ALTER TABLE hub.context_object_removed ADD COLUMN conversation_id uuid NULL;
ALTER TABLE hub.context_object_removed ADD COLUMN chunks_kept boolean NULL;
CREATE INDEX context_object_removed_object ON hub.context_object_removed (id);

CREATE OR REPLACE FUNCTION hub.context_object_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  this_xact text := (pg_current_xact_id()::text::bigint % 4294967296)::text;
  -- no conversation ID (NULL) never equals one: such a checkpoint is never superseded
  superseded boolean := OLD.kind = 'context' AND OLD.state = 'complete'
    AND OLD.created_at >= timestamptz '2026-12-12 00:00:00+00'
    AND EXISTS (SELECT 1 FROM hub.task t WHERE t.id = OLD.task_id AND t.state <> 'closed')
    AND EXISTS (SELECT 1 FROM hub.context_object n WHERE n.task_id = OLD.task_id AND n.session_id = OLD.session_id
      AND n.kind = 'context' AND n.state = 'complete' AND n.id > OLD.id AND n.conversation_id = OLD.conversation_id
      AND n.xmin::text = this_xact);
BEGIN
  INSERT INTO hub.context_object_removed (id, org_id, wg_id, task_id, session_id, author_id, state, chunks, size, epoch, digest, manifest_text, sig, created_at, updated_at, completed_at, kind, released_at, conversation_id, chunks_kept)
    VALUES (OLD.id, OLD.org_id, OLD.wg_id, OLD.task_id, OLD.session_id, OLD.author_id, OLD.state, OLD.chunks, OLD.size, OLD.epoch, OLD.digest, OLD.manifest_text, OLD.sig, OLD.created_at, OLD.updated_at, OLD.completed_at, OLD.kind, OLD.released_at, OLD.conversation_id, NOT superseded);
  RETURN NULL;
END
$$;

CREATE OR REPLACE FUNCTION hub.context_chunk_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  kept boolean;
BEGIN
  SELECT r.chunks_kept INTO kept FROM hub.context_object_removed r
    WHERE r.id = OLD.object_id AND r.removed_at = now() ORDER BY r.removed_seq DESC LIMIT 1;
  IF kept = false AND NOT EXISTS (SELECT 1 FROM hub.context_object o WHERE o.id = OLD.object_id) THEN
    RETURN NULL;
  END IF;
  INSERT INTO hub.context_chunk_removed (object_id, chunk_index, ct, sha256)
    VALUES (OLD.object_id, OLD.chunk_index, OLD.ct, OLD.sha256);
  RETURN NULL;
END
$$;
