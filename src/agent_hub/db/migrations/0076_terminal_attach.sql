-- The person's terminal on a session's tmux pane (KONZEPT E-54, ADR-544): the device request `terminal.attach`, whose
-- tunnel carries one SSH connection from the person's computer to the session's VM. The kinds of 0069 stay.
ALTER TABLE hub.device_request DROP CONSTRAINT device_request_kind_check;
ALTER TABLE hub.device_request ADD CONSTRAINT device_request_kind_check
  CHECK (kind IN ('github.connect', 'claude.login', 'credential.check', 'mailbox.check', 'github.pull_status',
    'vnc.open', 'mac.restore', 'process.profile', 'terminal.attach'));
