-- 20261227125214_credential_update_history: the history of updated credential records is written once per statement (ADR-1191)
-- requires: 20261226100834_orchestrator_mission_history
--
-- The end of a rotation in parts (`agent_hub.subscriptions.orgowned.finish_rotation`) updates up to 422 records in one
-- statement. `hub.keep_row()` ran once per record there and took more than half of the statement: it turned the whole
-- old and new row into JSON, the ciphertext included, which the history of these kinds never keeps, and inserted each
-- history row by itself. The slowest such request took 103.5 ms (test run tr-6066bc6eaa72).
--
-- `hub.keep_credential_updates()` writes the same history rows with one insert per statement from the statement's old
-- and new rows, and never reads the ciphertext. Its arguments: 0 the excluded columns, 1 the kinds it leaves to
-- `credential_history_rules`, whose text the history keeps. The columns come from the catalog at each call, so a column
-- added later is kept as well, and their JSON values are compared, as `hub.keep_row()` does, so a column of any type
-- can be. One case differs: of a record whose ID changed it keeps every old value that was not NULL but the excluded
-- columns, where `hub.keep_row()` kept the changed ones; no statement of the hub changes the ID of a record.
--
-- A delete stays with `credential_history` (`hub.keep_row()`, before the change): the cascade children of a record name
-- their owner through its history row. Both triggers are replaced in this file's transaction, so no write meets the
-- table without one. Nothing stored changes, and the previous hub code runs on this schema unchanged.

CREATE FUNCTION hub.keep_credential_updates() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  compared text;
BEGIN
  SELECT string_agg(format('(%1$L, to_jsonb(g.%1$I), to_jsonb(c.%1$I))', a.attname), ', ') INTO compared
    FROM pg_attribute a
    WHERE a.attrelid = TG_RELID AND a.attnum > 0 AND NOT a.attisdropped
      AND a.attname <> ALL (string_to_array(TG_ARGV[0], ','));
  -- planned anew for each statement: a plan kept from an update of one record would join hundreds row by row
  EXECUTE format($q$
    INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
      SELECT 'credential', 'update', jsonb_build_object('id', g.id), k.kept,
          CASE WHEN o.id IS NULL THEN 'user' ELSE 'org' END, g.owner_id
        FROM old_records g
        LEFT JOIN new_records c ON c.id = g.id
        LEFT JOIN hub.org o ON o.id = g.owner_id
        CROSS JOIN LATERAL (
          SELECT jsonb_object_agg(v.name, v.old_value) AS kept
            FROM (VALUES %s) AS v (name, old_value, new_value)
            WHERE v.old_value IS DISTINCT FROM v.new_value
        ) k
        WHERE k.kept IS NOT NULL AND g.kind <> ALL ($1)$q$, compared)
    USING string_to_array(TG_ARGV[1], ',');
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.keep_credential_updates() FROM PUBLIC;

DROP TRIGGER credential_history ON hub.credential;
CREATE TRIGGER credential_history BEFORE DELETE ON hub.credential
  FOR EACH ROW
  WHEN (OLD.kind NOT IN ('orchestrator_instructions', 'orchestrator_mission', 'orchestrator_repositories',
    'orchestrator_state', 'personal_rules'))
  EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'id', 'ct,record_digest', '', '');
CREATE TRIGGER credential_history_updates AFTER UPDATE ON hub.credential
  REFERENCING OLD TABLE AS old_records NEW TABLE AS new_records FOR EACH STATEMENT
  EXECUTE FUNCTION hub.keep_credential_updates('ct,record_digest',
    'orchestrator_instructions,orchestrator_mission,orchestrator_repositories,orchestrator_state,personal_rules');
