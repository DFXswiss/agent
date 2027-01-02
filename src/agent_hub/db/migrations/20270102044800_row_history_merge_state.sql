-- 20270102044800_row_history_merge_state: The history of a core pull request whose merge state alone changed is written without comparing whole rows (ADR-3826, fifth amendment)
-- requires: 20261212095639_row_history_bumps
-- requires: 20270101031900_core_pull_own_change
--
-- A push makes the merge state of every open pull request into the branch not current, and keeps the row of each until
-- it commits (`agent_hub.pulls.locks`). Routes of the Agent API wait for those rows. Half of that time was the history:
-- for each row `hub.keep_row()` turned the old and the new row into JSON, more than forty columns each, to find the two
-- or three that changed.
--
-- `hub.keep_row()` is replaced with the function of `20261212095639_row_history_bumps`, which now begins with a short
-- way for an update of `hub.core_pull` that changes no column but the merge state, what the hub derives from it and the
-- bump columns of the table's trigger. It compares the two rows as they are and writes the same version: the same key, scope
-- and old values of every changed column, the bump columns included, and none where only bump columns changed. A
-- column that is not named here, also one a later migration adds, leads to the general way, so nothing can be missed.
-- Every other update, every deletion and every other table take the general way, unchanged.
--
-- The triggers, their arguments and the rights of the function stay (`CREATE OR REPLACE`): no lock of a table is taken
-- and no row is written. The hub of the version before runs on this function unchanged.

CREATE OR REPLACE FUNCTION hub.keep_row() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  old_row  jsonb;
  new_row  jsonb;
  rest     record;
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
  IF TG_TABLE_NAME = 'core_pull' AND TG_OP = 'UPDATE' THEN
    -- the short way (the header): the new row with the old values of the columns below is the old row, so no other
    -- column changed
    rest := NEW;
    rest.mergeable_current := OLD.mergeable_current;
    rest.class := OLD.class;
    rest.counted := OLD.counted;
    rest.merge_ready := OLD.merge_ready;
    rest.release := OLD.release;
    rest.review1_on_head := OLD.review1_on_head;
    rest.review2_on_head := OLD.review2_on_head;
    rest.read_at := OLD.read_at;
    rest.written_by := OLD.written_by;
    rest.delivery_seq := OLD.delivery_seq;
    rest.claimed := OLD.claimed;
    rest.changed_at := OLD.changed_at;
    rest.responsible_task := OLD.responsible_task;
    rest.decision_hold := OLD.decision_hold;
    rest.merge_hold := OLD.merge_hold;
    rest.shown_merge_ready := OLD.shown_merge_ready;
    rest.shown_class := OLD.shown_class;
    IF rest IS NOT DISTINCT FROM OLD THEN
      kept := '{{}}'::jsonb;
      IF NEW.mergeable_current IS DISTINCT FROM OLD.mergeable_current THEN
        kept := kept || jsonb_build_object('mergeable_current', OLD.mergeable_current);
      END IF;
      IF NEW.class IS DISTINCT FROM OLD.class THEN
        kept := kept || jsonb_build_object('class', OLD.class);
      END IF;
      IF NEW.counted IS DISTINCT FROM OLD.counted THEN
        kept := kept || jsonb_build_object('counted', OLD.counted);
      END IF;
      IF NEW.merge_ready IS DISTINCT FROM OLD.merge_ready THEN
        kept := kept || jsonb_build_object('merge_ready', OLD.merge_ready);
      END IF;
      IF NEW.release IS DISTINCT FROM OLD.release THEN
        kept := kept || jsonb_build_object('release', OLD.release);
      END IF;
      IF NEW.review1_on_head IS DISTINCT FROM OLD.review1_on_head THEN
        kept := kept || jsonb_build_object('review1_on_head', OLD.review1_on_head);
      END IF;
      IF NEW.review2_on_head IS DISTINCT FROM OLD.review2_on_head THEN
        kept := kept || jsonb_build_object('review2_on_head', OLD.review2_on_head);
      END IF;
      IF kept = '{{}}'::jsonb THEN
        RETURN NULL;  -- only bump columns
      END IF;
      IF NEW.read_at IS DISTINCT FROM OLD.read_at THEN
        kept := kept || jsonb_build_object('read_at', OLD.read_at);
      END IF;
      IF NEW.written_by IS DISTINCT FROM OLD.written_by THEN
        kept := kept || jsonb_build_object('written_by', OLD.written_by);
      END IF;
      IF NEW.delivery_seq IS DISTINCT FROM OLD.delivery_seq THEN
        kept := kept || jsonb_build_object('delivery_seq', OLD.delivery_seq);
      END IF;
      IF NEW.claimed IS DISTINCT FROM OLD.claimed THEN
        kept := kept || jsonb_build_object('claimed', OLD.claimed);
      END IF;
      IF NEW.changed_at IS DISTINCT FROM OLD.changed_at THEN
        kept := kept || jsonb_build_object('changed_at', OLD.changed_at);
      END IF;
      IF NEW.responsible_task IS DISTINCT FROM OLD.responsible_task THEN
        kept := kept || jsonb_build_object('responsible_task', OLD.responsible_task);
      END IF;
      IF NEW.decision_hold IS DISTINCT FROM OLD.decision_hold THEN
        kept := kept || jsonb_build_object('decision_hold', OLD.decision_hold);
      END IF;
      IF NEW.merge_hold IS DISTINCT FROM OLD.merge_hold THEN
        kept := kept || jsonb_build_object('merge_hold', OLD.merge_hold);
      END IF;
      IF NEW.shown_merge_ready IS DISTINCT FROM OLD.shown_merge_ready THEN
        kept := kept || jsonb_build_object('shown_merge_ready', OLD.shown_merge_ready);
      END IF;
      IF NEW.shown_class IS DISTINCT FROM OLD.shown_class THEN
        kept := kept || jsonb_build_object('shown_class', OLD.shown_class);
      END IF;
      INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
        VALUES ('core_pull', 'update', jsonb_build_object('id', OLD.id), kept, 'org', OLD.org_id);
      RETURN NULL;
    END IF;
  END IF;
  old_row := to_jsonb(OLD);
  new_row := CASE WHEN TG_OP = 'UPDATE' THEN to_jsonb(NEW) END;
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
