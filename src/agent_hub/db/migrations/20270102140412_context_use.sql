-- 20270102140412_context_use: the stored bytes of an organization's checkpoints and of its subagents' archives, each counted apart
-- requires: 20261214164822_narrow_archives
--
-- ADR-5806 step 4 (`agent_hub.contexts.store.put_chunk`): since every ended subagent leaves an archive in
-- `hub.context_object`, the quota of an organization is checked for the two apart - the checkpoints of its main sessions
-- and the archives of its subagents -, so no archive takes the room a checkpoint needs. And the check sums at most a few
-- rows of this table instead of every object of the organization for each chunk, a sum that grew with every archive.
--
-- The sum of `bytes` of the rows of an organization is the sum of `size` of its live objects of kind `context`:
-- `archive` false those of its main sessions (`hub.session.depth` 0, also an object whose session is unknown), true
-- those of its subagents. The statement triggers below only ever add a row with the change, with the owner's rights, in
-- the transaction that changes the objects: the upload of a chunk, the pruning of a commit, the expiry of an upload, the
-- retention of a closed task and the previous hub code all pass through them (the hub deletes no session and no task, so
-- the depth of an object's session is there when the object goes). ENABLE ALWAYS: also while a restore inserts the
-- objects, which fills the table again.
--
-- `context_use_fold` answers the sum and puts the rows into one once there are more than 32. Only the check of a chunk
-- calls it, under the advisory lock of the organization and kind, so two folds never meet. No writer changes or waits
-- for a row of another one: a commit that removed a checkpoint and waits for the audit lock holds up no upload.
--
-- CREATE TRIGGER holds the SHARE ROW EXCLUSIVE lock of `hub.context_object` until this migration commits, so no object
-- changes between the triggers and the first count. Additive: the previous hub code reads none of it.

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
      SELECT n.org_id, COALESCE(s.depth, 0) <> 0, sum(n.size) FROM added n LEFT JOIN hub.session s ON s.id = n.session_id
        WHERE n.kind = 'context' GROUP BY 1, 2 HAVING sum(n.size) <> 0;
  ELSIF TG_OP = 'DELETE' THEN
    INSERT INTO hub.context_use (org_id, archive, bytes)
      SELECT o.org_id, COALESCE(s.depth, 0) <> 0, -sum(o.size) FROM removed o
        LEFT JOIN hub.session s ON s.id = o.session_id
        WHERE o.kind = 'context' GROUP BY 1, 2 HAVING sum(o.size) <> 0;
  ELSE
    INSERT INTO hub.context_use (org_id, archive, bytes)
      SELECT x.org_id, COALESCE(s.depth, 0) <> 0, sum(x.size) FROM (
          SELECT o.org_id, o.session_id, -o.size AS size FROM before_rows o WHERE o.kind = 'context'
          UNION ALL SELECT n.org_id, n.session_id, n.size FROM after_rows n WHERE n.kind = 'context') x
        LEFT JOIN hub.session s ON s.id = x.session_id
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
  SELECT o.org_id, COALESCE(s.depth, 0) <> 0, sum(o.size) FROM hub.context_object o
    LEFT JOIN hub.session s ON s.id = o.session_id
    WHERE o.kind = 'context' GROUP BY 1, 2 HAVING sum(o.size) <> 0;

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
