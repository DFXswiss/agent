-- 20270102141400_context_bytes_outside: a piece of a context object names where its bytes lie, and its column ct may stay empty (ADR-5846)
-- requires: 20261214164822_narrow_archives
-- requires: 20261226200100_bounded_retention
--
-- The bytes of a context object no longer go into the database. The hub writes the sealed bytes of each piece into its
-- store outside the database (`agent_hub.storage.blobs`, `AGENT_HUB_BLOB_STORE_DIR`) and the row keeps the
-- reference, the hash and the state:
--
-- - `hub.context_chunk.place`: `column` - the bytes lie in `ct`, as for every row stored before - or `store` - they lie
--   in the store, under the row's `object_id` and `chunk_index`, and `ct` is NULL.
-- - `hub.context_chunk.size`: the sealed bytes of the piece. Set for every row of the place `store`; NULL for a row
--   stored before, whose size is the length of `ct`.
-- - `hub.context_chunk.ct` may be NULL.
-- - The check `context_chunk_place` holds the three together for every row written from now on. It is added NOT VALID:
--   no row is read for it, and every stored row satisfies it anyway (`place` is `column` and `ct` is set).
-- - The archive `hub.context_chunk_removed` gets the same two columns, nullable like all its columns, and its copy
--   trigger carries them over. A NULL `place` there is a row archived before: its bytes lie in `ct`.
-- - `hub.prune_context_archive` counts the bytes of a removed piece by its `size`, else by the length of `ct`.
--
-- Nothing moves and nothing is deleted here: the rows stored before keep their bytes in `ct` and stay readable, and
-- they leave by the rules that removed them before. The file of a piece of the place `store` is removed only after its
-- row is gone from both tables (`agent_hub.storage.blob_check.sweep`).
--
-- Cost: catalog changes only. A column with a constant default and a dropped NOT NULL rewrite and read no row. The
-- ACCESS EXCLUSIVE lock of both tables is held until the transaction of the pending migrations ends, and in a release
-- 20270101060002_context_lock_order has taken it already, so this file waits for no running hub.
--
-- The previous hub code runs on this schema: its rows take the default place `column` with their bytes in `ct`. It
-- cannot read a piece of the place `store` (its `ct` is NULL), so this hub code is not rolled back once it stored one.

ALTER TABLE hub.context_chunk
  ALTER COLUMN ct DROP NOT NULL,
  ADD COLUMN size integer NULL,
  ADD COLUMN place text NOT NULL DEFAULT 'column';

ALTER TABLE hub.context_chunk
  ADD CONSTRAINT context_chunk_place CHECK (
    place IN ('column', 'store')
    AND (place = 'column') = (ct IS NOT NULL)
    AND (place = 'column' OR (size IS NOT NULL AND size > 0))
  ) NOT VALID;

ALTER TABLE hub.context_chunk_removed
  ADD COLUMN size integer NULL,
  ADD COLUMN place text NULL;

-- The predicate is the one of `20261214164822_narrow_archives`; only the copied columns are new.
CREATE OR REPLACE FUNCTION hub.context_chunk_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM hub.context_object_removed r WHERE r.id = OLD.object_id AND r.kind = 'context'
      AND r.state = 'complete'
      AND NOT EXISTS (SELECT 1 FROM hub.context_object o WHERE o.id = r.id)
      AND (EXISTS (SELECT 1 FROM hub.context_object n WHERE n.task_id = r.task_id AND n.session_id = r.session_id
            AND n.kind = 'context' AND n.state = 'complete' AND n.id > r.id)
        OR EXISTS (SELECT 1 FROM hub.context_object_removed n WHERE n.session_id = r.session_id
            AND n.kind = 'context' AND n.state = 'complete' AND n.id > r.id))) THEN
    RETURN NULL;
  END IF;
  INSERT INTO hub.context_chunk_removed (object_id, chunk_index, ct, sha256, size, place)
    VALUES (OLD.object_id, OLD.chunk_index, OLD.ct, OLD.sha256, OLD.size, OLD.place);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.context_chunk_removed() FROM PUBLIC;

-- As in `20261226200100_bounded_retention`; only the counted bytes are new.
CREATE OR REPLACE FUNCTION hub.prune_context_archive(p_chunks integer)
  RETURNS TABLE (pruned_chunks bigint, pruned_bytes bigint)
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  removed_chunks bigint;
  removed_bytes bigint;
BEGIN
  PERFORM set_config('hub.prune', 'context-archive', true);
  WITH removed AS (
    DELETE FROM hub.context_chunk_removed r
     WHERE r.removed_seq IN (SELECT o.removed_seq FROM hub.context_chunk_removed o ORDER BY o.removed_seq LIMIT p_chunks)
       AND hub.context_archive_expired(r.removed_at)
    RETURNING COALESCE(r.size, octet_length(r.ct)) AS bytes
  )
  SELECT count(*), COALESCE(sum(d.bytes), 0) INTO removed_chunks, removed_bytes FROM removed d;
  PERFORM set_config('hub.prune', '', true);
  RETURN QUERY SELECT removed_chunks, removed_bytes;
END
$$;
REVOKE ALL ON FUNCTION hub.prune_context_archive(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.prune_context_archive(integer) TO {writer};
