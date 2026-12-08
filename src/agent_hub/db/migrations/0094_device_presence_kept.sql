-- 0094_device_presence_kept: the hub keeps a device's last contact time (02-data-model.md section 2.1
-- `device_presence`, 03-api.md sections 6.2 and 12).
--
-- A `device_presence` row is no longer deleted when its connection ends: `disconnect` and the expiry job set
-- `disconnected_at` instead (`agent_hub.stream.presence`), so `last_heartbeat_at` stays the device's last contact time
-- while the device exists. A row with `disconnected_at` set is offline for every reader, also within the online window
-- of its last heartbeat; a connect writes the row for the new connection and clears the column.
--
-- Every row stored before this migration belongs to a connection the hub still counts (the hub deleted ended ones), so
-- every row keeps NULL; the expiry job marks a row of a connection that has ended since. A device offline at this
-- migration had its row deleted; for it the last contact the hub recorded in its audit is carried over: an ended row
-- (`hub_instance` 'migration-0094', which no code reads) whose `last_heartbeat_at` and `disconnected_at` are the time
-- of its newest `device.connect` or `device.disconnect` and whose `connected_at` is its newest `device.connect`. That is
-- the time the hub saw the connection end, which for an expiry lies at most the online window plus the expiry interval
-- after the last heartbeat. Only a device without an audited contact keeps no row (`last_seen_at` null).
--
-- The previous hub code runs on this schema during a rollout and does not know the column. The trigger
-- `device_presence_kept` keeps the rule for its writes as well:
-- - a write that gives the row a new connection (`connected_at` changes) clears `disconnected_at`, so the connect of
--   the previous code counts as online for the new code;
-- - a heartbeat of an ended connection (only `last_heartbeat_at` changes on a row with `disconnected_at` set) is
--   skipped: the previous code finds no row and closes that socket, as it did when the row was gone;
-- - the row of an ended connection is never deleted: the disconnect and expiry of the previous code skip it, so they
--   neither delete its last contact time nor audit `device.disconnect` a second time;
-- - the row of a connection that has not ended, which the disconnect or expiry of the previous code deletes (also when
--   it stops at the rollout and closes its sockets), is written back at once as ended (`disconnected_at` = the
--   database time) with its last contact time: that code still sees the row it deleted and audits the going offline
--   once, and nothing is lost.
-- The reads of the previous code do not know the column: while it serves, every read of it that asks whether a device
-- is online counts a row the new code ended as online until its last heartbeat is older than the online window
-- (`AGENT_HUB_DEVICE_ONLINE_SECONDS`, 30 s) - among them scheduling and placement, the failover sweep and watchdog,
-- the DFX issuer, the model quotas, usage polling, session controls, the task queue, notifications, its device lists
-- and its connect's online signal. That is the window the previous code already had for a socket that dropped without
-- a close; it ends with the rollout.

ALTER TABLE hub.device_presence ADD COLUMN disconnected_at timestamptz NULL;

INSERT INTO hub.device_presence
  (device_id, hub_instance, connected_at, last_heartbeat_at, inbox_drained, disconnected_at)
  SELECT a.device_id, 'migration-0094',
      coalesce(max(a.at) FILTER (WHERE a.action = 'device.connect'), max(a.at)), max(a.at), NULL, max(a.at)
    FROM hub.audit a JOIN hub.device d ON d.id = a.device_id
    WHERE a.action IN ('device.connect', 'device.disconnect')
      AND NOT EXISTS (SELECT 1 FROM hub.device_presence p WHERE p.device_id = a.device_id)
    GROUP BY a.device_id;

CREATE FUNCTION hub.device_presence_kept() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' AND TG_WHEN = 'AFTER' THEN
    INSERT INTO hub.device_presence
      (device_id, hub_instance, connected_at, last_heartbeat_at, inbox_drained, disconnected_at)
      VALUES (OLD.device_id, OLD.hub_instance, OLD.connected_at, OLD.last_heartbeat_at, OLD.inbox_drained, now());
    RETURN NULL;
  END IF;
  IF TG_OP = 'DELETE' THEN
    IF OLD.disconnected_at IS NOT NULL THEN
      RETURN NULL;
    END IF;
    RETURN OLD;
  END IF;
  IF NEW.connected_at IS DISTINCT FROM OLD.connected_at THEN
    NEW.disconnected_at := NULL;
  ELSIF OLD.disconnected_at IS NOT NULL AND NEW.disconnected_at IS NOT DISTINCT FROM OLD.disconnected_at
      AND NEW.last_heartbeat_at IS DISTINCT FROM OLD.last_heartbeat_at THEN
    RETURN NULL;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.device_presence_kept() FROM PUBLIC;
CREATE TRIGGER device_presence_kept BEFORE UPDATE OR DELETE ON hub.device_presence
  FOR EACH ROW EXECUTE FUNCTION hub.device_presence_kept();
CREATE TRIGGER device_presence_kept_after AFTER DELETE ON hub.device_presence
  FOR EACH ROW EXECUTE FUNCTION hub.device_presence_kept();
