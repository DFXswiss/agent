-- 0091_device_presence_kept: the hub keeps a device's last contact time (02-data-model.md section 2.1
-- `device_presence`, 03-api.md sections 6.2 and 12).
--
-- A `device_presence` row is no longer deleted when its connection ends: `disconnect` and the expiry job set
-- `disconnected_at` instead (`agent_hub.stream.presence`), so `last_heartbeat_at` stays the device's last contact time
-- while the device exists. A row with `disconnected_at` set is offline for every reader, also within the online window
-- of its last heartbeat; a connect writes the row for the new connection and clears the column.
--
-- Every row stored before this migration belongs to a connection the hub still counts (the hub deleted ended ones), so
-- every row keeps NULL; the expiry job marks a row of a connection that has ended since. Devices offline at this
-- migration have no row: their last contact time was deleted before and is not invented here.
--
-- `device_presence_reconnect` clears `disconnected_at` whenever a write gives the row a new connection
-- (`connected_at` changes): the connect of the previous hub code, which runs on this schema during a rollout, does not
-- name the column, and its connection must count as online for the new code. While that code still serves, its
-- disconnect and expiry delete rows as before.

ALTER TABLE hub.device_presence ADD COLUMN disconnected_at timestamptz NULL;

CREATE FUNCTION hub.device_presence_reconnect() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.connected_at IS DISTINCT FROM OLD.connected_at THEN
    NEW.disconnected_at := NULL;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.device_presence_reconnect() FROM PUBLIC;
CREATE TRIGGER device_presence_reconnect BEFORE UPDATE ON hub.device_presence
  FOR EACH ROW EXECUTE FUNCTION hub.device_presence_reconnect();
