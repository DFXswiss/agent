-- 20270102161500_device_goldens: the golden images on a device as it reports them, and the outbox item that reports them
-- requires: 20261226212419_device_host_name
-- requires: 20261226141210_run_relay
-- requires: 20261210092540_row_history
--
-- contracts/changes/VM-STAND.md, ADR-093 addendum VM-STAND.
--
-- - `goldens` is the newest item `goldens` of the device (`agent_hub.vmswitch.goldens`): `{"at", "goldens": [{"version",
--   "state", "built_at", "allocated_bytes"}]}`, the whole set each time. A device reports it when the set, a state or a
--   size changes, so the platform overview shows which goldens hold disk there. NULL until its first report.
-- - The history triggers of the device keep the overwritten value as well (rule E-66,
--   `agent_hub.storage.history.DEVICE_WATCHED`): they are created anew, otherwise unchanged.
-- - The outbox receipts accept the item kind `goldens`: the check is created again with every kind it accepted before and
--   `goldens`. NOT VALID: every stored row met the former, narrower list, so no scan of the receipts is needed.
--
-- The column is additive and NULL for every stored row.

ALTER TABLE hub.device ADD COLUMN goldens jsonb NULL;

DROP TRIGGER device_history ON hub.device;
CREATE TRIGGER device_history AFTER UPDATE OR DELETE ON hub.device
  FOR EACH ROW
  WHEN (OLD.kind <> 'platform') EXECUTE FUNCTION hub.keep_row('device', 'id', 'id', '', 'kind,kem_pub,sig_pub,owner_org,state,certified_seq,agent_version,os,arch,capacity,features,offline_since,name_hint,placement_paused_at,placement_paused_by,placement_pause_reason,placement_paused_release,runner_commit,host_name,goldens', '');
DROP TRIGGER device_history_platform ON hub.device;
CREATE TRIGGER device_history_platform AFTER UPDATE OR DELETE ON hub.device
  FOR EACH ROW
  WHEN (OLD.kind = 'platform') EXECUTE FUNCTION hub.keep_row('device', 'id', 'id', '', 'kind,owner_org,agent_version,os,arch,capacity,features,offline_since,name_hint,placement_paused_at,placement_paused_by,placement_pause_reason,placement_paused_release,runner_commit,host_name,goldens', '');

ALTER TABLE hub.outbox_receipt DROP CONSTRAINT outbox_receipt_item_kind_check;
ALTER TABLE hub.outbox_receipt ADD CONSTRAINT outbox_receipt_item_kind_check CHECK (item_kind IN (
  'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics', 'audit', 'wrap',
  'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage', 'session_wait',
  'session_release', 'child_prompt', 'job_memory', 'access_observation', 'access_refused', 'orchestrator_claim',
  'relay_key', 'central_channel', 'run_usage', 'goldens')) NOT VALID;
