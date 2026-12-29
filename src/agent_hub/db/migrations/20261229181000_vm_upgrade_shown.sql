-- 20261229181000_vm_upgrade_shown: what the hub derives from a VM's reported switch status, kept in its row by a trigger
-- requires: 0035_golden_switch
-- requires: 20261210092540_row_history
-- requires: 20261212095639_row_history_bumps
--
-- The page of a workgroup shows of an outdated VM whether it is held, moves by itself or switches already, the sessions
-- a switch by hand continues without the state of the old VM, and how many holds and sessions there are (ADR-093
-- section 3, contracts/changes/VM-UPGRADE-SHOWN.md). KONZEPT E-101 wants what a page shows kept, not derived on asking.
-- `upgrade_shown` holds these fields beside the report `upgrade`, NULL without one: `status`, `without_state`,
-- `holds_total`, `sessions_total` and `without_state_total`. The trigger derives them when the report is written and
-- ignores what a writer sends for the column, so the two never differ. A generated column cannot hold them, as in
-- `20261229050500_condition_totals`: a restore inserts every column of a backup by its name.
--
-- The rows with a report get the fields by an update the trigger computes. It must keep no history version, for nothing
-- was reported. So the history trigger counts `upgrade_shown` among its bump columns; it never changes without
-- `upgrade`, whose version keeps both.
--
-- Only the outdated VMs carry a report, so the update is short. Additive: the previous hub code starts on this schema,
-- never names the column, and its writes keep it current through the trigger.

ALTER TABLE hub.vm ADD COLUMN upgrade_shown jsonb;

CREATE FUNCTION hub.vm_upgrade_shown() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  holds jsonb;
  without_state jsonb;
BEGIN
  IF NEW.upgrade IS NULL THEN
    NEW.upgrade_shown := NULL;
    RETURN NEW;
  END IF;
  holds := COALESCE(NEW.upgrade -> 'holds', '[]');
  SELECT COALESCE(jsonb_agg(jsonb_build_object('session_id', h.hold -> 'session_id',
      'checkpoint_at', h.hold -> 'checkpoint_at') ORDER BY h.place), '[]') INTO without_state
    FROM jsonb_array_elements(holds) WITH ORDINALITY AS h(hold, place)
    WHERE h.hold ->> 'reason' = 'checkpoint_impossible' AND h.hold ? 'session_id';
  NEW.upgrade_shown := jsonb_build_object(
    'status', CASE WHEN NEW.upgrade ->> 'state' = 'switching' THEN 'switching'
      WHEN jsonb_array_length(holds) > 0 THEN 'held' ELSE 'moves' END,
    'without_state', without_state,
    'holds_total', jsonb_array_length(holds),
    'sessions_total', jsonb_array_length(COALESCE(NEW.upgrade -> 'sessions', '[]')),
    'without_state_total', jsonb_array_length(without_state));
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.vm_upgrade_shown() FROM PUBLIC;

CREATE TRIGGER vm_upgrade_shown BEFORE INSERT OR UPDATE OF upgrade, upgrade_shown ON hub.vm
  FOR EACH ROW EXECUTE FUNCTION hub.vm_upgrade_shown();

DROP TRIGGER vm_history ON hub.vm;
CREATE TRIGGER vm_history AFTER UPDATE OR DELETE ON hub.vm
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg,device', 'wg_id,device_id', 'id', '', '', '', 'upgrade_shown');

UPDATE hub.vm SET upgrade_shown = NULL WHERE upgrade IS NOT NULL;
