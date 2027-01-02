-- 20270102140000_signin_requests: the device requests of a mailbox's and a Telegram account's sign-in (ADR-4749 D15)
-- requires: 20270101185200_browser_operate
--
-- `mailbox.signin` and `telegram.signin` are sealed to the device like every request: the hub stores the kind, the
-- sender and ciphertext, never a value of the sign-in. Additive: every row the previous hub code writes is admitted.

ALTER TABLE hub.device_request DROP CONSTRAINT device_request_kind_check;
ALTER TABLE hub.device_request ADD CONSTRAINT device_request_kind_check
  CHECK (kind IN ('github.connect', 'claude.login', 'credential.check', 'mailbox.check', 'github.pull_status',
    'vnc.open', 'mac.restore', 'process.profile', 'terminal.attach', 'telegram.link', 'model.check', 'model.login',
    'program.login', 'github.release_review', 'github.person_act', 'browser.operate', 'mailbox.signin',
    'telegram.signin'));
