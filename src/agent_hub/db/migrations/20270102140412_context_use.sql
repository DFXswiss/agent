-- 20270102140412_context_use: which context objects are subagents' archives, and the stored bytes of an organization's checkpoints and archives, each counted apart
-- requires: 20261214164822_narrow_archives
-- requires: 20270101060003_session_archive_lock_order
--
-- ADR-5806 step 4 (`agent_hub.contexts.store.put_chunk`): since every ended subagent leaves an archive in
-- `hub.context_object`, the quota of an organization is checked for the two apart - the checkpoints of its main sessions
-- and the archives of its subagents -, so no archive takes the room a checkpoint needs. And the check sums at most a few
-- rows of this table instead of every object of the organization for each chunk, a sum that grew with every archive.
--
-- `hub.context_object.child` marks an archive: written with the object, never changed, kept in
-- `hub.context_object_removed` (NULL in the rows removed before, which were no archives of subagents). Every object
-- stored before is a checkpoint, a log or a workspace copy of a main session (the hub refused a subagent's), so the
-- default is their value. The partial index `context_object_main` holds the complete checkpoints of main sessions
-- alone: what reads "the newest checkpoint of the task" no longer passes the archives of the task's subagents.
--
-- The sum of `bytes` of the rows of an organization is the sum of `size` of its live objects of kind `context`:
-- `archive` false those with `child` false, true the others. The statement triggers below only ever add a row with the
-- change, with the owner's rights, in the transaction that changes the objects: the upload of a chunk, the pruning of a
-- commit, the expiry of an upload, the retention of a closed task and the previous hub code all pass through them.
-- ENABLE ALWAYS: also while a restore inserts the objects, which fills the table again.
--
-- `context_use_fold` answers the sum and puts the rows into one once there are more than 32. Only the check of a chunk
-- calls it, under the advisory lock of the organization and kind, so two folds never meet. No writer changes or waits
-- for a row of another one: a commit that removed a checkpoint and waits for the audit lock holds up no upload.
--
-- ADD COLUMN with a constant default rewrites nothing; its ACCESS EXCLUSIVE lock on `hub.context_object` stays until this
-- migration commits, so no object changes between the triggers and the first count. Additive: the previous hub code reads
-- none of it, and what it stores is a main session's.

ALTER TABLE hub.context_object ADD COLUMN child boolean NOT NULL DEFAULT false;
CREATE INDEX context_object_main ON hub.context_object (task_id, session_id, id DESC)
  WHERE state = 'complete' AND kind = 'context' AND NOT child;
ALTER TABLE hub.context_object_removed ADD COLUMN child boolean;
CREATE OR REPLACE FUNCTION hub.context_object_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.context_object_removed (id, org_id, wg_id, task_id, session_id, author_id, state, chunks, size, epoch, digest, manifest_text, sig, created_at, updated_at, completed_at, kind, released_at, child)
    VALUES (OLD.id, OLD.org_id, OLD.wg_id, OLD.task_id, OLD.session_id, OLD.author_id, OLD.state, OLD.chunks, OLD.size, OLD.epoch, OLD.digest, OLD.manifest_text, OLD.sig, OLD.created_at, OLD.updated_at, OLD.completed_at, OLD.kind, OLD.released_at, OLD.child);
  RETURN NULL;
END
$$;

CREATE TABLE hub.context_use (
  id      bigint  GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id  uuid    NOT NULL,
  archive boolean NOT NULL,
  bytes   bigint  NOT NULL
);
CREATE INDEX context_use_org ON hub.context_use (org_id, archive);

CREATE FUNCTION hub.context_use_count() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO hub.context_use (org_id, archive, bytes)
      SELECT n.org_id, n.child, sum(n.size) FROM added n WHERE n.kind = 'context' GROUP BY 1, 2 HAVING sum(n.size) <> 0;
  ELSIF TG_OP = 'DELETE' THEN
    INSERT INTO hub.context_use (org_id, archive, bytes)
      SELECT o.org_id, o.child, -sum(o.size) FROM removed o WHERE o.kind = 'context' GROUP BY 1, 2
        HAVING sum(o.size) <> 0;
  ELSE
    INSERT INTO hub.context_use (org_id, archive, bytes)
      SELECT x.org_id, x.child, sum(x.size) FROM (
          SELECT o.org_id, o.child, -o.size AS size FROM before_rows o WHERE o.kind = 'context'
          UNION ALL SELECT n.org_id, n.child, n.size FROM after_rows n WHERE n.kind = 'context') x
        GROUP BY 1, 2 HAVING sum(x.size) <> 0;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.context_use_count() FROM PUBLIC;
CREATE TRIGGER context_object_use_insert AFTER INSERT ON hub.context_object
  REFERENCING NEW TABLE AS added FOR EACH STATEMENT EXECUTE FUNCTION hub.context_use_count();
CREATE TRIGGER context_object_use_update AFTER UPDATE ON hub.context_object
  REFERENCING OLD TABLE AS before_rows NEW TABLE AS after_rows FOR EACH STATEMENT
  EXECUTE FUNCTION hub.context_use_count();
CREATE TRIGGER context_object_use_delete AFTER DELETE ON hub.context_object
  REFERENCING OLD TABLE AS removed FOR EACH STATEMENT EXECUTE FUNCTION hub.context_use_count();
ALTER TABLE hub.context_object ENABLE ALWAYS TRIGGER context_object_use_insert;
ALTER TABLE hub.context_object ENABLE ALWAYS TRIGGER context_object_use_update;
ALTER TABLE hub.context_object ENABLE ALWAYS TRIGGER context_object_use_delete;

INSERT INTO hub.context_use (org_id, archive, bytes)
  SELECT o.org_id, o.child, sum(o.size) FROM hub.context_object o WHERE o.kind = 'context' GROUP BY 1, 2
    HAVING sum(o.size) <> 0;

CREATE FUNCTION hub.context_use_fold(org uuid, of_archives boolean) RETURNS bigint
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  total bigint;
  parts bigint;
BEGIN
  SELECT COALESCE(sum(u.bytes), 0), count(*) INTO total, parts FROM hub.context_use u
    WHERE u.org_id = org AND u.archive = of_archives;
  IF parts > 32 THEN
    WITH gone AS (
      DELETE FROM hub.context_use u WHERE u.org_id = org AND u.archive = of_archives RETURNING u.bytes)
    INSERT INTO hub.context_use (org_id, archive, bytes) SELECT org, of_archives, sum(gone.bytes) FROM gone
      RETURNING bytes INTO total;
  END IF;
  RETURN total;
END
$$;
REVOKE ALL ON FUNCTION hub.context_use_fold(uuid, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.context_use_fold(uuid, boolean) TO {writer};

REVOKE ALL ON hub.context_use FROM PUBLIC;
GRANT SELECT ON hub.context_use TO {writer};
