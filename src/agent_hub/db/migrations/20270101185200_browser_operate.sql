-- 20270101185200_browser_operate: the device request a person's agent operates a session's browser with (ADR-5285)
-- requires: 20261228123000_person_acts
--
-- `browser.operate` names the session; its steps, pages, pictures and files go through the tunnel of ADR-106, which the
-- hub relays unopened, so nothing of them is ever in this table. Additive: every row the previous hub code writes is
-- admitted.

ALTER TABLE hub.device_request DROP CONSTRAINT device_request_kind_check;
ALTER TABLE hub.device_request ADD CONSTRAINT device_request_kind_check
  CHECK (kind IN ('github.connect', 'claude.login', 'credential.check', 'mailbox.check', 'github.pull_status',
    'vnc.open', 'mac.restore', 'process.profile', 'terminal.attach', 'telegram.link', 'model.check', 'model.login',
    'program.login', 'github.release_review', 'github.person_act', 'browser.operate'));
