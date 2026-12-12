-- 20261212134333_host_bridge_history_polls: a poll of the laptop bridge (seen_at and the polling agent_id) keeps no row_history version
-- requires: 20261212012623_host_bridge
--
-- Review 2 of #998 at 4652180, defect 2. Every look of the bridge's long poll (`hostbridge.service.poll`) writes
-- `seen_at` and the polling agent's `agent_id` into the owner's `hub.host_bridge` row. `20261212012623_host_bridge`
-- watched `agent_id` in its rule E-66 trigger, so two agents of one owner polling in turn wrote one append-only
-- `hub.row_history` row per look, without end. A poll is no change worth a version: the trigger is created again
-- watching only what a switch sets, `enabled` and `switched_at` (`agent-platform host on|off`, `service.switch`); a
-- switch keeps the old values of every changed watched column as before. Rows already kept stay (nothing is deleted).
-- `agent_hub.storage.history.HISTORY` names the same watched columns; the catalog test compares them with the
-- trigger. The previous hub code writes the same rows to this table, so it runs on this schema unchanged.

DROP TRIGGER host_bridge_history ON hub.host_bridge;
CREATE TRIGGER host_bridge_history AFTER UPDATE OR DELETE ON hub.host_bridge
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'user_id', '', 'enabled,switched_at', '');
