-- Operator profiles (ADR-465): the device request `process.profile`, a py-spy profile of a guest's control or API
-- process or of the device's runner, for platform operators only. The kinds of 0056 (`mac.restore`, ADR-325) stay.
ALTER TABLE hub.device_request DROP CONSTRAINT device_request_kind_check;
ALTER TABLE hub.device_request ADD CONSTRAINT device_request_kind_check
  CHECK (kind IN ('github.connect', 'claude.login', 'credential.check', 'mailbox.check', 'github.pull_status',
    'vnc.open', 'mac.restore', 'process.profile'));
