-- 20261226212419_device_host_name: the host name of a platform device, its own name for display (ADR-3033)
-- requires: 20261224111851_device_release_pause
-- requires: 20261210092540_row_history
--
-- ADR-3033, 02-data-model.md section 2.1, 04-crypto.md section 7.
--
-- `host_name` is the first label of the host name the device's runner named on its newest live-channel connection
-- (header `Agent-Host-Name` of `GET /v1/device/ws`, `agent_hub.device.host_name.record_host`): one label of 1-100
-- code points without white space, a dot or a control character, never `localhost`. Only a platform device keeps it;
-- this change keeps no host name for an organization's own device, whose host name may hold a person's name (the
-- check `device_host_name_platform` holds that for every row); its hardware name (`name_hint`) may still be its host
-- name, as before. NULL while none is known;
-- a missing or malformed header keeps the stored value. It is a display name only: nothing places or chooses by it.
--
-- The history triggers of the device keep the overwritten value as well (rule E-66,
-- `agent_hub.storage.history.DEVICE_WATCHED`): they are created anew, otherwise unchanged.
--
-- The column is additive and NULL for every stored row.

ALTER TABLE hub.device ADD COLUMN host_name text NULL
  CONSTRAINT device_host_name_check CHECK (
    char_length(host_name) BETWEEN 1 AND 100 AND host_name !~ '[[:space:][:cntrl:].]' AND lower(host_name) <> 'localhost'
  );
ALTER TABLE hub.device ADD CONSTRAINT device_host_name_platform CHECK (host_name IS NULL OR kind = 'platform');

DROP TRIGGER device_history ON hub.device;
CREATE TRIGGER device_history AFTER UPDATE OR DELETE ON hub.device
  FOR EACH ROW
  WHEN (OLD.kind <> 'platform') EXECUTE FUNCTION hub.keep_row('device', 'id', 'id', '', 'kind,kem_pub,sig_pub,owner_org,state,certified_seq,agent_version,os,arch,capacity,features,offline_since,name_hint,placement_paused_at,placement_paused_by,placement_pause_reason,placement_paused_release,runner_commit,host_name', '');
DROP TRIGGER device_history_platform ON hub.device;
CREATE TRIGGER device_history_platform AFTER UPDATE OR DELETE ON hub.device
  FOR EACH ROW
  WHEN (OLD.kind = 'platform') EXECUTE FUNCTION hub.keep_row('device', 'id', 'id', '', 'kind,owner_org,agent_version,os,arch,capacity,features,offline_since,name_hint,placement_paused_at,placement_paused_by,placement_pause_reason,placement_paused_release,runner_commit,host_name', '');
