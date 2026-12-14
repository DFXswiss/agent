-- 20261214102521_superseded_chunks_kept_out: the chunks of a superseded checkpoint of the same session stay out of the archive
-- requires: 20261210092541_removed_archives
--
-- Owner's decision (a) under E-66/E-67 (task 01a2699c). The runner uploads the whole session archive at every turn
-- end, the commit of a checkpoint prunes the task's previous one, and since `20261210092541_removed_archives` every
-- chunk of the pruned one moved to `hub.context_chunk_removed` (about 14 GB a day; one session: six full copies of
-- about 1.6 MB in eight minutes for 22 KB of new content). Claude Code's transcript only appends within a session, so
-- a checkpoint that a newer complete checkpoint of the SAME session supersedes holds a prefix of its successor: its
-- chunks are a copy (E-67) and stay out of the archive. Its object row is still archived, with `chunks_kept` false.
--
-- The rule: the chunks of a removed object stay out of the archive when the object was a complete checkpoint (`kind`
-- context, `state` complete) of a task that exists and is not closed, and a complete checkpoint of the same task and
-- session with a greater ID (UUIDv7: newer) is still live once the statement that removed the object has removed all
-- its rows. Everything else keeps archiving its chunks: logs, workspace copies, expired uploads (state uploading), the
-- retention of closed tasks (`storage.context_retention`), the cascade of a task's delete (the task row is gone), a
-- statement that removes a checkpoint together with its successor, and a checkpoint superseded only by ANOTHER session
-- (its transcript is no prefix). The newest complete checkpoint of a session never meets the rule, so what a skipped
-- one held stays in a live checkpoint, or in the archived chunks of the newest one once that one is removed.
--
-- Where the decision is taken (tested on PostgreSQL 16, `tests/platform/hub/storage/test_superseded_chunks.py`): the
-- `ON DELETE CASCADE` of `hub.context_chunk` is an AFTER trigger of the object's statement that deletes the chunks
-- without firing their triggers at once (the referential action runs with fire_triggers off); their AFTER DELETE
-- triggers are queued behind the object's own AFTER DELETE triggers. So the object's archive trigger
-- (`hub.context_object_removed()`, AFTER DELETE, unchanged) runs first, when every row of the statement is gone and
-- the successor's survival is known, and writes the decision into its archive row; the chunk trigger then reads this
-- transaction's archive row of its object (`removed_at = now()`) and copies the chunk unless the row says false and
-- the object is gone. Should that order ever change, the chunk trigger finds no row and archives the chunk, as before.
--
-- Only the owner's triggers write the archive: the writer can neither insert a decision nor set anything the triggers
-- read (no setting, no table of its own), and a chunk the writer deletes directly (its object still there) is archived
-- as before. The archive rows written before this migration have `chunks_kept` NULL: all their chunks were archived.
-- The previous hub code runs on this schema unchanged: its deletes go through the same triggers.

ALTER TABLE hub.context_object_removed ADD COLUMN chunks_kept boolean NULL;
CREATE INDEX context_object_removed_object ON hub.context_object_removed (id);

CREATE OR REPLACE FUNCTION hub.context_object_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  superseded boolean := OLD.kind = 'context' AND OLD.state = 'complete'
    AND EXISTS (SELECT 1 FROM hub.task t WHERE t.id = OLD.task_id AND t.state <> 'closed')
    AND EXISTS (SELECT 1 FROM hub.context_object n WHERE n.task_id = OLD.task_id AND n.session_id = OLD.session_id
      AND n.kind = 'context' AND n.state = 'complete' AND n.id > OLD.id);
BEGIN
  INSERT INTO hub.context_object_removed (id, org_id, wg_id, task_id, session_id, author_id, state, chunks, size, epoch, digest, manifest_text, sig, created_at, updated_at, completed_at, kind, released_at, chunks_kept)
    VALUES (OLD.id, OLD.org_id, OLD.wg_id, OLD.task_id, OLD.session_id, OLD.author_id, OLD.state, OLD.chunks, OLD.size, OLD.epoch, OLD.digest, OLD.manifest_text, OLD.sig, OLD.created_at, OLD.updated_at, OLD.completed_at, OLD.kind, OLD.released_at, NOT superseded);
  RETURN NULL;
END
$$;

CREATE OR REPLACE FUNCTION hub.context_chunk_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM hub.context_object_removed r WHERE r.id = OLD.object_id AND r.removed_at = now()
      AND r.chunks_kept = false)
    AND NOT EXISTS (SELECT 1 FROM hub.context_object o WHERE o.id = OLD.object_id) THEN
    RETURN NULL;
  END IF;
  INSERT INTO hub.context_chunk_removed (object_id, chunk_index, ct, sha256)
    VALUES (OLD.object_id, OLD.chunk_index, OLD.ct, OLD.sha256);
  RETURN NULL;
END
$$;
