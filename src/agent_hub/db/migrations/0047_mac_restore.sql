-- Dedicated Macs (ADR-112 section 6b): the device request `mac.restore`, the DFU restore of a box from the device that
-- controls it (the emergency path).
ALTER TABLE hub.device_request DROP CONSTRAINT device_request_kind_check;
ALTER TABLE hub.device_request ADD CONSTRAINT device_request_kind_check
  CHECK (kind IN ('github.connect', 'claude.login', 'credential.check', 'mailbox.check', 'github.pull_status',
    'mac.restore'));
