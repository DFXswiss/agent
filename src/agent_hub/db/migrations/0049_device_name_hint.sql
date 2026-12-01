-- 0049_device_name_hint: the hardware name a runner proposes for its device (02-data-model.md section 2,
-- 04-crypto.md section 7).
--
-- `device.name_hint` holds the newest well-formed `Agent-Device-Name` header of the device's live channel: the model of
-- the computer (a Mac: model and chip; Linux: maker and model) or its host name. The device lists return it; the web
-- shows it while a device has no label, and an admin's client writes it once as the sealed label (`device.profile`).
-- Every change is additive: the previous hub code starts on this schema and ignores the new column.

ALTER TABLE hub.device ADD COLUMN name_hint text NULL;
