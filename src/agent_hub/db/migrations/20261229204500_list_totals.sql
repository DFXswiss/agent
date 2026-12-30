-- 20261229204500_list_totals: the totals of the device lists and of a workgroup's outdated VMs, kept by a job so that no request counts them
-- requires: 0001_hub
-- requires: 0035_golden_switch
-- requires: 20261212091414_device_retirement
--
-- KONZEPT E-101 wants what a page shows kept in the hub's database before a page asks for it. Three totals were still
-- counted while the hub answered: the outdated VMs of a workgroup, the platform devices it may take and the devices of
-- an organization. `list_total` holds one row per list and scope, and the job `workgroups.list_totals`
-- (`agent_hub.workgroups.totals`) counts it.
--
-- The triggers write only a mark into `list_total_due`, in the transaction of the change: which list of which scope
-- its change moves, or every scope of the list (`scope_id` NULL) where the changed row counts in many. A mark is only
-- inserted, never unique and refers to nothing, so no writer waits for another one or for the job. The job reads the
-- marks, counts their scopes in later statements and removes the marks it read, so its count holds every change whose
-- mark it removes. A reader shows a total only while no mark of its scope stands: a total is missing for a moment and
-- never wrong.
--
-- A change of a device or of an organization's platform access marks every scope: the transaction that links the same
-- device to one more scope may still be open, and the trigger does not see it.
--
-- The triggers are enabled always: a restore inserts the rows of a backup with the other triggers off, and carries
-- neither table. Additive: the previous hub code starts on this schema, names neither table, and its writes leave their
-- marks through the triggers. The existing scopes are counted by the first pass of the job. All tables are locked at
-- once, so the triggers cannot meet a writer that holds one of them and asks for the next.

LOCK TABLE hub.org, hub.wg, hub.org_member, hub.wg_device, hub.device, hub.vm IN SHARE ROW EXCLUSIVE MODE;

CREATE TABLE hub.list_total (
  list     text  NOT NULL CHECK (list IN ('outdated_vms', 'device_candidates', 'org_devices')),
  scope_id uuid  NOT NULL,  -- a workgroup, or the organization of org_devices
  totals   jsonb NOT NULL CHECK (jsonb_typeof(totals) = 'object'),
  PRIMARY KEY (list, scope_id)
);
REVOKE ALL ON hub.list_total FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.list_total TO {writer};

CREATE TABLE hub.list_total_due (
  id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  list     text   NOT NULL CHECK (list IN ('outdated_vms', 'device_candidates', 'org_devices')),
  scope_id uuid   NULL  -- NULL: every scope of the list
);
CREATE INDEX list_total_due_scope ON hub.list_total_due (list, scope_id);
REVOKE ALL ON hub.list_total_due FROM PUBLIC;
GRANT SELECT, DELETE ON hub.list_total_due TO {writer};

-- The lists of the first argument, separated by commas; the second one names the column with the scope, before and
-- after the change, and is missing where every scope is due.
CREATE FUNCTION hub.list_total_mark() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF TG_NARGS = 1 THEN
    INSERT INTO hub.list_total_due (list, scope_id)
      SELECT l.list, NULL FROM unnest(string_to_array(TG_ARGV[0], ',')) AS l(list);
  ELSE
    INSERT INTO hub.list_total_due (list, scope_id)
      SELECT DISTINCT l.list, (s.changed ->> TG_ARGV[1])::uuid
        FROM unnest(string_to_array(TG_ARGV[0], ',')) AS l(list)
        CROSS JOIN unnest(ARRAY[to_jsonb(OLD), to_jsonb(NEW)]) AS s(changed)
        WHERE s.changed ->> TG_ARGV[1] IS NOT NULL;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.list_total_mark() FROM PUBLIC;

-- A device that joins or leaves an organization is one of its devices or not, and its outdated VMs count in the
-- organization's workgroups or not.
CREATE FUNCTION hub.list_total_mark_member() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  org uuid := CASE WHEN TG_OP = 'DELETE' THEN OLD.org_id ELSE NEW.org_id END;
BEGIN
  INSERT INTO hub.list_total_due (list, scope_id)
    SELECT 'org_devices', org UNION ALL SELECT 'outdated_vms', w.id FROM hub.wg w WHERE w.org_id = org;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.list_total_mark_member() FROM PUBLIC;

CREATE TRIGGER vm_list_totals_new AFTER INSERT ON hub.vm
  FOR EACH ROW WHEN (NEW.upgrade IS NOT NULL AND NEW.state <> 'deleted' AND NEW.wg_id IS NOT NULL)
  EXECUTE FUNCTION hub.list_total_mark('outdated_vms', 'wg_id');
CREATE TRIGGER vm_list_totals AFTER UPDATE OF upgrade, state, wg_id, device_id ON hub.vm
  FOR EACH ROW WHEN (
    ((OLD.upgrade IS NOT NULL AND OLD.state <> 'deleted') OR (NEW.upgrade IS NOT NULL AND NEW.state <> 'deleted'))
    AND (OLD.upgrade IS NOT NULL AND OLD.state <> 'deleted', OLD.wg_id, OLD.device_id)
      IS DISTINCT FROM (NEW.upgrade IS NOT NULL AND NEW.state <> 'deleted', NEW.wg_id, NEW.device_id))
  EXECUTE FUNCTION hub.list_total_mark('outdated_vms', 'wg_id');
CREATE TRIGGER vm_list_totals_gone AFTER DELETE ON hub.vm
  FOR EACH ROW WHEN (OLD.upgrade IS NOT NULL AND OLD.state <> 'deleted' AND OLD.wg_id IS NOT NULL)
  EXECUTE FUNCTION hub.list_total_mark('outdated_vms', 'wg_id');

CREATE TRIGGER wg_device_list_totals_new AFTER INSERT ON hub.wg_device
  FOR EACH ROW WHEN (NEW.unassigned_seq IS NULL)
  EXECUTE FUNCTION hub.list_total_mark('outdated_vms,device_candidates', 'wg_id');
CREATE TRIGGER wg_device_list_totals AFTER UPDATE ON hub.wg_device
  FOR EACH ROW WHEN ((OLD.wg_id, OLD.device_id, OLD.unassigned_seq IS NULL)
    IS DISTINCT FROM (NEW.wg_id, NEW.device_id, NEW.unassigned_seq IS NULL))
  EXECUTE FUNCTION hub.list_total_mark('outdated_vms,device_candidates', 'wg_id');
CREATE TRIGGER wg_device_list_totals_gone AFTER DELETE ON hub.wg_device
  FOR EACH ROW WHEN (OLD.unassigned_seq IS NULL)
  EXECUTE FUNCTION hub.list_total_mark('outdated_vms,device_candidates', 'wg_id');

CREATE TRIGGER org_member_list_totals_new AFTER INSERT ON hub.org_member
  FOR EACH ROW WHEN (NEW.kind = 'device' AND NEW.removed_seq IS NULL) EXECUTE FUNCTION hub.list_total_mark_member();
CREATE TRIGGER org_member_list_totals AFTER UPDATE ON hub.org_member
  FOR EACH ROW WHEN ((OLD.kind = 'device' AND OLD.removed_seq IS NULL)
    IS DISTINCT FROM (NEW.kind = 'device' AND NEW.removed_seq IS NULL))
  EXECUTE FUNCTION hub.list_total_mark_member();
CREATE TRIGGER org_member_list_totals_gone AFTER DELETE ON hub.org_member
  FOR EACH ROW WHEN (OLD.kind = 'device' AND OLD.removed_seq IS NULL) EXECUTE FUNCTION hub.list_total_mark_member();

CREATE TRIGGER device_list_totals_new AFTER INSERT ON hub.device
  FOR EACH ROW WHEN (NEW.kind = 'platform' AND NEW.state = 'active' AND NEW.certified_seq IS NOT NULL)
  EXECUTE FUNCTION hub.list_total_mark('device_candidates');
CREATE TRIGGER device_list_totals_active AFTER UPDATE OF state ON hub.device
  FOR EACH ROW WHEN ((OLD.state = 'active') <> (NEW.state = 'active'))
  EXECUTE FUNCTION hub.list_total_mark('outdated_vms');
CREATE TRIGGER device_list_totals_offered AFTER UPDATE OF kind, state, certified_seq ON hub.device
  FOR EACH ROW WHEN ((OLD.kind = 'platform' AND OLD.state = 'active' AND OLD.certified_seq IS NOT NULL)
    <> (NEW.kind = 'platform' AND NEW.state = 'active' AND NEW.certified_seq IS NOT NULL))
  EXECUTE FUNCTION hub.list_total_mark('device_candidates');
CREATE TRIGGER device_list_totals_sorted AFTER UPDATE OF kind, retired_at ON hub.device
  FOR EACH ROW WHEN ((OLD.kind, OLD.retired_at IS NULL) IS DISTINCT FROM (NEW.kind, NEW.retired_at IS NULL))
  EXECUTE FUNCTION hub.list_total_mark('org_devices');
CREATE TRIGGER device_list_totals_gone AFTER DELETE ON hub.device
  FOR EACH ROW EXECUTE FUNCTION hub.list_total_mark('outdated_vms,device_candidates,org_devices');

CREATE TRIGGER org_list_totals_new AFTER INSERT ON hub.org
  FOR EACH ROW EXECUTE FUNCTION hub.list_total_mark('org_devices', 'id');
CREATE TRIGGER org_list_totals AFTER UPDATE OF platform_access ON hub.org
  FOR EACH ROW WHEN (OLD.platform_access IS DISTINCT FROM NEW.platform_access)
  EXECUTE FUNCTION hub.list_total_mark('device_candidates');
CREATE TRIGGER wg_list_totals_new AFTER INSERT ON hub.wg
  FOR EACH ROW EXECUTE FUNCTION hub.list_total_mark('outdated_vms,device_candidates', 'id');

ALTER TABLE hub.vm ENABLE ALWAYS TRIGGER vm_list_totals_new;
ALTER TABLE hub.vm ENABLE ALWAYS TRIGGER vm_list_totals;
ALTER TABLE hub.vm ENABLE ALWAYS TRIGGER vm_list_totals_gone;
ALTER TABLE hub.wg_device ENABLE ALWAYS TRIGGER wg_device_list_totals_new;
ALTER TABLE hub.wg_device ENABLE ALWAYS TRIGGER wg_device_list_totals;
ALTER TABLE hub.wg_device ENABLE ALWAYS TRIGGER wg_device_list_totals_gone;
ALTER TABLE hub.org_member ENABLE ALWAYS TRIGGER org_member_list_totals_new;
ALTER TABLE hub.org_member ENABLE ALWAYS TRIGGER org_member_list_totals;
ALTER TABLE hub.org_member ENABLE ALWAYS TRIGGER org_member_list_totals_gone;
ALTER TABLE hub.device ENABLE ALWAYS TRIGGER device_list_totals_new;
ALTER TABLE hub.device ENABLE ALWAYS TRIGGER device_list_totals_active;
ALTER TABLE hub.device ENABLE ALWAYS TRIGGER device_list_totals_offered;
ALTER TABLE hub.device ENABLE ALWAYS TRIGGER device_list_totals_sorted;
ALTER TABLE hub.device ENABLE ALWAYS TRIGGER device_list_totals_gone;
ALTER TABLE hub.org ENABLE ALWAYS TRIGGER org_list_totals_new;
ALTER TABLE hub.org ENABLE ALWAYS TRIGGER org_list_totals;
ALTER TABLE hub.wg ENABLE ALWAYS TRIGGER wg_list_totals_new;

INSERT INTO hub.list_total_due (list, scope_id)
  SELECT l.list, NULL::uuid FROM unnest(ARRAY['outdated_vms', 'device_candidates']) AS l(list)
    WHERE EXISTS (SELECT 1 FROM hub.wg)
  UNION ALL SELECT 'org_devices', NULL::uuid WHERE EXISTS (SELECT 1 FROM hub.org);
