-- 20270102003953_device_request_kas_call: the device request kind kas.call, a call of the mail provider a device makes (ADR-5505)
-- requires: 20270101185200_browser_operate
--
-- `kas.call` is one call of the mail provider's KAS API with a KAS login its sender opened and sealed into the request:
-- the device that checks the mailboxes of `subscriptions mailbox --from-kas` makes it for a sender whose computer reaches
-- the hub alone. The hub stores the sealed request like every other one and never opens it.
--
-- Additive: the previous hub code neither writes nor refuses a row of the new kind it does not take, and the new
-- constraint admits every row it writes.

ALTER TABLE hub.device_request DROP CONSTRAINT device_request_kind_check;
ALTER TABLE hub.device_request ADD CONSTRAINT device_request_kind_check
  CHECK (kind IN ('github.connect', 'claude.login', 'credential.check', 'mailbox.check', 'github.pull_status',
    'vnc.open', 'mac.restore', 'process.profile', 'terminal.attach', 'telegram.link', 'model.check', 'model.login',
    'program.login', 'github.release_review', 'github.person_act', 'browser.operate', 'kas.call'));
