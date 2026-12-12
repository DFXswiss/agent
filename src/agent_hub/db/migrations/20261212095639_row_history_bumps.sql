-- 20261212095639_row_history_bumps: an update that only moves a bump timestamp keeps no row_history version (task 01a2699c)
-- requires: 20261210092540_row_history
--
-- `hub.keep_row()` takes an optional seventh argument: the bump columns of the table, comma-separated - a time the
-- writer sets anew with every write, also when nothing else changed (`vm.state_at` of a repeated VM state,
-- `dfx_issuer.announced_at` of a repeated announcement, `set_at` of a use mirror set again to the same value). An
-- update whose changed kept columns are all bump columns writes no `hub.row_history` row: the old time says only that
-- the same values were written again. An update that changes any other kept column keeps the old values of every
-- changed kept column as before, the bump columns included (the time the replaced values were set). Without the
-- argument (every other trigger, six arguments) nothing changes. `agent_hub.storage.history.Kept.bumped` names the
-- columns; the catalog test compares them with the triggers.
--
-- The function body is that of `20261210092540_row_history` with the bump columns added; the triggers of the five
-- tables are created again with the seventh argument, with their events, timing and arguments otherwise unchanged.
-- The previous hub code writes the same rows to these tables, so it runs on this schema unchanged.

CREATE OR REPLACE FUNCTION hub.keep_row() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  old_row  jsonb := to_jsonb(OLD);
  new_row  jsonb := CASE WHEN TG_OP = 'UPDATE' THEN to_jsonb(NEW) END;
  kinds    text[] := string_to_array(TG_ARGV[0], ',');
  columns  text[] := string_to_array(TG_ARGV[1], ',');
  keys     text[] := string_to_array(TG_ARGV[2], ',');
  excluded text[] := string_to_array(TG_ARGV[3], ',');
  watched  text[] := string_to_array(TG_ARGV[4], ',');
  digested text[] := string_to_array(TG_ARGV[5], ',');
  bumped   text[] := string_to_array(COALESCE(TG_ARGV[6], ''), ',');
  kept     jsonb;
  kind     text;
  sel      uuid;
  col      text;
  base     jsonb;
  ref      text;
BEGIN
  IF TG_OP = 'UPDATE' THEN
    SELECT COALESCE(jsonb_object_agg(o.key, o.value), '{{}}'::jsonb) INTO kept FROM jsonb_each(old_row) o
      WHERE o.value IS DISTINCT FROM new_row -> o.key AND (cardinality(watched) = 0 OR o.key = ANY (watched));
  ELSE
    kept := old_row;
  END IF;
  FOREACH col IN ARRAY digested LOOP
    IF kept ? col THEN
      kept := (kept - col)
        || jsonb_build_object(col || '_sha256', encode(sha256(convert_to(old_row ->> col, 'UTF8')), 'hex'));
    END IF;
  END LOOP;
  kept := kept - excluded;
  -- nothing kept changed, or only the bump columns: the same values written again
  IF TG_OP = 'UPDATE' AND kept - bumped = '{{}}'::jsonb THEN
    IF TG_WHEN = 'AFTER' THEN
      RETURN NULL;
    END IF;
    RETURN NEW;
  END IF;
  -- the scope of the old values: the old row's (an update may move the row to another scope); a row that had no
  -- owner yet takes the new row's (a confirmed pairing belongs to its new user)
  base := old_row;
  FOR pass IN 1 .. 2 LOOP
    FOR i IN 1 .. cardinality(kinds) LOOP
      kind := kinds[i];
      ref := NULLIF(base ->> columns[i], '');
      EXIT WHEN ref IS NOT NULL;
    END LOOP;
    EXIT WHEN ref IS NOT NULL OR new_row IS NULL OR kind = 'hub';
    base := new_row;
  END LOOP;
  IF left(kind, 1) = '=' THEN
    kind := base ->> substr(kind, 2);
    kind := CASE kind WHEN 'cred' THEN 'owner' WHEN 'platform' THEN 'hub' ELSE kind END;
  END IF;
  sel := CASE WHEN kind = 'invite' THEN NULL ELSE ref::uuid END;
  IF kind = 'credential' THEN
    -- the owner of a credential record: the live record, else the history row its own delete wrote before
    SELECT CASE c.owner_kind WHEN 'org' THEN 'org' ELSE 'user' END, c.owner_id INTO kind, sel
      FROM hub.credential c WHERE c.id = sel;
    IF NOT FOUND THEN
      SELECT h.sel_kind, h.sel_id INTO kind, sel FROM hub.row_history h
        WHERE h.table_name = 'credential' AND h.op = 'delete' AND h.row_key ->> 'id' = ref
        ORDER BY h.changed_at DESC LIMIT 1;
    END IF;
  ELSIF kind = 'owner' THEN
    kind := CASE WHEN EXISTS (SELECT 1 FROM hub.org o WHERE o.id = sel) THEN 'org' ELSE 'user' END;
  ELSIF kind = 'agent' THEN
    -- a pairing's agent: its user, else the session of an orchestrator pairing; live, else its kept delete row
    SELECT CASE WHEN a.user_id IS NULL THEN 'session' ELSE 'user' END, COALESCE(a.user_id, a.session_id)
      INTO kind, sel FROM hub.agent a WHERE a.id = sel;
    IF NOT FOUND THEN
      SELECT CASE WHEN h.old_values ->> 'user_id' IS NULL THEN 'session' ELSE 'user' END,
          COALESCE(h.old_values ->> 'user_id', h.old_values ->> 'session_id')::uuid
        INTO kind, sel FROM hub.row_history h
        WHERE h.table_name = 'agent' AND h.op = 'delete' AND h.row_key ->> 'id' = ref
        ORDER BY h.changed_at DESC LIMIT 1;
    END IF;
  ELSIF kind = 'invite' THEN
    -- an invitation: its org; a platform invitation belongs to the whole hub
    SELECT CASE WHEN i.org_id IS NULL THEN 'hub' ELSE 'org' END, i.org_id INTO kind, sel
      FROM hub.invite i WHERE i.id = ref;
  END IF;
  -- `hub` only where the trigger names it (a hub-wide table, a platform invitation); a row without any owner (an
  -- anonymous pairing, a login ceremony, a record the history does not know) is kept but goes into no export
  IF kind = 'hub' THEN
    sel := NULL;
  ELSIF sel IS NULL OR kind IS NULL THEN
    kind := 'none';
    sel := NULL;
  END IF;
  INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
    SELECT TG_TABLE_NAME, lower(TG_OP), jsonb_object_agg(k, old_row -> k), kept, kind, sel FROM unnest(keys) AS k;
  IF TG_WHEN = 'AFTER' THEN
    RETURN NULL;
  ELSIF TG_OP = 'DELETE' THEN
    RETURN OLD;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.keep_row() FROM PUBLIC;

-- The triggers with bump columns (`agent_hub.storage.history.HISTORY`), by table.
DROP TRIGGER dfx_issuer_history ON hub.dfx_issuer;
CREATE TRIGGER dfx_issuer_history AFTER UPDATE OR DELETE ON hub.dfx_issuer
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('device', 'device_id', 'device_id', '', '', '', 'announced_at');
DROP TRIGGER mailbox_use_history ON hub.mailbox_use;
CREATE TRIGGER mailbox_use_history AFTER UPDATE OR DELETE ON hub.mailbox_use
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'credential_id', '', '', '', 'set_at');
DROP TRIGGER personal_rules_use_history ON hub.personal_rules_use;
CREATE TRIGGER personal_rules_use_history AFTER UPDATE OR DELETE ON hub.personal_rules_use
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'credential_id', '', '', '', 'set_at');
DROP TRIGGER subscription_use_history ON hub.subscription_use;
CREATE TRIGGER subscription_use_history AFTER UPDATE OR DELETE ON hub.subscription_use
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'credential_id', '', '', '', 'set_at');
DROP TRIGGER vm_history ON hub.vm;
CREATE TRIGGER vm_history AFTER UPDATE OR DELETE ON hub.vm
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg,device', 'wg_id,device_id', 'id', '', '', '', 'state_at');
