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

ALTER TABLE hub.device_presence ADD COLUMN disconnected_at timestamptz NULL;
